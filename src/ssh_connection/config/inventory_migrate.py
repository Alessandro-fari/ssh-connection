"""
From ~/.ssh/config to the JSON inventory, and the proof it is the same.

`from_ssh_config(text)` reads the old file with the model the app already has
(`SshConfigDocument`: sections from the header comments, the jump host of a
section = its first `login*`, a host behind it = `HostName localhost` + `Port`
matched by a `LocalForward` of the jump host) and builds the inventory.
Whatever the schema cannot say goes, verbatim, to `raw_ssh_config` (blocks:
`Match`, a host outside the TEST/PROD sections, a `Host` line mixing names and
wildcards, a host whose HostName/Port cannot be modelled) or to
`raw_ssh_config_head` (directives before the first block, which apply to every
host and must stay first). Nothing is dropped silently: `inventory.warnings`
lists every judgement call.

Judgement calls that keep ssh's behaviour: a host named twice in the same
section is merged (ssh takes the first value of each directive and adds up the
forwards); a `Host a b` line becomes two hosts with the same content; a host
without HostName gets HostName = its name (what ssh assumes anyway).
Comments inside the jump host's block are not kept (its tunnels are rebuilt
from the hosts); the comment above a `Host` line is its description.

`verify_equivalence` runs the real `ssh -G` (no network) on the old file and on
the generated one for every host and compares the resolved options. `migrate`
refuses to write the JSON unless that finds no difference.
"""

import copy
import logging
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..ssh.ssh_config_editor import (
    ENVS, _LOCAL_HOSTS, _NAME_RE, SshConfigDocument, _comment_text)
from .inventory import Inventory, InventoryError, configured_path, new_data

_DIRECTIVE_RE = re.compile(r"^(\S+?)\s*(?:=\s*|\s+)(.*)$")
NO_MATCH_PROBE = "zz-sshcm-no-match.invalid"


def _split(line: str) -> Optional[Tuple[str, str]]:
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    m = _DIRECTIVE_RE.match(s)
    return (m.group(1), m.group(2).strip()) if m else (s, "")


def _scalar(value: str):
    return int(value) if re.fullmatch(r"\d+", value) and str(int(value)) == value else value


def _is_pattern(name: str) -> bool:
    return "*" in name or "?" in name or name.startswith("!")


class _Opts:
    """Directives in order; a repeated one becomes a list (ssh accumulates
    some and takes the first of the others: either way the lines stay)."""

    def __init__(self):
        self._d: Dict[str, Tuple[str, List[Any]]] = {}

    def add(self, key: str, value: str) -> None:
        self._d.setdefault(key.lower(), (key, []))[1].append(_scalar(value))

    def __bool__(self):
        return bool(self._d)

    def as_dict(self) -> Dict[str, Any]:
        return {k: (v[0] if len(v) == 1 else list(v)) for k, v in self._d.values()}

    def has(self, key: str) -> bool:
        return key.lower() in self._d


def _parse_forward(value: str) -> Optional[Dict[str, Any]]:
    """'[bind:]port dest:port' -> forward dict, None if it is anything else."""
    parts = value.split()
    if len(parts) != 2:
        return None
    local, remote = parts
    bind, _, lport = local.rpartition(":")
    dest, _, dport = remote.rpartition(":")
    try:
        lport_i, dport_i = int(lport), int(dport)
    except ValueError:
        return None
    if not dest or not (1 <= lport_i <= 65535 and 1 <= dport_i <= 65535):
        return None
    f: Dict[str, Any] = {"local_port": lport_i, "destination": dest, "destination_port": dport_i}
    if bind:
        f["bind"] = bind
    return f


@dataclass
class _Rec:
    hostname: Optional[str] = None
    port: Optional[int] = None
    bad: Optional[str] = None                       # why the block cannot be modelled
    forwards: List[Dict[str, Any]] = field(default_factory=list)
    opts: _Opts = field(default_factory=_Opts)


def _read_block(doc: SshConfigDocument, b, host: bool, keep_forwards: bool) -> _Rec:
    """The directives of a block. `host`: HostName/Port are modelled (else they
    are plain options); `keep_forwards`: LocalForward lines become forwards
    (else raw options)."""
    rec = _Rec()
    ports = set()
    for i in range(b.host + 1, b.end):
        parsed = _split(doc.lines[i])
        if not parsed:
            continue
        key, value = parsed
        low = key.lower()
        if host and low == "hostname":
            if rec.hostname is None and value:
                rec.hostname = value
                if re.search(r"\s", value):
                    rec.bad = "HostName con spazi"
            continue
        if host and low == "port":
            if rec.port is None and rec.bad is None:
                try:
                    rec.port = int(value)
                    if not 1 <= rec.port <= 65535:
                        raise ValueError
                except ValueError:
                    rec.bad = f"Port non numerica ({value})"
            continue
        if low == "localforward" and keep_forwards:
            f = _parse_forward(value)
            if f and f["local_port"] not in ports:
                ports.add(f["local_port"])
                top = doc._forward_comment(b, i)
                desc = " · ".join(_comment_text(doc.lines[j]) for j in range(top, i))
                if desc:
                    f["description"] = desc
                rec.forwards.append(f)
                continue
            rec.opts.add("LocalForward", value)
            continue
        rec.opts.add(key, value)
    return rec


def _host_dict(name: str, desc: str, rec: _Rec) -> Dict[str, Any]:
    h: Dict[str, Any] = {"name": name}
    if desc:
        h["description"] = desc
    h["hostname"] = rec.hostname or name
    if rec.port is not None:
        h["port"] = rec.port
    if rec.forwards:
        h["forwards"] = copy.deepcopy(rec.forwards)
    if rec.opts:
        h["options"] = rec.opts.as_dict()
    return h


def _merge(d: Dict[str, Any], rec: _Rec, desc: str, is_jump: bool) -> None:
    """A second block of the same host: ssh takes the first value of each
    directive, so only what the first block lacks is added."""
    key = "address" if is_jump else "hostname"
    if not d.get(key) and rec.hostname:
        d[key] = rec.hostname
    if "port" not in d and rec.port is not None:
        d["port"] = rec.port
    if desc and not d.get("description"):
        d["description"] = desc
    have = {f["local_port"] for f in d.get("forwards", [])}
    new = [copy.deepcopy(f) for f in rec.forwards if f["local_port"] not in have]
    if new and not is_jump:
        d.setdefault("forwards", []).extend(new)
    opts = d.setdefault("options", {})
    lower = {k.lower() for k in opts}
    for k, v in rec.opts.as_dict().items():
        if k.lower() not in lower:
            opts[k] = v
    if not opts:
        d.pop("options")


def from_ssh_config(text: str, preferences: Optional[Dict[str, Any]] = None,
                    groups: Optional[Dict[str, List[str]]] = None) -> Inventory:
    """Build the inventory of an ssh config text. `preferences` / `groups`
    go into the JSON as given (Phase 2 fills them from the app's settings).
    The judgement calls are in `inventory.warnings`."""
    doc = SshConfigDocument(text)
    blocks = doc._blocks()
    warnings: List[str] = []
    ssh_opts = _Opts()
    raw_chunks: List[str] = []
    rules: List[Dict[str, Any]] = []
    jumps = {env: doc.jump_host(env) for env in ENVS}
    envs: Dict[str, Dict[str, Any]] = {env: {"jump": None, "hosts": []} for env in ENVS}
    jump_fw: Dict[str, List[Dict[str, Any]]] = {env: [] for env in ENVS}
    seen: Dict[str, Tuple[str, Dict[str, Any], bool]] = {}

    first = blocks[0].lead if blocks else len(doc.lines)
    head = [ln for ln in doc.lines[:first] if ln.strip() and not ln.strip().startswith("#")]

    def to_raw(b, why: str) -> None:
        raw_chunks.append("\n".join(doc.lines[b.lead:b.end]))
        warnings.append(why)

    for b in blocks:
        label = " ".join(b.names) or "Match"
        if not b.names:
            to_raw(b, "Blocco Match copiato in raw_ssh_config (non modellato).")
            continue
        desc = doc._description(b)
        if b.names == ["*"]:
            rec = _read_block(doc, b, host=False, keep_forwards=False)
            for key, values in rec.opts.as_dict().items():
                for v in (values if isinstance(values, list) else [values]):
                    ssh_opts.add(key, str(v))
            continue
        patterns = [n for n in b.names if _is_pattern(n)]
        plain = [n for n in b.names if not _is_pattern(n)]
        if patterns and plain:
            to_raw(b, f'"Host {label}" mescola nomi e jolly: copiato in raw_ssh_config.')
            continue
        if patterns:
            rec = _read_block(doc, b, host=False, keep_forwards=True)
            rule: Dict[str, Any] = {"match": " ".join(b.names)}
            if desc:
                rule["description"] = desc
            if rec.forwards:
                rule["forwards"] = rec.forwards
            if rec.opts:
                rule["options"] = rec.opts.as_dict()
            rules.append(rule)
            continue
        # plain host names
        if b.section not in ENVS:
            to_raw(b, f'"Host {label}" è fuori dalle sezioni TEST/PROD: copiato in raw_ssh_config.')
            continue
        rec = _read_block(doc, b, host=True, keep_forwards=True)
        bad_name = next((n for n in plain if not _NAME_RE.match(n)), None)
        if rec.bad or bad_name:
            to_raw(b, f'"Host {label}": {rec.bad or "nome non ammesso: " + bad_name}; '
                      f"copiato in raw_ssh_config.")
            continue
        clash = next((n for n in plain if n.lower() in seen and seen[n.lower()][0] != b.section),
                     None)
        if clash:
            to_raw(b, f'"{clash}" compare in due sezioni diverse: il secondo blocco è copiato '
                      f"in raw_ssh_config.")
            continue
        if len(plain) > 1:
            warnings.append(f'"Host {label}": un blocco con più nomi diventa un host per nome, '
                            f"con lo stesso contenuto.")
        if rec.hostname is None:
            warnings.append(f'"{plain[0]}": senza HostName, usato il nome stesso (è quello che '
                            f"ssh assume).")
        for name in plain:
            low = name.lower()
            is_jump = name == jumps[b.section] and len(b.names) == 1
            if low in seen:
                env0, d0, j0 = seen[low]
                _merge(d0, rec, desc, j0)
                if j0:
                    jump_fw[env0].extend(copy.deepcopy(rec.forwards))
                warnings.append(f'Host "{name}" definito più volte nella sezione {env0}: unito '
                                f"(ssh usa il primo valore di ogni direttiva).")
                continue
            if is_jump:
                d: Dict[str, Any] = {"name": name}
                if desc:
                    d["description"] = desc
                if rec.hostname:
                    d["address"] = rec.hostname
                if rec.port is not None:
                    d["port"] = rec.port
                if rec.opts:
                    d["options"] = rec.opts.as_dict()
                envs[b.section]["jump"] = d
                jump_fw[b.section].extend(copy.deepcopy(rec.forwards))
            else:
                d = _host_dict(name, desc, rec)
                envs[b.section]["hosts"].append(d)
            seen[low] = (b.section, d, is_jump)

    # The jump host's LocalForwards: the ones a host's `HostName localhost` +
    # `Port` points at are that host's tunnel (written once, on the host); the
    # rest stay on the jump host.
    for env in ENVS:
        jump, hosts = envs[env]["jump"], envs[env]["hosts"]
        if jump is None:
            continue
        used: Dict[int, str] = {}
        extras: List[Dict[str, Any]] = []
        raw_forwards: List[str] = []
        for f in jump_fw[env]:
            target = None
            if not f.get("bind") and f["local_port"] not in used:
                target = next((h for h in hosts if "local_port" not in h
                               and h.get("hostname", "").lower() in _LOCAL_HOSTS
                               and h.get("port") == f["local_port"]), None)
            if target is not None:
                target.pop("hostname")
                target.pop("port")
                target["destination"] = f["destination"]
                target["destination_port"] = f["destination_port"]
                target["local_port"] = f["local_port"]
                used[f["local_port"]] = target["name"]
            else:
                extras.append(f)
        taken = set(used)
        clean = []
        for f in extras:
            if f["local_port"] in taken:
                bind = f"{f['bind']}:" if f.get("bind") else ""
                raw_forwards.append(f"{bind}{f['local_port']} {f['destination']}:"
                                    f"{f['destination_port']}")
            else:
                taken.add(f["local_port"])
                clean.append(f)
        if clean:
            jump["forwards"] = clean
        if raw_forwards:
            opts = jump.setdefault("options", {})
            existing = opts.get("LocalForward", [])
            opts["LocalForward"] = ((existing if isinstance(existing, list) else [existing])
                                    + raw_forwards)

    data = new_data()
    data["ssh_options"] = ssh_opts.as_dict()
    if head:
        data["raw_ssh_config_head"] = "\n".join(head)
    for env in ENVS:
        e = envs[env]
        if e["jump"] is None and not e["hosts"]:
            continue
        out: Dict[str, Any] = {}
        if e["jump"] is not None:
            out["jump"] = e["jump"]
        if e["hosts"]:
            out["hosts"] = e["hosts"]
        data["environments"][env] = out
    data["rules"] = rules
    data["groups"] = copy.deepcopy(groups or {})
    data["preferences"] = copy.deepcopy(preferences or {})
    data["raw_ssh_config"] = "\n\n".join(raw_chunks)
    inv = Inventory(data)
    inv.validate()                      # our own output must be a valid inventory
    inv.warnings = warnings
    return inv


# ----------------------------------------------------------------------
# Equivalence

def _ssh_exe() -> str:
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    return str(system) if system.exists() else (shutil.which("ssh") or "ssh")


def _ssh_g(ssh: str, config: Path, host: str) -> Tuple[Optional[Dict[str, List[str]]], str]:
    """The options `ssh -G` resolves for `host` ({key: sorted values}); no
    network. (None, stderr) when ssh refuses."""
    try:
        r = subprocess.run([ssh, "-G", "-F", str(config), host], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if r.returncode != 0:
        return None, (r.stderr or r.stdout).strip()
    out: Dict[str, List[str]] = {}
    for line in r.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key:
            out.setdefault(key.lower(), []).append(value.strip())
    return {k: sorted(v) for k, v in out.items()}, ""


def verify_equivalence(original_path, generated_path, hosts: List[str],
                       ssh_exe: Optional[str] = None, workers: int = 8) -> List[str]:
    """Differences (empty list = equivalent) between what the real `ssh -G`
    resolves from the two config files for each of `hosts`. Keys are compared
    case-insensitively; repeated ones (localforward, identityfile...) as sorted
    sets. If ssh cannot read the ORIGINAL the answer says so (nothing to prove)."""
    ssh = ssh_exe or _ssh_exe()
    names = list(dict.fromkeys(hosts))

    def one(h: str):
        return h, _ssh_g(ssh, Path(original_path), h), _ssh_g(ssh, Path(generated_path), h)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        results = list(ex.map(one, names))
    diffs: List[str] = []
    for h, (a, ea), (b, eb) in results:
        if a is None:
            diffs.append(f"{h}: ssh non riesce a leggere il config originale: {ea}")
            continue
        if b is None:
            diffs.append(f"{h}: ssh non accetta il config generato: {eb}")
            continue
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                diffs.append(f"{h}: {key}: {', '.join(a.get(key, ['(assente)']))} → "
                             f"{', '.join(b.get(key, ['(assente)']))}")
    return diffs


def probe_hosts(inventory: Inventory) -> List[str]:
    """Names worth asking ssh about: every host and jump host, a name matching
    each wildcard rule, and one matching nothing (only `Host *` applies)."""
    names = [n for hosts in inventory.host_lists().values() for n in hosts]
    for r in inventory.data.get("rules", []):
        for pat in r["match"].split():
            if pat.startswith("!"):
                continue
            probe = pat.replace("*", "x").replace("?", "x")
            if _NAME_RE.match(probe):
                names.append(probe)
    names.append(NO_MATCH_PROBE)
    return list(dict.fromkeys(names))


# ----------------------------------------------------------------------
# The migration

@dataclass
class MigrationResult:
    ok: bool
    message: str
    inventory: Optional[Inventory] = None
    differences: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    json_path: Optional[Path] = None
    hosts_checked: int = 0


def migrate(source=None, target=None, preferences: Optional[Dict[str, Any]] = None,
            groups: Optional[Dict[str, List[str]]] = None, write: bool = True,
            ssh_exe: Optional[str] = None) -> MigrationResult:
    """Convert `source` (default ~/.ssh/config, only ever READ) into the JSON
    at `target` (default `inventory.configured_path()`). Refuses, writing
    nothing, if the file does not read, `ssh -G` finds any difference between
    the old config and the generated one, or `target` already exists."""
    source = Path(source) if source else Path.home() / ".ssh" / "config"
    target = Path(target) if target else configured_path()
    try:
        text = source.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        return MigrationResult(False, f"Il config ssh {source} non esiste: niente da migrare.")
    except (OSError, UnicodeDecodeError) as e:
        return MigrationResult(False, f"Impossibile leggere {source}: {e}")
    if write and target.exists():
        return MigrationResult(False, f"{target} esiste già: non lo sovrascrivo.")
    try:
        inv = from_ssh_config(text, preferences, groups)
    except InventoryError as e:
        return MigrationResult(False, f"Conversione non riuscita: {e}")
    hosts = probe_hosts(inv)
    extra = [n for b in SshConfigDocument(text)._blocks() for n in b.names
             if n and not _is_pattern(n)]
    hosts = list(dict.fromkeys(hosts + extra))
    with tempfile.TemporaryDirectory(prefix="sshcm-migrate-") as tmp:
        generated = Path(tmp) / "ssh_config"
        generated.write_bytes(inv.to_ssh_config(label=target.name).encode("utf-8"))
        diffs = verify_equivalence(source, generated, hosts, ssh_exe)
    if diffs:
        return MigrationResult(
            False, f"Il config generato non è equivalente all'originale ({len(diffs)} differenze): "
                   f"non scrivo il JSON.", inv, diffs, inv.warnings, None, len(hosts))
    if write:
        inv.path = target
        inv._loaded_hash = None
        try:
            inv.save()
        except Exception as e:
            return MigrationResult(False, f"Verifica riuscita ma scrittura di {target} non "
                                          f"riuscita: {e}", inv, [], inv.warnings, None, len(hosts))
        logging.info(f"Inventory written to {target} from {source} ({len(hosts)} hosts verified)")
    return MigrationResult(True, f"Migrazione verificata su {len(hosts)} host con ssh -G.",
                           inv, [], inv.warnings, target if write else None, len(hosts))
