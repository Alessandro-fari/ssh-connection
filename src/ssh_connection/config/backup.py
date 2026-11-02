"""
Export / import of everything the application keeps: preferences, the SSH
config and (optionally) the credentials, in one file.

Format: JSON, UTF-8 (stdlib only, the same format as the preferences file,
nested lists and dicts — favorites, groups, ports — fit it naturally).

    {
      "format": "ssh-connection-manager-backup",
      "format_version": 1,
      "exported_at": "2026-11-02T10:15:00+01:00",
      "app_version": "1.0.0",
      "preferences": { ...every key of AppSettings.all()... },
      "ssh_config":  "<text of ~/.ssh/config exactly as it is>",   # inventory not active
      "inventory":   { ...the JSON inventory document... },       # inventory active
      "credentials": { "encrypted": true, "cipher": "AES-256-GCM", "kdf": "scrypt",
                       "n": 32768, "r": 8, "p": 1, "salt": "...", "nonce": "...",
                       "ciphertext": "..." }
    }

The hosts travel as ``inventory`` (the whole JSON document) when the JSON
inventory is the app's source of hosts, as ``ssh_config`` (text) otherwise;
the two names are interchangeable on import: an old backup's ``ssh_config`` is
converted to an inventory (and refused if ``ssh -G`` finds any difference), an
``inventory`` imported while the app still reads ``~/.ssh/config`` is written
out as the equivalent generated config. Importing the hosts never touches the
inventory's own ``preferences`` and ``groups`` (the ``preferences`` section
owns them).

Every section is optional. The credentials are never written in clear: they
are encrypted with a passphrase chosen at export time (scrypt + AES-256-GCM,
the format and header are authenticated, so any tampering — or a wrong
passphrase — fails the same way).

Import also accepts the formats that existed before this one:
  * the old ``~/.ssh_connection_prefs.json`` (a dict without the marker: it is
    read as preferences only);
  * a raw SSH config file (not JSON, starts with ``Host`` or comments).
A ``format_version`` newer than the one supported is refused with a clear
message; older ones go through ``_MIGRATIONS`` (one function per version).

Import is two-step so nothing is ever half applied:
  ``plan_import`` validates and sanitizes EVERYTHING (raises BackupError, writes
  nothing) and returns an ``ImportPlan``; then either the settings dialog
  loads the plan into its widgets (applied on "Salva", like any other edit) or
  ``write_plan`` writes it, with rollback if a step fails.
"""

import base64
import copy
import difflib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..ssh.ssh_config_editor import ConfigError, SshConfigDocument
from ..ssh.ssh_config_parser import SshConfigParser
from .app_settings import DEFAULTS, AppSettings
from . import inventory as inv_mod
from .config_loader import ConfigLoader

FORMAT = "ssh-connection-manager-backup"
FORMAT_VERSION = 1

SECTIONS = ("preferences", "ssh_config", "credentials")      # what an export offers
# what a file may hold ("inventory" is the hosts when the JSON inventory is active)
READ_SECTIONS = ("preferences", "ssh_config", "inventory", "credentials")
HOSTS_SECTIONS = ("ssh_config", "inventory")      # the same thing in two representations
SECTION_LABELS = {
    "preferences": "Preferenze (preferiti, gruppi, tema, scorciatoia...)",
    "ssh_config": "Config SSH (host e tunnel)",
    "inventory": "Host e tunnel (file JSON)",
    "credentials": "Utente e password",
}

MODES = ("replace", "merge")

MAX_FILE_BYTES = 8 * 1024 * 1024

# scrypt cost of a new export, and the most a file may ask for when read
# (a tampered file must not make us allocate gigabytes)
_KDF = {"n": 2 ** 15, "r": 8, "p": 1}
_KDF_MAX_NR = 2 ** 19
_AAD = FORMAT.encode() + b":credentials"

# preferences whose value, if invalid, is skipped rather than repaired to the default
_STRICT_PREFS = ("search_env", "terminal_mode", "dark_theme")
# preferences that "unisci" merges instead of replacing
_MERGEABLE_PREFS = ("favorites", "recents", "host_groups", "file_search_paths",
                    "group_styles", "color_schemes")
# keys of the inventory that belong to the preferences section, not to the hosts
_INVENTORY_PREF_KEYS = ("preferences", "groups")

_HOST_LINE = re.compile(r"(?im)^\s*Host\s+\S")

# format_version -> function turning that version's dict into the next one's
_MIGRATIONS: Dict[int, Any] = {}


class BackupError(Exception):
    """Error meant to be shown to the user as is (Italian message)."""


# ----------------------------------------------------------------------
# Credentials encryption

def _derive_key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def encrypt_credentials(username: str, password: str, passphrase: str) -> Dict[str, Any]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not passphrase:
        raise BackupError("Per includere utente e password serve una passphrase.")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    key = _derive_key(passphrase, salt, **_KDF)
    plain = json.dumps({"username": username, "password": password}).encode("utf-8")
    blob = AESGCM(key).encrypt(nonce, plain, _AAD)
    return {"encrypted": True, "cipher": "AES-256-GCM", "kdf": "scrypt", **_KDF,
            "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(blob).decode()}


def decrypt_credentials(blob: Dict[str, Any], passphrase: str) -> Tuple[str, str]:
    """(username, password) from an encrypted credentials section. One error
    for a wrong passphrase and for a tampered file: they are indistinguishable."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not passphrase:
        raise BackupError("Il backup contiene utente e password cifrati: serve la passphrase.")
    try:
        if blob.get("cipher") != "AES-256-GCM" or blob.get("kdf") != "scrypt":
            raise BackupError("Le credenziali del backup usano una cifratura non supportata.")
        n, r, p = int(blob["n"]), int(blob["r"]), int(blob["p"])
        if n < 2 ** 10 or n & (n - 1) or not 1 <= r <= 16 or not 1 <= p <= 4 \
                or n * r > _KDF_MAX_NR:
            raise BackupError("Parametri di cifratura del backup non validi: file danneggiato.")
        salt = base64.b64decode(blob["salt"], validate=True)
        nonce = base64.b64decode(blob["nonce"], validate=True)
        data = base64.b64decode(blob["ciphertext"], validate=True)
        plain = AESGCM(_derive_key(passphrase, salt, n, r, p)).decrypt(nonce, data, _AAD)
        creds = json.loads(plain.decode("utf-8"))
        return str(creds["username"]), str(creds["password"])
    except BackupError:
        raise
    except InvalidTag:
        raise BackupError("Passphrase errata o credenziali del backup danneggiate.")
    except (KeyError, TypeError, ValueError):
        raise BackupError("Credenziali del backup danneggiate.")


# ----------------------------------------------------------------------
# Export

def default_file_name() -> str:
    return f"ssh-connection-backup-{datetime.now():%Y%m%d}.json"


def build_backup(sections: Sequence[str] = ("preferences", "ssh_config"), passphrase: str = "",
                 ssh_config_path: Optional[Path] = None,
                 app_version: str = "") -> Tuple[Dict[str, Any], List[str]]:
    """(document, notes) with the `sections` wanted. Sections that cannot be
    included (no config file, no credentials set) are reported in the notes."""
    unknown = [s for s in sections if s not in READ_SECTIONS]
    if unknown:
        raise BackupError(f"Sezione sconosciuta: {unknown[0]}.")
    if not sections:
        raise BackupError("Scegli almeno una cosa da esportare.")
    data: Dict[str, Any] = {"format": FORMAT, "format_version": FORMAT_VERSION,
                            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                            "app_version": app_version}
    notes: List[str] = []
    if "preferences" in sections:
        data["preferences"] = AppSettings.all()
    if any(s in sections for s in HOSTS_SECTIONS) and inv_mod.is_active():
        current = inv_mod.current()
        if current is None:
            raise BackupError("L'inventario JSON non è valido: correggilo prima di esportare ("
                              + str(inv_mod.last_error() or "nessuna versione valida") + ").")
        data["inventory"] = copy.deepcopy(current.data)
    elif any(s in sections for s in HOSTS_SECTIONS):
        path = Path(ssh_config_path or SshConfigParser.get_config_path())
        try:
            data["ssh_config"] = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            notes.append(f"Config SSH non esportato: {path} non esiste.")
        except (OSError, UnicodeDecodeError) as e:
            raise BackupError(f"Impossibile leggere {path}: {e}")
    if "credentials" in sections:
        user, password = ConfigLoader.read_maven_credentials_raw()
        if not user or not password:
            notes.append("Utente e password non esportati: non sono configurati.")
        else:
            data["credentials"] = encrypt_credentials(user, password, passphrase)
    return data, notes


def export_backup(path: Path, sections: Sequence[str] = ("preferences", "ssh_config"),
                  passphrase: str = "", ssh_config_path: Optional[Path] = None,
                  app_version: str = "") -> List[str]:
    """Write the backup to `path` (atomically). Returns what was exported, one
    line per section, plus notes about what could not be."""
    data, notes = build_backup(sections, passphrase, ssh_config_path, app_version)
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise BackupError(f"Impossibile scrivere {path}: {e}")
    lines = []
    if "preferences" in data:
        p = data["preferences"]
        lines.append(f"Preferenze: {len(p['favorites'])} preferiti, "
                     f"{len(p['host_groups'])} gruppi")
    if "ssh_config" in data:
        lines.append(f"Config SSH: {len(_host_names(data['ssh_config']))} host")
    if "inventory" in data:
        lines.append(f"Inventario JSON: {len(_inventory_hosts(data['inventory']))} host")
    if "credentials" in data:
        lines.append("Utente e password: cifrati con la passphrase")
    logging.info(f"Backup exported to {path}: {', '.join(k for k in READ_SECTIONS if k in data)}")
    return lines + notes


# ----------------------------------------------------------------------
# Reading a file

@dataclass
class Backup:
    """What a file contains. `kind`: 'backup' (this format), 'prefs' (the old
    preferences file) or 'ssh_config' (a raw config)."""
    kind: str
    version: int = FORMAT_VERSION
    exported_at: str = ""
    app_version: str = ""
    preferences: Optional[Dict[str, Any]] = None
    ssh_config: Optional[str] = None
    inventory: Optional[Dict[str, Any]] = None
    credentials: Optional[Dict[str, Any]] = None      # still encrypted
    warnings: List[str] = field(default_factory=list)

    @property
    def sections(self) -> Tuple[str, ...]:
        return tuple(s for s in READ_SECTIONS if getattr(self, s) is not None)

    def describe(self) -> str:
        if self.kind == "prefs":
            return "File delle preferenze di una versione precedente"
        if self.kind == "ssh_config":
            return "File di configurazione SSH"
        when = f" del {self.exported_at[:10]}" if self.exported_at else ""
        ver = f" (app {self.app_version})" if self.app_version else ""
        return f"Backup{when}{ver}"


def _migrate(data: Dict[str, Any]) -> Dict[str, Any]:
    version = data.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise BackupError("Backup non valido: versione del formato mancante o illeggibile.")
    if version > FORMAT_VERSION:
        raise BackupError(f"Il backup è stato creato da una versione più recente "
                          f"dell'applicazione (formato {version}, supportato fino al "
                          f"{FORMAT_VERSION}): aggiorna SSH Connection Manager.")
    while version < FORMAT_VERSION:
        step = _MIGRATIONS.get(version)
        if step is None:
            raise BackupError(f"Formato del backup {version} non più supportato.")
        data = step(dict(data))
        version += 1
        data["format_version"] = version
    return data


def read_backup(path: Path) -> Backup:
    """Parse `path` (any supported format). Raises BackupError."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise BackupError(f"{path.name} è troppo grande per essere un backup.")
        raw = path.read_bytes().decode("utf-8-sig")
    except BackupError:
        raise
    except FileNotFoundError:
        raise BackupError(f"{path} non esiste.")
    except UnicodeDecodeError:
        raise BackupError(f"{path.name} non è un file di testo UTF-8.")
    except OSError as e:
        raise BackupError(f"Impossibile leggere {path}: {e}")

    try:
        data = json.loads(raw)
    except ValueError:
        return _read_raw_ssh_config(raw, path)
    if not isinstance(data, dict):
        raise BackupError(f"{path.name} non è un backup di SSH Connection Manager.")

    if data.get("format") == FORMAT:
        data = _migrate(data)
        return _from_document(data)
    if data.get("format") is not None:
        raise BackupError(f"{path.name} non è un backup di SSH Connection Manager.")
    # old preferences file: a plain dict of preferences
    if not data or not any(k in DEFAULTS for k in data):
        raise BackupError(f"{path.name} non è un backup di SSH Connection Manager "
                          f"né un file delle preferenze.")
    return Backup("prefs", preferences=data)


def _from_document(data: Dict[str, Any]) -> Backup:
    backup = Backup("backup", version=data["format_version"],
                    exported_at=str(data.get("exported_at") or ""),
                    app_version=str(data.get("app_version") or ""))
    if "preferences" in data:
        if not isinstance(data["preferences"], dict):
            raise BackupError("Backup danneggiato: la sezione preferenze non è valida.")
        backup.preferences = data["preferences"]
    if "ssh_config" in data:
        if not isinstance(data["ssh_config"], str):
            raise BackupError("Backup danneggiato: la sezione config SSH non è valida.")
        backup.ssh_config = data["ssh_config"]
    if "inventory" in data:
        if not isinstance(data["inventory"], dict):
            raise BackupError("Backup danneggiato: la sezione inventario non è valida.")
        try:
            inv_mod.validate_data(data["inventory"])
        except inv_mod.InventoryError as e:
            raise BackupError(f"Backup danneggiato: l'inventario non è valido: {e}")
        backup.inventory = data["inventory"]
    if "credentials" in data:
        cred = data["credentials"]
        if not isinstance(cred, dict) or cred.get("encrypted") is not True:
            raise BackupError("Backup non valido: le credenziali non sono cifrate.")
        backup.credentials = cred
    for key in data:
        if key not in ("format", "format_version", "exported_at", "app_version", *READ_SECTIONS):
            backup.warnings.append(f"Sezione sconosciuta ignorata: {key}")
            logging.warning(f"Backup: unknown section {key!r} ignored")
    if not backup.sections:
        raise BackupError("Il backup è vuoto: non contiene nessuna sezione.")
    return backup


def _read_raw_ssh_config(text: str, path: Path) -> Backup:
    if not _looks_like_ssh_config(text):
        raise BackupError(f"{path.name} non è un backup di SSH Connection Manager, "
                          f"né un file di configurazione SSH.")
    return Backup("ssh_config", ssh_config=text)


def _looks_like_ssh_config(text: str) -> bool:
    if "\x00" in text:
        return False
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    return bool(first) and (first.startswith("#") or first.lower().startswith("host")) \
        and bool(_HOST_LINE.search(text))


# ----------------------------------------------------------------------
# Import: validate everything, then (maybe) write

@dataclass
class ImportPlan:
    """A fully validated import. Nothing has been written yet."""
    preferences: Optional[Dict[str, Any]] = None        # sanitized, merge already applied
    ssh_config: Optional[str] = None
    # inventory active: the whole JSON as it will be after the import (preview;
    # write_plan composes it again on the file as it is at write time)
    inventory: Optional[Dict[str, Any]] = None
    inventory_source: Optional[Dict[str, Any]] = None   # the hosts taken from the backup
    inventory_mode: str = "replace"
    credentials: Optional[Tuple[str, str]] = None
    warnings: List[str] = field(default_factory=list)
    summary: List[str] = field(default_factory=list)


def _host_names(text: str) -> List[str]:
    return [h.name for h in SshConfigDocument(text).hosts() if not h.is_jump]


def _inventory_hosts(data: Dict[str, Any]) -> List[str]:
    return [n for names in inv_mod.Inventory(data).host_lists().values() for n in names]


def _validate_ssh_config(text: str) -> List[str]:
    if "\x00" in text:
        raise BackupError("Config SSH del backup non valido: contiene caratteri binari.")
    if not text.strip():
        raise BackupError("Config SSH del backup vuoto: il tuo file non verrebbe sostituito.")
    if not _HOST_LINE.search(text):
        raise BackupError("Config SSH del backup non valido: nessuna riga Host.")
    try:
        return _host_names(text)
    except Exception as e:
        raise BackupError(f"Config SSH del backup non valido: {e}")


def _merge_pref(key: str, current: Any, new: Any) -> Any:
    if key in ("favorites", "recents"):
        return list(current) + [h for h in new if h not in current]
    if key == "host_groups":
        merged = {g: list(h) for g, h in current.items()}
        for group, hosts in new.items():
            have = merged.setdefault(group, [])
            have += [h for h in hosts if h not in have]
        return merged
    if key in ("group_styles", "color_schemes"):
        # per group / per name: what the file adds is taken, what is already
        # there stays (the same name is not silently restyled by a merge)
        merged = copy.deepcopy(current)
        for name, value in new.items():
            merged.setdefault(name, copy.deepcopy(value))
        return merged
    merged = {h: list(p) for h, p in current.items()}          # file_search_paths
    for host, paths in new.items():
        have = merged.setdefault(host, [])
        have += [p for p in paths if p not in have]
    return merged


def _prepare_preferences(raw: Dict[str, Any], mode: str, warnings: List[str]) -> Dict[str, Any]:
    from ..gui.hotkey_manager import parse_binding
    current = AppSettings.all()
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        if key not in DEFAULTS:
            warnings.append(f"Impostazione sconosciuta ignorata: {key}")
            logging.warning(f"Backup: unknown preference {key!r} ignored")
            continue
        clean = AppSettings._sanitize(key, value)
        if key in _STRICT_PREFS and clean != value:
            warnings.append(f"Valore non valido per {key}, ignorato.")
            continue
        if key == "hotkey" and parse_binding(clean) is None:
            warnings.append(f"Scorciatoia non valida ({clean}), ignorata.")
            continue
        if mode == "merge" and key in _MERGEABLE_PREFS:
            clean = AppSettings._sanitize(key, _merge_pref(key, current[key], clean))
        out[key] = clean
    return out


def _count_changes(old: str, new: str) -> Tuple[int, int]:
    added = removed = 0
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def convert_ssh_config(text: str) -> Tuple[Dict[str, Any], List[str]]:
    """(inventory data, warnings) of an ssh config text, after `ssh -G` has
    confirmed that the generated config behaves identically for every host.
    Raises BackupError (naming the first difference) if it does not."""
    from . import inventory_migrate
    with tempfile.TemporaryDirectory(prefix="sshcm-backup-") as tmp:
        source = Path(tmp) / "config"
        source.write_bytes(text.encode("utf-8"))
        result = inventory_migrate.migrate(source, Path(tmp) / "inventory.json", write=False)
    if not result.ok:
        first = f" Prima differenza: {result.differences[0]}" if result.differences else ""
        raise BackupError(f"Il config SSH del backup non si converte in modo equivalente "
                          f"all'originale: {result.message}{first}")
    return result.inventory.data, list(result.warnings)


def _merge_inventory(current: Dict[str, Any], new: Dict[str, Any],
                     notes: List[str]) -> Dict[str, Any]:
    """`current` plus what `new` has and `current` lacks: hosts by name, jump
    host of an environment without one, rules by pattern, ssh options by key.
    Nothing present is changed; what cannot be added is said in `notes`."""
    out = copy.deepcopy(current)
    used = {n.lower() for n in _inventory_hosts(out)}
    skipped: List[str] = []
    for env, e in (new.get("environments") or {}).items():
        ce = out.setdefault("environments", {}).setdefault(env, {"jump": None, "hosts": []})
        ce.setdefault("hosts", [])
        jump = e.get("jump")
        if ce.get("jump") is None and isinstance(jump, dict):
            if jump["name"].lower() in used:
                skipped.append(jump["name"])
            else:
                ce["jump"] = copy.deepcopy(jump)
                used.add(jump["name"].lower())
        ports = {h["local_port"] for h in ce["hosts"] if "local_port" in h}
        ports |= {f["local_port"] for f in (ce.get("jump") or {}).get("forwards", [])}
        for h in e.get("hosts", []):
            if h["name"].lower() in used:
                continue                                   # already there: kept as it is
            if "local_port" in h and (ce.get("jump") is None or h["local_port"] in ports):
                skipped.append(h["name"])
                continue
            ce["hosts"].append(copy.deepcopy(h))
            used.add(h["name"].lower())
            if "local_port" in h:
                ports.add(h["local_port"])
    if skipped:
        notes.append("Non uniti per conflitto di nome, di porta o senza jump host: "
                     + ", ".join(skipped[:8]) + ("..." if len(skipped) > 8 else ""))
    have = {r["match"] for r in out.get("rules", [])}
    out.setdefault("rules", []).extend(copy.deepcopy(r) for r in new.get("rules", [])
                                       if r["match"] not in have)
    opts = out.setdefault("ssh_options", {})
    lower = {k.lower() for k in opts}
    for k, v in (new.get("ssh_options") or {}).items():
        if k.lower() not in lower:
            opts[k] = copy.deepcopy(v)
    if new.get("raw_ssh_config") and new.get("raw_ssh_config") != out.get("raw_ssh_config"):
        notes.append("Il testo ssh libero (raw_ssh_config) del backup non viene unito.")
    return out


def compose_inventory(current: Dict[str, Any], source: Dict[str, Any], mode: str,
                      notes: Optional[List[str]] = None) -> Dict[str, Any]:
    """The inventory after importing the hosts of `source` over `current`.
    The `preferences` and `groups` of `current` always stay (they are imported
    with the preferences section). Raises BackupError if the result is not valid."""
    notes = [] if notes is None else notes
    if mode == "merge":
        out = _merge_inventory(current, source, notes)
    else:
        out = copy.deepcopy(source)
        for key in _INVENTORY_PREF_KEYS:
            out.pop(key, None)
            if key in current:
                out[key] = copy.deepcopy(current[key])
    try:
        inv_mod.validate_data(out)
    except inv_mod.InventoryError as e:
        raise BackupError(f"Il risultato dell'importazione non è un inventario valido: {e}")
    return out


def plan_import(backup: Backup, sections: Sequence[str], mode: str = "replace",
                passphrase: str = "", ssh_config_path: Optional[Path] = None) -> ImportPlan:
    """Validate and sanitize the `sections` of `backup` against the current
    state. Raises BackupError; never writes anything."""
    if mode not in MODES:
        raise BackupError(f"Modalità di importazione sconosciuta: {mode}.")
    sections = [s for s in READ_SECTIONS if s in sections]
    if not sections:
        raise BackupError("Scegli almeno una cosa da importare.")
    # the hosts are one thing in two shapes: ask for either, get what the file has
    if any(s in sections for s in HOSTS_SECTIONS):
        have = [s for s in ("inventory", "ssh_config") if s in backup.sections]
        if not have:
            raise BackupError(f"Il file non contiene: {SECTION_LABELS['ssh_config']}.")
        sections = [s for s in sections if s not in HOSTS_SECTIONS] + have[:1]
    missing = [s for s in sections if s not in backup.sections]
    if missing:
        raise BackupError(f"Il file non contiene: {SECTION_LABELS[missing[0]]}.")

    plan = ImportPlan(warnings=list(backup.warnings))
    if "preferences" in sections:
        current = AppSettings.all()
        plan.preferences = _prepare_preferences(backup.preferences, mode, plan.warnings)
        new = {**current, **plan.preferences}
        how = "unite alle attuali" if mode == "merge" else "sostituite"
        plan.summary.append(
            f"Preferenze ({how}): {len(plan.preferences)} impostazioni; preferiti "
            f"{len(new['favorites'])} (ora {len(current['favorites'])}), gruppi "
            f"{len(new['host_groups'])} (ora {len(current['host_groups'])})"
            + (f"; stili dei gruppi {len(new['group_styles'])} (ora {len(current['group_styles'])}), "
               f"schemi colore {len(new['color_schemes'])} (ora {len(current['color_schemes'])})"
               if "group_styles" in plan.preferences or "color_schemes" in plan.preferences else ""))
    hosts_section = next((s for s in HOSTS_SECTIONS if s in sections), None)
    if hosts_section and inv_mod.is_active():
        source = backup.inventory
        if source is None:                      # an old backup: ssh config text
            _validate_ssh_config(backup.ssh_config)
            source, notes = convert_ssh_config(backup.ssh_config)
            plan.warnings.extend(notes)
            plan.warnings.append("Config SSH del backup convertito nell'inventario JSON "
                                 "(verificato con ssh -G).")
        current_inv = inv_mod.current()
        if current_inv is None:
            raise BackupError("L'inventario JSON attuale non è valido: correggilo prima di "
                              "importare gli host.")
        plan.inventory = compose_inventory(current_inv.data, source, mode, plan.warnings)
        plan.inventory_source, plan.inventory_mode = source, mode
        old_names = set(_inventory_hosts(current_inv.data))
        new_names = set(_inventory_hosts(plan.inventory))
        how = "uniti" if mode == "merge" else "sostituiti"
        plan.summary.append(
            f"Host e tunnel ({how}, copia in {inv_mod.inventory_path().name}.bak): "
            f"{len(new_names)} host (ora {len(old_names)}); +{len(new_names - old_names)} nuovi, "
            f"-{len(old_names - new_names)} assenti")
    elif hosts_section:
        path = Path(ssh_config_path or SshConfigParser.get_config_path())
        text = backup.ssh_config
        if text is None:                        # an inventory, but the app reads ~/.ssh/config
            text = inv_mod.Inventory(backup.inventory).to_ssh_config(label="backup")
            plan.warnings.append("L'inventario JSON non è attivo: gli host del backup vengono "
                                 "scritti come config SSH generato.")
        names = _validate_ssh_config(text)
        try:
            old_text = path.read_bytes().decode("utf-8") if path.exists() else ""
        except (OSError, UnicodeDecodeError) as e:
            raise BackupError(f"Impossibile leggere {path}: {e}")
        old_names = set(_host_names(old_text)) if old_text.strip() else set()
        added, removed = _count_changes(old_text, text)
        plan.ssh_config = text
        plan.summary.append(
            f"Config SSH (sostituito, copia in {path.name}.bak): {len(names)} host "
            f"(ora {len(old_names)}); +{len(set(names) - old_names)} nuovi, "
            f"-{len(old_names - set(names))} assenti; {added} righe aggiunte, {removed} tolte")
    if "credentials" in sections:
        user, password = decrypt_credentials(backup.credentials, passphrase)
        if not user.strip() or not password:
            raise BackupError("Credenziali del backup incomplete.")
        plan.credentials = (user.strip(), password)
        plan.summary.append(f"Utente e password: utente {user.strip()} "
                            f"(la password in settings.xml viene sostituita)")
    return plan


def replace_document(base: SshConfigDocument, text: str,
                     loaded_text: Optional[str] = None) -> SshConfigDocument:
    """A document holding `text` that saves over the file `base` was loaded
    from: same "changed on disk" check, same config.bak and atomic write as
    any other edit of the settings. `loaded_text` is what the file must still
    contain at save time (default: what `base` saw when it was loaded)."""
    doc = SshConfigDocument(text, base.path)
    doc._loaded_text = base._loaded_text if loaded_text is None else loaded_text
    doc.dirty = True
    return doc


def write_plan(plan: ImportPlan, ssh_config_path: Optional[Path] = None) -> List[str]:
    """Write a validated plan: config, then credentials, then preferences. If
    a step fails the previous ones are undone. Returns what was written."""
    path = Path(ssh_config_path or SshConfigParser.get_config_path())
    written: List[str] = []
    backup_path: Optional[Path] = None
    config_done = False
    old_creds = ConfigLoader.read_maven_credentials_raw()
    inv_path: Optional[Path] = None
    inv_backup: Optional[Path] = None
    inv_done = False
    try:
        if plan.inventory_source is not None:
            inv_path = inv_mod.inventory_path()
            try:
                # the file as it is NOW: preferences / groups changed by someone
                # else since the plan was made are kept
                doc = inv_mod.InventoryDocument.load(inv_path)
                doc.data = compose_inventory(doc.data, plan.inventory_source,
                                             plan.inventory_mode)
                inv_backup = doc.save()
            except (ConfigError, OSError) as e:
                raise BackupError(str(e))
            inv_done = True
            AppSettings._shared_cache["at"] = None
            inv_mod.refresh()
            written.append(f"Host e tunnel importati nel JSON (copia: {inv_backup.name})"
                           if inv_backup else "Host e tunnel importati nel JSON")
        if plan.ssh_config is not None:
            try:
                # loaded and saved in one go: the file as it is right now is
                # the one to compare with (not SshConfigDocument's normalized
                # view of it, which differs for odd line endings)
                current = path.read_bytes().decode("utf-8") if path.exists() else ""
                doc = replace_document(SshConfigDocument.load(path), plan.ssh_config, current)
                backup_path = doc.save()
            except (ConfigError, OSError, UnicodeDecodeError) as e:
                raise BackupError(str(e))
            config_done = True
            written.append(f"Config SSH sostituito (copia: {backup_path.name})"
                           if backup_path else "Config SSH creato")
        if plan.credentials is not None:
            try:
                ConfigLoader.save_maven_credentials(*plan.credentials)
            except ValueError as e:
                raise BackupError(f"Utente e password non importati: {e}")
            written.append("Utente e password aggiornati")
        if plan.preferences is not None:
            AppSettings.update(**plan.preferences)
            written.append(f"Preferenze: {len(plan.preferences)} impostazioni")
    except Exception:
        if inv_done and inv_backup is not None:
            try:
                shutil.copyfile(inv_backup, inv_path)
                inv_mod.refresh()
            except OSError as e:
                logging.error(f"Could not restore {inv_path} after a failed import: {e}")
        if config_done:
            try:
                if backup_path is not None:
                    shutil.copyfile(backup_path, path)
                else:
                    path.unlink(missing_ok=True)
            except OSError as e:
                logging.error(f"Could not restore {path} after a failed import: {e}")
        if plan.credentials is not None and all(old_creds):
            try:
                ConfigLoader.save_maven_credentials(*old_creds)
            except Exception as e:
                logging.error(f"Could not restore the credentials: {e}")
        raise
    logging.info(f"Backup imported: {'; '.join(written)}")
    return written
