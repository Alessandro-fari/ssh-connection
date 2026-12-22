"""
The host inventory: ONE JSON file instead of ~/.ssh/config.

Why: the ssh config is hand-written text that the app had to edit line by line
and that nobody else can read at a glance. The inventory keeps the same
knowledge (environments, jump hosts, tunnels, forwarded ports, descriptions,
wildcard rules, groups, preferences) as plain JSON that several people can
read, diff and edit, on a shared folder if they want.

ssh.exe still needs an ssh config. The app GENERATES one from the JSON
(`Inventory.to_ssh_config`) into its own folder and runs ssh with `-F`; the
user's ~/.ssh/config is never read after the migration and never written.
Migration (`config.inventory_migrate`) builds the JSON from the old file and
refuses unless `ssh -G` resolves every host identically on both.

Schema v1 (every key but `name` and the kind of host is optional; unknown keys
are preserved when the file is saved, so people can add their own):

    {
      "format": "ssh-connection-manager",
      "format_version": 1,
      "ssh_options": {"Ciphers": "aes128-ctr", "ServerAliveInterval": 60},
      "environments": {
        "TEST": {
          "jump": {"name": "login_test", "address": "10.180.22.100",
                   "description": "...", "port": 22, "options": {},
                   "forwards": []},                      # extra, NOT the tunnels
          "hosts": [
            {"name": "app-01", "description": "...",     # behind the jump host
             "destination": "app-server-01", "destination_port": 22,
             "local_port": 2222,                         # the tunnel, defined once
             "forwards": [{"local_port": 8080, "destination": "localhost",
                           "destination_port": 8080, "description": "app",
                           "bind": "127.0.0.1"}],
             "options": {"User": "deploy"}},
            {"name": "direct-01", "hostname": "10.0.0.5", "port": 22}   # direct
          ]
        },
        "PROD": {...}
      },
      "rules": [{"match": "*tf*", "description": "DB test finance",
                 "forwards": [{"local_port": 1524, "destination": "db", "destination_port": 1524}],
                 "options": {}}],
      "groups": {"Settlement": ["app-01"]},
      "preferences": {},
      "raw_ssh_config_head": "",      # only when present: verbatim, BEFORE everything
      "raw_ssh_config": ""            # anything not modelled (Match, Include...), verbatim, AFTER
    }

A tunnel (`local_port`) is written once, on the host: the `LocalForward` of the
jump host's block is emitted by the generator. A host with `local_port` is
reached through its jump host; one with `hostname` is reached directly. The
jump host of an environment must be named `login...` (the launcher and the
keepalive rely on it).

This module: validation with line/column errors, load/save, the generator,
`InventoryDocument` (the editing API the settings dialog uses on
SshConfigDocument today) and the module-level "active inventory" that the rest
of the app asks for the generated ssh config path, the host sections and
endpoints. Nothing activates on import: `activate()` is called by the app.
"""

import copy
import fnmatch
import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..ssh.ssh_config_editor import (
    ENVS, _DEST_RE, _FIRST_TUNNEL_PORT, _LOCAL_HOSTS, _NAME_RE,
    ConfigError, HostEntry, InheritedForward, PortForward, SshConfigDocument)

FORMAT = "ssh-connection-manager"
FORMAT_VERSION = 1

ENV_VAR = "SSHCM_INVENTORY"

_TOP_ORDER = ["format", "format_version", "ssh_options", "raw_ssh_config_head",
              "environments", "rules", "groups", "preferences", "raw_ssh_config"]
_JUMP_ORDER = ["name", "description", "address", "port", "options", "forwards"]
_HOST_ORDER = ["name", "description", "destination", "destination_port", "local_port",
               "hostname", "port", "forwards", "options"]
_FORWARD_ORDER = ["local_port", "destination", "destination_port", "bind", "description"]
_RULE_ORDER = ["match", "description", "forwards", "options"]


# ----------------------------------------------------------------------
# Errors

class InventoryError(ConfigError):
    """Invalid or unusable inventory; the message is for the user (Italian).
    `path` locates the faulty value in the JSON (keys and indices), `line` /
    `column` (1-based) where it is in the text when known."""

    def __init__(self, message: str, path: Optional[List[Any]] = None,
                 line: Optional[int] = None, column: Optional[int] = None,
                 source: Optional[str] = None):
        self.message = message
        self.path = list(path or [])
        self.line = line
        self.column = column
        self.source = source
        where = f" (riga {line}, colonna {column})" if line else ""
        super().__init__(f"{source + ': ' if source else ''}{message}{where}")

    def located(self, line: int, column: int, source: Optional[str]) -> "InventoryError":
        return InventoryError(self.message, self.path, line, column, source)


# ----------------------------------------------------------------------
# Schema validation

def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _fail(path, message) -> None:
    raise InventoryError(message, path)


def _check_text(v, path, what: str, allow_empty: bool = False) -> None:
    if not isinstance(v, str) or (not allow_empty and not v.strip()):
        _fail(path, f"{what}: serve un testo{'' if allow_empty else ' non vuoto'}.")
    if "\n" in v or "\r" in v:
        _fail(path, f"{what}: non può andare a capo.")


def _check_port_value(v, path, what: str) -> None:
    if not _is_int(v):
        _fail(path, f"{what}: serve un numero intero.")
    if not 1 <= v <= 65535:
        _fail(path, f"{what}: valore ammesso tra 1 e 65535 (trovato {v}).")


_OPTION_HINTS = {
    "hostname": 'usa il campo "hostname" (o "address" per il jump host)',
    "port": 'usa il campo "port" (o "local_port" per un tunnel)',
    "localforward": None,
}


def _check_options(opts, path, forbidden: Iterable[str] = ()) -> None:
    if not isinstance(opts, dict):
        _fail(path, 'Serve un oggetto {"Direttiva": valore}.')
    banned = {"host", "match"} | set(forbidden)
    for key, value in opts.items():
        p = path + [key]
        if not isinstance(key, str) or not key.strip() or re.search(r"\s", key):
            _fail(p, f"Nome di direttiva non valido: {key!r}.")
        if key.lower() in banned:
            hint = _OPTION_HINTS.get(key.lower())
            _fail(p, f'La direttiva "{key}" non va in options'
                     f'{": " + hint if hint else " (ha un campo suo)"}.')
        items = value if isinstance(value, list) else [value]
        if isinstance(value, list) and not value:
            _fail(p, f'"{key}": la lista è vuota.')
        for item in items:
            if isinstance(item, bool):
                continue
            if not (_is_int(item) or isinstance(item, str)):
                _fail(p, f'"{key}": il valore deve essere testo, numero o una lista di questi.')
            if isinstance(item, str) and (not item.strip() or "\n" in item or "\r" in item):
                _fail(p, f'"{key}": valore vuoto o su più righe.')


def _check_forwards(fws, path, taken_by: Optional[str] = None) -> None:
    if not isinstance(fws, list):
        _fail(path, 'Serve una lista di porte inoltrate [{"local_port": ...}].')
    seen: Dict[int, int] = {}
    for i, f in enumerate(fws):
        p = path + [i]
        if not isinstance(f, dict):
            _fail(p, "Ogni porta inoltrata è un oggetto con almeno local_port.")
        if "local_port" not in f:
            _fail(p, 'Manca "local_port".')
        _check_port_value(f["local_port"], p + ["local_port"], "Porta locale")
        if "destination" in f:
            _check_text(f["destination"], p + ["destination"], "Destinazione")
            if re.search(r"\s", f["destination"]):
                _fail(p + ["destination"], "Destinazione: niente spazi.")
        if "destination_port" in f:
            _check_port_value(f["destination_port"], p + ["destination_port"], "Porta remota")
        if "description" in f:
            _check_text(f["description"], p + ["description"], "Descrizione", allow_empty=True)
        if "bind" in f:
            _check_text(f["bind"], p + ["bind"], "bind", allow_empty=True)
        port = f["local_port"]
        if port in seen:
            _fail(p + ["local_port"], f"La porta locale {port} è inoltrata due volte da "
                                      f"{taken_by or 'questo blocco'}.")
        seen[port] = i


def validate_data(data) -> None:
    """Raise InventoryError (with the JSON path of the problem) unless `data`
    is a usable inventory."""
    if not isinstance(data, dict):
        _fail([], "Il file deve contenere un oggetto JSON ({ ... }).")
    if data.get("format") != FORMAT:
        _fail(["format"] if "format" in data else [],
              f'Manca "format": "{FORMAT}": non sembra un inventario di SSH Connection Manager.')
    ver = data.get("format_version", 1)
    if not _is_int(ver) or ver < 1:
        _fail(["format_version"], '"format_version" deve essere un intero >= 1.')
    if ver > FORMAT_VERSION:
        _fail(["format_version"], f"Il file è in formato {ver}, più recente di quello che questa "
                                  f"versione capisce ({FORMAT_VERSION}): aggiorna l'applicazione.")
    if "ssh_options" in data:
        _check_options(data["ssh_options"], ["ssh_options"])
    for key in ("raw_ssh_config", "raw_ssh_config_head"):
        if key in data and not isinstance(data[key], str):
            _fail([key], f'"{key}" deve essere un testo.')

    names: Dict[str, List[Any]] = {}

    def claim(name: str, path: List[Any]) -> None:
        low = name.lower()
        if low in names:
            _fail(path + ["name"], f'Il nome "{name}" è già usato da un altro host del file.')
        names[low] = path

    envs = data.get("environments", {})
    if not isinstance(envs, dict):
        _fail(["environments"], 'Serve un oggetto {"TEST": {...}, "PROD": {...}}.')
    for env, e in envs.items():
        ep = ["environments", env]
        if env not in ENVS:
            _fail(ep, f'Ambiente sconosciuto "{env}": ammessi {" e ".join(ENVS)}.')
        if not isinstance(e, dict):
            _fail(ep, f"L'ambiente {env} deve essere un oggetto con jump e hosts.")
        jump = e.get("jump")
        extra_ports: Dict[int, str] = {}
        if jump is not None:
            jp = ep + ["jump"]
            if not isinstance(jump, dict):
                _fail(jp, "Il jump host è un oggetto con almeno name e address.")
            if "name" not in jump:
                _fail(jp, 'Al jump host manca "name".')
            _check_text(jump["name"], jp + ["name"], "Nome del jump host")
            if not _NAME_RE.match(jump["name"]):
                _fail(jp + ["name"], "Nome non valido: solo lettere, cifre, '.', '_' e '-'.")
            if not jump["name"].lower().startswith("login"):
                _fail(jp + ["name"], 'Il jump host deve chiamarsi "login..." (il launcher e il '
                                     'keepalive riconoscono i jump host dal nome).')
            claim(jump["name"], jp)
            for key in ("address", "description"):
                if key in jump:
                    _check_text(jump[key], jp + [key], key, allow_empty=key == "description")
            if "port" in jump:
                _check_port_value(jump["port"], jp + ["port"], "Porta del jump host")
            if "options" in jump:
                _check_options(jump["options"], jp + ["options"], ("hostname", "port"))
            if "forwards" in jump:
                _check_forwards(jump["forwards"], jp + ["forwards"], jump["name"])
                extra_ports = {f["local_port"]: jump["name"] for f in jump["forwards"]}
        hosts = e.get("hosts", [])
        if not isinstance(hosts, list):
            _fail(ep + ["hosts"], "Serve una lista di host.")
        tunnels: Dict[int, str] = {}
        has_tunnel = False
        for i, h in enumerate(hosts):
            hp = ep + ["hosts", i]
            if not isinstance(h, dict):
                _fail(hp, "Ogni host è un oggetto con almeno name.")
            if "name" not in h:
                _fail(hp, 'All\'host manca "name".')
            _check_text(h["name"], hp + ["name"], "Nome host")
            if not _NAME_RE.match(h["name"]):
                _fail(hp + ["name"], "Nome host non valido: solo lettere, cifre, '.', '_' e '-', "
                                     "senza spazi né caratteri jolly.")
            claim(h["name"], hp)
            if "description" in h:
                _check_text(h["description"], hp + ["description"], "Descrizione",
                            allow_empty=True)
            tunnel = "local_port" in h
            if tunnel:
                has_tunnel = True
                if "hostname" in h or "port" in h:
                    _fail(hp, 'Un host con "local_port" (tunnel) non ha "hostname"/"port": '
                              'scegli se è dietro il jump host o diretto.')
                _check_port_value(h["local_port"], hp + ["local_port"], "Porta locale del tunnel")
                if "destination" in h:
                    _check_text(h["destination"], hp + ["destination"], "Destinazione")
                    if re.search(r"\s", h["destination"]):
                        _fail(hp + ["destination"], "Destinazione: niente spazi.")
                if "destination_port" in h:
                    _check_port_value(h["destination_port"], hp + ["destination_port"],
                                      "Porta del server")
                port = h["local_port"]
                if port in tunnels:
                    _fail(hp + ["local_port"], f"La porta locale {port} è già il tunnel di "
                                               f'"{tunnels[port]}" sullo stesso jump host.')
                if port in extra_ports:
                    _fail(hp + ["local_port"], f"La porta locale {port} è già inoltrata dal jump "
                                               f"host {extra_ports[port]}.")
                tunnels[port] = h["name"]
            else:
                if "destination" in h or "destination_port" in h:
                    _fail(hp, 'Con "destination" serve anche "local_port" (la porta del tunnel).')
                if "hostname" not in h:
                    _fail(hp, 'Serve "hostname" (host diretto) oppure "local_port" (host dietro '
                              'il jump host).')
                _check_text(h["hostname"], hp + ["hostname"], "HostName")
                if re.search(r"\s", h["hostname"]):
                    _fail(hp + ["hostname"], "HostName: niente spazi.")
                if "port" in h:
                    _check_port_value(h["port"], hp + ["port"], "Porta")
            if "forwards" in h:
                _check_forwards(h["forwards"], hp + ["forwards"], h["name"])
            if "options" in h:
                _check_options(h["options"], hp + ["options"], ("hostname", "port"))
        if has_tunnel and jump is None:
            _fail(ep, f'Ci sono host con tunnel ma nell\'ambiente {env} manca "jump" '
                      f"(il jump host login_...).")

    rules = data.get("rules", [])
    if not isinstance(rules, list):
        _fail(["rules"], "Serve una lista di regole.")
    for i, r in enumerate(rules):
        rp = ["rules", i]
        if not isinstance(r, dict):
            _fail(rp, 'Ogni regola è un oggetto con almeno "match".')
        if "match" not in r:
            _fail(rp, 'Alla regola manca "match" (es. "*tf*").')
        _check_text(r["match"], rp + ["match"], "match")
        if "description" in r:
            _check_text(r["description"], rp + ["description"], "Descrizione", allow_empty=True)
        if "forwards" in r:
            _check_forwards(r["forwards"], rp + ["forwards"], f'la regola "{r["match"]}"')
        if "options" in r:
            _check_options(r["options"], rp + ["options"])

    groups = data.get("groups", {})
    if not isinstance(groups, dict):
        _fail(["groups"], 'Serve un oggetto {"Gruppo": ["host", ...]}.')
    for g, hosts in groups.items():
        if not isinstance(g, str) or not g.strip():
            _fail(["groups", g], "Il nome del gruppo non può essere vuoto.")
        if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
            _fail(["groups", g], f'Il gruppo "{g}" deve essere una lista di nomi host.')
    if "preferences" in data and not isinstance(data["preferences"], dict):
        _fail(["preferences"], '"preferences" deve essere un oggetto.')


# ----------------------------------------------------------------------
# Position of a value in the JSON text (for line/column in messages)

class _Locator:
    """Minimal JSON scanner: offset of the value at a path of keys/indices."""

    _STR = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
    _LIT = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null")

    def __init__(self, text: str):
        self.t = text
        self.i = 0

    def _ws(self) -> None:
        t = self.t
        while self.i < len(t) and t[self.i] in " \t\r\n﻿":
            self.i += 1

    def _string(self) -> str:
        m = self._STR.match(self.t, self.i)
        if not m:
            raise ValueError
        self.i = m.end()
        return json.loads(m.group(0))

    def _skip(self) -> None:
        self._ws()
        c = self.t[self.i]
        if c == '"':
            self._string()
        elif c in "{[":
            close = "}" if c == "{" else "]"
            self.i += 1
            self._ws()
            if self.t[self.i] == close:
                self.i += 1
                return
            while True:
                if c == "{":
                    self._ws()
                    self._string()
                    self._ws()
                    self.i += 1               # ':'
                self._skip()
                self._ws()
                if self.t[self.i] == ",":
                    self.i += 1
                    continue
                self.i += 1                   # closing bracket
                return
        else:
            m = self._LIT.match(self.t, self.i)
            if not m:
                raise ValueError
            self.i = m.end()

    def find(self, path: List[Any]) -> int:
        self._ws()
        start = self.i
        if not path:
            return start
        c = self.t[self.i]
        key = path[0]
        if c == "{":
            self.i += 1
            while True:
                self._ws()
                if self.t[self.i] == "}":
                    return start
                k = self._string()
                self._ws()
                self.i += 1                   # ':'
                self._ws()
                if k == key:
                    return self.find(path[1:])
                self._skip()
                self._ws()
                if self.t[self.i] == ",":
                    self.i += 1
                    continue
                return start
        if c == "[":
            self.i += 1
            n = 0
            while True:
                self._ws()
                if self.t[self.i] == "]":
                    return start
                if n == key:
                    return self.find(path[1:])
                self._skip()
                n += 1
                self._ws()
                if self.t[self.i] == ",":
                    self.i += 1
                    continue
                return start
        return start


def locate(text: str, path: List[Any]) -> Tuple[int, int]:
    """(line, column), 1-based, of the value at `path` (best effort: the
    closest container if the path is not found)."""
    try:
        off = _Locator(text).find(path)
    except (ValueError, IndexError):
        off = 0
    line = text.count("\n", 0, off) + 1
    col = off - (text.rfind("\n", 0, off) + 1) + 1
    return line, col


# ----------------------------------------------------------------------
# Data helpers

def new_data() -> Dict[str, Any]:
    return {"format": FORMAT, "format_version": FORMAT_VERSION, "ssh_options": {},
            "environments": {}, "rules": [], "groups": {}, "preferences": {},
            "raw_ssh_config": ""}


def _ordered(d: Dict[str, Any], order: List[str]) -> Dict[str, Any]:
    out = {k: d[k] for k in order if k in d}
    out.update({k: v for k, v in d.items() if k not in out})
    return out


def _ordered_forwards(fws: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [_ordered(f, _FORWARD_ORDER) for f in fws]


def _canonical(data: Dict[str, Any]) -> Dict[str, Any]:
    """`data` with the keys in the stable order the file is written in."""
    def with_forwards(d: Dict[str, Any], order: List[str]) -> Dict[str, Any]:
        d = dict(d)
        if isinstance(d.get("forwards"), list):
            d["forwards"] = _ordered_forwards(d["forwards"])
        return _ordered(d, order)

    out = copy.deepcopy(data)
    envs = out.get("environments")
    if isinstance(envs, dict):
        for name, env in list(envs.items()):
            env = dict(env)
            if isinstance(env.get("jump"), dict):
                env["jump"] = with_forwards(env["jump"], _JUMP_ORDER)
            if isinstance(env.get("hosts"), list):
                env["hosts"] = [with_forwards(h, _HOST_ORDER) for h in env["hosts"]]
            envs[name] = _ordered(env, ["jump", "hosts"])
    if isinstance(out.get("rules"), list):
        out["rules"] = [with_forwards(r, _RULE_ORDER) for r in out["rules"]]
    return _ordered(out, _TOP_ORDER)


def _norm_desc(description: Optional[str]) -> str:
    return " ".join((description or "").split())


def _portforward(f: Dict[str, Any], origin: Optional[int]) -> PortForward:
    bind = f.get("bind", "")
    return PortForward(f["local_port"], f.get("destination", "localhost") or "localhost",
                       f.get("destination_port", f["local_port"]),
                       f.get("description", ""), bind + ":" if bind else "", origin=origin)


def _forward_dict(f: PortForward, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    d = dict(base or {})
    d["local_port"] = f.local_port
    d["destination"] = f.dest
    d["destination_port"] = f.dest_port if f.dest_port is not None else f.local_port
    if f.description:
        d["description"] = f.description
    else:
        d.pop("description", None)
    if f.bind:
        d["bind"] = f.bind[:-1] if f.bind.endswith(":") else f.bind
    else:
        d.pop("bind", None)
    return d


# ----------------------------------------------------------------------
# ssh_config generator

_HEADER_BAR = "#" * 44


def _defang(text: str) -> str:
    """Comment text that cannot be taken for a section header by the text
    parsers (a comment containing TEST or PROD switches the section): a
    zero-width space breaks the words, ssh ignores comments anyway."""
    text = re.sub(r"(?i)t(?=est)", lambda m: m.group(0) + "​", text)
    return re.sub(r"(?i)p(?=rod)", lambda m: m.group(0) + "​", text)


def _comment_lines(text: str, indent: str = "") -> List[str]:
    return [f"{indent}# {_defang(line)}".rstrip() for line in (text or "").splitlines() if line.strip()]


def _option_lines(opts: Dict[str, Any], indent: str) -> List[str]:
    out = []
    for key, value in (opts or {}).items():
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, bool):
                item = "yes" if item else "no"
            out.append(f"{indent}{key} {item}")
    return out


def _forward_lines(fws: Iterable[Dict[str, Any]], indent: str) -> List[str]:
    out = []
    for f in fws or []:
        out += _comment_lines(f.get("description", ""), indent)
        bind = f"{f['bind']}:" if f.get("bind") else ""
        dest = f.get("destination", "localhost") or "localhost"
        out.append(f"{indent}LocalForward {bind}{f['local_port']} "
                   f"{dest}:{f.get('destination_port', f['local_port'])}")
    return out


_IND = "    "


class _Generated:
    """Builds the ssh_config text of an inventory."""

    def __init__(self, data: Dict[str, Any], label: str = ""):
        self.d = data
        self.label = label

    def text(self) -> str:
        d = self.d
        out: List[str] = [f"# GENERATO da {_defang(self.label or 'ssh-connection.json')}: "
                          f"non modificare, si rigenera quando il JSON cambia."]
        head = d.get("raw_ssh_config_head", "")
        if head.strip():
            out += ["", head.rstrip("\r\n")]
        for env in ENVS:
            e = d.get("environments", {}).get(env)
            if not e:
                continue
            out += ["", _HEADER_BAR, "#" + env.center(42) + "#", _HEADER_BAR]
            jump = e.get("jump")
            tunnels = [h for h in e.get("hosts", []) if "local_port" in h]
            if jump:
                out += [""] + _comment_lines(jump.get("description", ""))
                out.append(f"Host {jump['name']}")
                if jump.get("address"):
                    out.append(f"{_IND}HostName {jump['address']}")
                if "port" in jump:
                    out.append(f"{_IND}Port {jump['port']}")
                out += _option_lines(jump.get("options"), _IND)
                for h in tunnels:
                    out.append(f"{_IND}LocalForward {h['local_port']} "
                               f"{h.get('destination') or h['name']}:{h.get('destination_port', 22)}")
                out += _forward_lines(jump.get("forwards"), _IND)
            for h in e.get("hosts", []):
                out += [""] + _comment_lines(h.get("description", ""))
                out.append(f"Host {h['name']}")
                if "local_port" in h:
                    out += [f"{_IND}HostName localhost", f"{_IND}Port {h['local_port']}"]
                else:
                    out.append(f"{_IND}HostName {h['hostname']}")
                    if "port" in h:
                        out.append(f"{_IND}Port {h['port']}")
                out += _forward_lines(h.get("forwards"), _IND)
                out += _option_lines(h.get("options"), _IND)
        for r in d.get("rules", []):
            out += [""] + _comment_lines(r.get("description", ""))
            out.append(f"Host {r['match']}")
            out += _forward_lines(r.get("forwards"), _IND)
            out += _option_lines(r.get("options"), _IND)
        if d.get("ssh_options"):
            out += ["", "Host *"] + _option_lines(d["ssh_options"], _IND)
        raw = d.get("raw_ssh_config", "")
        if raw.strip():
            out += ["", raw.rstrip("\r\n")]
        return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# The inventory (data + file)

def _decode(raw: bytes, source: str) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise InventoryError(f"Il file non è UTF-8 valido ({e.reason}, byte {e.start}).",
                             source=source)


class Inventory:
    """The JSON document: validation, load/save, ssh config generation and
    read-only queries. `InventoryDocument` adds the editing API."""

    def __init__(self, data: Optional[Dict[str, Any]] = None, path: Optional[Path] = None):
        self.data: Dict[str, Any] = data if data is not None else new_data()
        self.path = Path(path) if path else None
        self.warnings: List[str] = []
        self.dirty = False
        self._loaded_hash: Optional[str] = None

    # -- file ---------------------------------------------------------

    @classmethod
    def from_text(cls, text: str, path: Optional[Path] = None) -> "Inventory":
        source = Path(path).name if path else None
        if not text.strip():
            raise InventoryError("Il file è vuoto.", source=source)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise InventoryError(f"JSON non valido: {e.msg}", line=e.lineno, column=e.colno,
                                 source=source)
        try:
            validate_data(data)
        except InventoryError as e:
            line, col = locate(text, e.path)
            raise e.located(line, col, source)
        return cls(data, path)

    @classmethod
    def from_bytes(cls, raw: bytes, path: Optional[Path] = None) -> "Inventory":
        text = _decode(raw, Path(path).name if path else "")
        inv = cls.from_text(text, path)
        inv._loaded_hash = hashlib.sha256(raw).hexdigest()
        return inv

    @classmethod
    def load(cls, path) -> "Inventory":
        path = Path(path)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise InventoryError(f"Il file non esiste: {path}", source=path.name)
        except OSError as e:
            raise InventoryError(f"Impossibile leggere {path}: {e}", source=path.name)
        return cls.from_bytes(raw, path)

    def validate(self) -> None:
        try:
            validate_data(self.data)
        except InventoryError as e:
            line, col = locate(self.text(), e.path)
            raise e.located(line, col, self.path.name if self.path else None)

    def text(self) -> str:
        """The file as it is written: stable key order, indent 2, UTF-8, LF."""
        return json.dumps(_canonical(self.data), ensure_ascii=False, indent=2) + "\n"

    def save(self) -> Optional[Path]:
        """Write the file atomically (backup of the previous version first).
        Refuses an invalid inventory, a file that changed on disk since it was
        loaded and a file this document never read. Returns the backup path."""
        if self.path is None:
            raise ConfigError("Nessun file associato.")
        self.validate()
        path = self.path
        try:
            current = path.read_bytes() if path.exists() else None
        except OSError as e:
            raise ConfigError(f"Impossibile leggere {path}: {e}")
        if current is not None:
            if self._loaded_hash is None:
                raise ConfigError(f"{path.name} esiste già e non è stato letto da questa sessione: "
                                  f"non lo sovrascrivo.")
            if hashlib.sha256(current).hexdigest() != self._loaded_hash:
                raise ConfigError(f"{path.name} è stato modificato da un altro programma dopo "
                                  f"l'apertura: chiudi e riapri per ricaricarlo (le modifiche non "
                                  f"sono state salvate).")
        elif self._loaded_hash is not None:
            raise ConfigError(f"{path.name} è sparito dal disco dopo l'apertura: non lo ricreo "
                              f"da solo, ricontrolla il percorso.")
        backup = None
        raw = self.text().encode("utf-8")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if current is not None:
                backup = path.with_name(path.name + ".bak")
                backup.write_bytes(current)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, path)
        except OSError as e:
            raise ConfigError(f"Impossibile scrivere {path}: {e}")
        self._loaded_hash = hashlib.sha256(raw).hexdigest()
        self.dirty = False
        return backup

    def to_ssh_config(self, label: str = "") -> str:
        return _Generated(self.data, label or (self.path.name if self.path else "")).text()

    # -- read-only queries ----------------------------------------------

    def _envs(self) -> Dict[str, Dict[str, Any]]:
        return self.data.get("environments", {})

    def _iter(self) -> Iterable[Tuple[str, Dict[str, Any], bool]]:
        """(env, dict, is_jump) in the order of the file: jump first."""
        for env in ENVS:
            e = self._envs().get(env)
            if not e:
                continue
            if e.get("jump"):
                yield env, e["jump"], True
            for h in e.get("hosts", []):
                yield env, h, False

    def _find(self, name: str) -> Optional[Tuple[str, Dict[str, Any], bool]]:
        return next((t for t in self._iter() if t[1]["name"] == name), None)

    def host_lists(self) -> Dict[str, List[str]]:
        """{"TEST": [jump, hosts...], "PROD": [...]} in file order."""
        return {env: [d["name"] for e2, d, _ in self._iter() if e2 == env] for env in ENVS}

    def env_of(self, name: str) -> Optional[str]:
        t = self._find(name)
        return t[0] if t else None

    def jump_host(self, env: str) -> Optional[str]:
        j = (self._envs().get(env) or {}).get("jump")
        return j["name"] if j else None

    def jump_of(self, name: str) -> Optional[str]:
        """The jump host `name` goes through (None for a jump host itself and
        for unknown names): the one of its environment, as the launcher takes
        it, whether `name` actually uses a tunnel or not."""
        t = self._find(name)
        if not t or t[2]:
            return None
        return self.jump_host(t[0])

    def endpoint(self, name: str) -> Optional[Tuple[str, int]]:
        """(HostName, Port) of `name` as SshLauncher._host_endpoint reads them
        from the config: localhost + tunnel port behind a jump host, the real
        pair for a direct host with both; None otherwise (jump hosts)."""
        t = self._find(name)
        if not t:
            return None
        _, d, is_jump = t
        if is_jump:
            return (d["address"], d["port"]) if d.get("address") and d.get("port") else None
        if "local_port" in d:
            return "localhost", d["local_port"]
        if d.get("hostname") and d.get("port"):
            return d["hostname"], d["port"]
        return None

    def _rules_for(self, name: str) -> List[Dict[str, Any]]:
        low = name.lower()
        out = []
        for r in self.data.get("rules", []):
            pats = r["match"].split()
            if any(p.lower() == low for p in pats):
                continue
            pos = [p.lower() for p in pats if not p.startswith("!")]
            neg = [p[1:].lower() for p in pats if p.startswith("!")]
            if any(fnmatch.fnmatchcase(low, p) for p in pos) and \
                    not any(fnmatch.fnmatchcase(low, p) for p in neg):
                out.append(r)
        return out

    def forwards_of(self, name: str) -> List[PortForward]:
        """LocalForwards ssh opens with the session of `name`, from the model:
        its own (a jump host: its tunnels and extras), those of the rules that
        match it and the ones in `ssh_options`. `ssh -G` stays authoritative."""
        t = self._find(name)
        out: List[PortForward] = []
        if t:
            env, d, is_jump = t
            if is_jump:
                for h in self._envs()[env].get("hosts", []):
                    if "local_port" in h:
                        out.append(PortForward(h["local_port"], h.get("destination") or h["name"],
                                               h.get("destination_port", 22)))
            out += [_portforward(f, None) for f in d.get("forwards", [])]
        for r in self._rules_for(name):
            out += [_portforward(f, None) for f in r.get("forwards", [])]
        raw = (self.data.get("ssh_options", {}).get("LocalForward")
               or self.data.get("ssh_options", {}).get("localforward"))
        for value in (raw if isinstance(raw, list) else [raw] if raw else []):
            parts = str(value).split()
            if len(parts) == 2:
                try:
                    lp = int(parts[0].rpartition(":")[2])
                    dest, _, dport = parts[1].rpartition(":")
                    out.append(PortForward(lp, dest, int(dport)))
                except ValueError:
                    pass
        return out


# ----------------------------------------------------------------------
# Editing API (the same the settings dialog uses on SshConfigDocument)

class InventoryDocument(Inventory):
    """`SshConfigDocument`'s public API over the JSON, so the dialog changes
    only how it loads. Differences, all deliberate:

    - there is no `lines`: take `snap = doc.snapshot()` where the dialog
      took `(list(doc.lines), doc.dirty)`, and `doc.restore(snap)` where it did
      `doc.lines[:], doc.dirty = snapshot` (`doc.lines` raises on purpose: a
      silent no-op there would lose the "all or nothing" guarantee);
    - every edit is validated BEFORE it touches the data;
    - a description may name TEST / PROD: the generator defangs comments, so
      the "naming the other environment" restriction is gone;
    - there are no duplicate or multi-name hosts (`editable` is always True,
      `duplicate` False): migration merges duplicates;
    - renaming or deleting a host also renames / drops it in `groups`.
    """

    @property
    def lines(self):
        raise AttributeError("InventoryDocument non ha 'lines': usa snapshot() / restore().")

    def snapshot(self):
        return copy.deepcopy(self.data), self.dirty

    def restore(self, snapshot) -> None:
        data, dirty = snapshot
        self.data = copy.deepcopy(data)
        self.dirty = dirty

    # -- queries --------------------------------------------------------

    def _entry(self, env: str, d: Dict[str, Any], is_jump: bool) -> HostEntry:
        desc = d.get("description", "")
        if is_jump:
            addr = d.get("address", "")
            return HostEntry(d["name"], env, desc, True, False, addr, d.get("port"),
                             addr, d.get("port"), True, False)
        if "local_port" in d:
            return HostEntry(d["name"], env, desc, False, True, "localhost", d["local_port"],
                             d.get("destination") or d["name"], d.get("destination_port", 22),
                             True, False)
        return HostEntry(d["name"], env, desc, False, False, d["hostname"], d.get("port"),
                         d["hostname"], d.get("port"), True, False)

    def hosts(self) -> List[HostEntry]:
        return [self._entry(env, d, j) for env, d, j in self._iter()]

    def host(self, name: str) -> Optional[HostEntry]:
        return next((h for h in self.hosts() if h.name == name), None)

    def host_names(self):
        return {h.name for h in self.hosts()}

    def _all_local_ports(self) -> Dict[int, str]:
        ports: Dict[int, str] = {}
        for env, d, is_jump in self._iter():
            if is_jump:                       # the tunnels live in the jump host's block
                for h in self._envs()[env].get("hosts", []):
                    if "local_port" in h:
                        ports.setdefault(h["local_port"], d["name"])
            for f in d.get("forwards", []):
                ports.setdefault(f["local_port"], d["name"])
        for r in self.data.get("rules", []):
            for f in r.get("forwards", []):
                ports.setdefault(f["local_port"], r["match"])
        return ports

    def next_free_port(self, env: str) -> int:
        used = self._all_local_ports()
        e = self._envs().get(env) or {}
        mine = [h["local_port"] for h in e.get("hosts", []) if "local_port" in h]
        mine += [f["local_port"] for f in (e.get("jump") or {}).get("forwards", [])]
        port = max(mine) + 1 if mine else _FIRST_TUNNEL_PORT.get(env, 2222)
        while port in used:
            port += 1
        return port

    # -- validation (same messages as the text editor) -------------------

    def _check_name(self, name: str, current: Optional[str] = None) -> None:
        if not _NAME_RE.match(name or ""):
            raise ConfigError("Nome host non valido: solo lettere, cifre, '.', '_' e '-', "
                              "senza spazi né caratteri jolly.")
        if name.lower() != (current or "").lower() and any(
                d["name"].lower() == name.lower() for _, d, _ in self._iter()):
            raise ConfigError(f"Esiste già un host {name} nel config.")

    def _check_local_port(self, port: int, own: Optional[int] = None) -> None:
        used = self._all_local_ports()
        if port != own and port in used:
            raise ConfigError(f"La porta locale {port} è già usata da un LocalForward "
                              f"di \"{used[port]}\".")

    def _jump(self, env: str) -> Dict[str, Any]:
        j = (self._envs().get(env) or {}).get("jump")
        if not j:
            raise ConfigError(f"Nella sezione {env} non c'è un jump host (login_...).")
        return j

    # -- operations ------------------------------------------------------

    def add_host(self, env: str, name: str, dest: str = "", dest_port=22,
                 local_port=None, description: str = "") -> HostEntry:
        if env not in ENVS:
            raise ConfigError("Ambiente non valido.")
        name = (name or "").strip()
        self._check_name(name)
        dest = (dest or "").strip() or name
        SshConfigDocument._check_dest(dest)
        dest_port = SshConfigDocument._check_port(dest_port, "Porta del server")
        description = _norm_desc(description)
        self._jump(env)
        local = (SshConfigDocument._check_port(local_port, "Porta locale")
                 if local_port not in (None, "") else self.next_free_port(env))
        self._check_local_port(local)
        host: Dict[str, Any] = {"name": name}
        if description:
            host["description"] = description
        host.update(destination=dest, destination_port=dest_port, local_port=local)
        self._envs()[env].setdefault("hosts", []).append(host)
        self.dirty = True
        return self.host(name)

    def update_host(self, name: str, new_name: Optional[str] = None, dest: Optional[str] = None,
                    dest_port=None, local_port=None, description: Optional[str] = None,
                    hostname: Optional[str] = None, port=None) -> HostEntry:
        entry = self.host(name)
        if entry is None:
            raise ConfigError(f"Host {name} non trovato nel config.")
        new_name = (new_name or name).strip()
        if entry.is_jump and new_name != name:
            raise ConfigError("Il nome del jump host non si può cambiare: lo usano Init e i tunnel.")
        self._check_name(new_name, current=name)
        if description is not None:
            description = _norm_desc(description)
        _, d, _ = self._find(name)
        changes: Dict[str, Any] = {}
        if entry.kind == "tunnel":
            dest = (dest if dest is not None else entry.dest).strip()
            SshConfigDocument._check_dest(dest)
            dport = SshConfigDocument._check_port(
                dest_port if dest_port not in (None, "") else entry.dest_port, "Porta del server")
            local = SshConfigDocument._check_port(
                local_port if local_port not in (None, "") else entry.port, "Porta locale")
            self._check_local_port(local, own=entry.port)
            changes.update(destination=dest, destination_port=dport, local_port=local)
        else:
            key = "address" if entry.is_jump else "hostname"
            if hostname is not None:
                hostname = hostname.strip()
                SshConfigDocument._check_dest(hostname)
                changes[key] = hostname
            if port not in (None, ""):
                changes["port"] = SshConfigDocument._check_port(port, "Porta")
        d.update(changes)
        if description is not None:
            if description:
                d["description"] = description
            else:
                d.pop("description", None)
        if new_name != name:
            d["name"] = new_name
            groups = self.data.get("groups", {})
            for g, members in groups.items():
                groups[g] = list(dict.fromkeys(new_name if h == name else h for h in members))
        self.dirty = True
        return self.host(new_name)

    def delete_host(self, name: str) -> None:
        entry = self.host(name)
        if entry is None:
            raise ConfigError(f"Host {name} non trovato nel config.")
        if entry.is_jump:
            raise ConfigError("Il jump host non si può eliminare da qui.")
        hosts = self._envs()[entry.env]["hosts"]
        hosts[:] = [h for h in hosts if h["name"] != name]
        groups = self.data.get("groups", {})
        for g, members in groups.items():
            groups[g] = [h for h in members if h != name]
        self.dirty = True

    def set_jump_hostname(self, env: str, hostname: str) -> None:
        j = self.jump_host(env)
        if j is None:
            raise ConfigError(f"Nella sezione {env} non c'è un jump host (login_...).")
        self.update_host(j, hostname=hostname)

    # -- port forwards of a host -----------------------------------------

    def forwards(self, name: str) -> List[PortForward]:
        t = self._find(name)
        if t is None:
            return []
        return [_portforward(f, n) for n, f in enumerate(t[1].get("forwards", []))]

    def inherited_forwards(self, name: str) -> List[InheritedForward]:
        """LocalForwards `name` gets from the `rules` that match it."""
        return [InheritedForward(r["match"], r.get("description", ""), _portforward(f, None))
                for r in self._rules_for(name) for f in r.get("forwards", [])]

    def check_forwards(self, name: str, env: str, forwards: List[PortForward],
                       current: Optional[str] = None) -> Tuple[List[PortForward], List[str]]:
        """See SshConfigDocument.check_forwards: (normalized forwards,
        warnings), ConfigError for what would not work."""
        cur = self._find(current) if current else None
        old = cur[1].get("forwards", []) if cur else []
        old_desc = [f.get("description", "") for f in old]
        out: List[PortForward] = []
        seen = set()
        for f in forwards:
            local = SshConfigDocument._check_port(f.local_port, "Porta locale")
            dest = (f.dest or "").strip() or "localhost"
            SshConfigDocument._check_dest(dest)
            dport = SshConfigDocument._check_port(
                f.dest_port if f.dest_port not in (None, "") else local, "Porta remota")
            desc = f.description or ""
            if f.origin is None or f.origin >= len(old_desc) or desc != old_desc[f.origin]:
                desc = _norm_desc(desc)
            if local in seen:
                raise ConfigError(f"La porta locale {local} è inoltrata due volte da questo host.")
            seen.add(local)
            out.append(PortForward(local, dest, dport, desc, f.bind, f.origin))

        jumps = {j for j in (self.jump_host(e) for e in ENVS) if j}
        jump_ports: Dict[int, str] = {}
        for env2, d, is_jump in self._iter():
            if not is_jump:
                continue
            for h in self._envs()[env2].get("hosts", []):
                if "local_port" in h:
                    jump_ports.setdefault(h["local_port"],
                                          f"del tunnel di {d['name']} verso "
                                          f"{h.get('destination') or h['name']}:"
                                          f"{h.get('destination_port', 22)}")
            for f in d.get("forwards", []):
                jump_ports.setdefault(f["local_port"],
                                      f"del tunnel di {d['name']} verso "
                                      f"{f.get('destination', 'localhost')}:"
                                      f"{f.get('destination_port', f['local_port'])}")
        applying = self._rules_for(name)
        applying_ports: Dict[int, str] = {}
        for r in applying:
            for f in r.get("forwards", []):
                applying_ports.setdefault(f["local_port"], r["match"])
        others: Dict[int, List[str]] = {}
        for _, d, is_jump in self._iter():
            if is_jump or d["name"] in jumps or (cur and d is cur[1]):
                continue
            for f in d.get("forwards", []):
                others.setdefault(f["local_port"], []).append(d["name"])

        warnings = []
        for f in out:
            if f.origin is not None and f.origin < len(old) \
                    and old[f.origin]["local_port"] == f.local_port:
                continue                       # already there, untouched
            p = f.local_port
            if p in jump_ports:
                raise ConfigError(f"La porta locale {p} è già usata: è la porta {jump_ports[p]}, "
                                  f"sempre aperta insieme al jump host.")
            if p in applying_ports:
                raise ConfigError(f"La porta locale {p} è già inoltrata a questo host dal "
                                  f"blocco \"Host {applying_ports[p]}\".")
            if p in others:
                warnings.append(f"La porta locale {p} è inoltrata anche da "
                                f"{', '.join(others[p])}: le due sessioni non potranno essere "
                                f"aperte insieme.")
        return out, warnings

    def set_forwards(self, name: str, forwards: List[PortForward]) -> None:
        """Make `forwards` the forwarded ports of `name`, in the given order.
        Entries keep `origin` from forwards(): their unknown keys survive."""
        entry = self.host(name)
        if entry is None:
            raise ConfigError(f"Host {name} non trovato nel config.")
        if entry.is_jump:
            raise ConfigError("Le porte del jump host sono i tunnel degli host: si gestiscono "
                              "dai singoli host.")
        forwards, _ = self.check_forwards(name, entry.env, forwards, current=name)
        _, d, _ = self._find(name)
        old = d.get("forwards", [])
        new = []
        for f in forwards:
            base = old[f.origin] if f.origin is not None and f.origin < len(old) else None
            new.append(_forward_dict(f, base))
        if new == old:
            return
        if new:
            d["forwards"] = new
        else:
            d.pop("forwards", None)
        self.dirty = True

    # -- the rules (DB tunnels Init holds open) --------------------------

    def _rule(self, match: str) -> Optional[Dict[str, Any]]:
        return next((r for r in self.data.get("rules", []) if r["match"] == match.strip()), None)

    def matching_rules(self, name: str) -> List[str]:
        """Patterns of the rules that apply to `name`, even those without forwards."""
        return [r["match"] for r in self._rules_for(name)]

    def rule_forwards(self, match: str) -> List[PortForward]:
        r = self._rule(match)
        return [] if r is None else [_portforward(f, n) for n, f in enumerate(r.get("forwards", []))]

    def check_rule_forwards(self, match: str, env: str, forwards: List[PortForward]
                            ) -> Tuple[List[PortForward], List[str]]:
        """Normalized forwards and warnings for the rule `match`; ConfigError for
        what would not work (see SshConfigDocument.check_rule_forwards)."""
        r = self._rule(match)
        old = r.get("forwards", []) if r else []
        old_desc = [f.get("description", "") for f in old]
        out: List[PortForward] = []
        seen = set()
        for f in forwards:
            local = SshConfigDocument._check_port(f.local_port, "Porta locale")
            dest = (f.dest or "").strip() or "localhost"
            SshConfigDocument._check_dest(dest)
            dport = SshConfigDocument._check_port(
                f.dest_port if f.dest_port not in (None, "") else local, "Porta remota")
            desc = f.description or ""
            if f.origin is None or f.origin >= len(old_desc) or desc != old_desc[f.origin]:
                desc = _norm_desc(desc)
            if local in seen:
                raise ConfigError(f"La porta locale {local} è inoltrata due volte dalla regola "
                                  f"\"{match}\".")
            seen.add(local)
            out.append(PortForward(local, dest, dport, desc, f.bind, f.origin))
        jump_ports: Dict[int, str] = {}
        for env2, d, is_jump in self._iter():
            if not is_jump:
                continue
            for h in self._envs()[env2].get("hosts", []):
                if "local_port" in h:
                    jump_ports.setdefault(h["local_port"], f"del tunnel di {d['name']} verso "
                                          f"{h.get('destination') or h['name']}:"
                                          f"{h.get('destination_port', 22)}")
            for f in d.get("forwards", []):
                jump_ports.setdefault(f["local_port"], f"del tunnel di {d['name']} verso "
                                      f"{f.get('destination', 'localhost')}:"
                                      f"{f.get('destination_port', f['local_port'])}")
        others: Dict[int, List[str]] = {}
        for r2 in self.data.get("rules", []):
            if r is not None and r2 is r:
                continue
            for f in r2.get("forwards", []):
                others.setdefault(f["local_port"], []).append(r2["match"])
        warnings = []
        for f in out:
            if f.origin is not None and f.origin < len(old) \
                    and old[f.origin]["local_port"] == f.local_port:
                continue
            p = f.local_port
            if p in jump_ports:
                raise ConfigError(f"La porta locale {p} è già usata: è la porta {jump_ports[p]}, "
                                  f"sempre aperta insieme al jump host.")
            if p in others:
                warnings.append(f"La porta locale {p} è inoltrata anche da "
                                f"{', '.join(others[p])}: le due sessioni non potranno essere "
                                f"aperte insieme.")
        return out, warnings

    def set_rule_forwards(self, match: str, env: str, forwards: List[PortForward],
                          description: str = "") -> None:
        """Make `forwards` the ports of the rule `match`; a rule that does not
        exist yet is created (with `description`) at the end of `rules`."""
        match = match.strip()
        if not match:
            raise ConfigError("Serve il pattern della regola (es. *it1te*).")
        forwards, _ = self.check_rule_forwards(match, env, forwards)
        r = self._rule(match)
        if r is None:
            if not forwards:
                return
            r = {"match": match}
            if description:
                r["description"] = _norm_desc(description)
            self.data.setdefault("rules", []).append(r)
            self.dirty = True
        old = r.get("forwards", [])
        new = []
        for f in forwards:
            base = old[f.origin] if f.origin is not None and f.origin < len(old) else None
            new.append(_forward_dict(f, base))
        if new == old:
            return
        if new:
            r["forwards"] = new
        else:
            r.pop("forwards", None)
        self.dirty = True


# ----------------------------------------------------------------------
# The active inventory (what the rest of the app asks)

_lock = threading.RLock()
_override: Optional[Path] = None
_state: Dict[str, Any] = {}


def _reset_state() -> None:
    _state.clear()
    _state.update(active=False, json=None, ssh=None, sig=None, hash=None, error=None, inv=None)


_reset_state()


def default_inventory_path() -> Path:
    return Path.home() / ".ssh_connection" / "ssh-connection.json"


def default_ssh_config_path() -> Path:
    return Path.home() / ".ssh_connection" / "ssh_config"


def set_configured_path(path) -> None:
    """In-memory override of the inventory path (None = back to the default)."""
    global _override
    _override = Path(path) if path else None


def configured_path() -> Path:
    """Where the inventory is: the in-memory override, else $SSHCM_INVENTORY,
    else ~/.ssh_connection/ssh-connection.json. (Phase 2 will read the choice
    the user made in the settings from its local file.)"""
    if _override is not None:
        return _override
    env = os.environ.get(ENV_VAR, "").strip()
    return Path(env) if env else default_inventory_path()


def activate(path=None, ssh_config=None) -> None:
    """Make the inventory the source of the app's hosts. Explicit: called by
    the app at start and by the CLI modes, never on import. Reads the file now;
    an invalid one leaves `last_error()` set (and the app on its last good
    version, if any)."""
    with _lock:
        _reset_state()
        _state.update(active=True,
                      json=Path(path) if path else configured_path(),
                      ssh=Path(ssh_config) if ssh_config else default_ssh_config_path())
        refresh()


def deactivate() -> None:
    with _lock:
        _reset_state()


def is_active() -> bool:
    return bool(_state["active"])


def inventory_path() -> Optional[Path]:
    return _state["json"]


def last_error() -> Optional[InventoryError]:
    return _state["error"]


def _write_generated(text: str) -> None:
    gp: Path = _state["ssh"]
    raw = text.encode("utf-8")
    try:
        if gp.exists() and gp.read_bytes() == raw:
            return
        gp.parent.mkdir(parents=True, exist_ok=True)
        tmp = gp.with_name(gp.name + ".tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, gp)
        logging.info(f"ssh config regenerated from the inventory: {gp}")
    except OSError as e:
        _state["error"] = InventoryError(f"Impossibile scrivere il config ssh generato {gp}: {e}")
        logging.error(str(_state["error"]))


def refresh() -> bool:
    """Reload the inventory if the file changed (mtime/size, then content) and
    regenerate the ssh config only if the content did. A file that does not
    read or validate never raises: the last good version stays in use and
    `last_error()` says what is wrong. True when a new version was loaded."""
    with _lock:
        if not _state["active"]:
            return False
        jp: Path = _state["json"]
        name = jp.name
        try:
            st = jp.stat()
        except OSError:
            if _state["sig"] != "missing":
                _state["sig"] = "missing"
                _state["error"] = InventoryError(f"Il file non esiste: {jp}", source=name)
                logging.warning(str(_state["error"]))
            return False
        sig = (st.st_mtime_ns, st.st_size)
        if sig == _state["sig"]:
            return False
        _state["sig"] = sig
        try:
            raw = jp.read_bytes()
        except OSError as e:
            _state["error"] = InventoryError(f"Impossibile leggere {jp}: {e}", source=name)
            return False
        digest = hashlib.sha256(raw).hexdigest()
        if digest == _state["hash"]:
            return False                      # touched, not changed
        _state["hash"] = digest
        try:
            inv = InventoryDocument.from_bytes(raw, jp)
            text = inv.to_ssh_config(label=name)
        except InventoryError as e:
            _state["error"] = e
            logging.warning(f"Inventory not loaded, keeping the last good one: {e}")
            return False
        _state["error"] = None
        _state["inv"] = inv
        _write_generated(text)
        return True


def current() -> Optional[Inventory]:
    """The last good inventory (None if there never was one)."""
    refresh()
    return _state["inv"]


def ssh_config_path() -> Path:
    """The generated ssh config ssh runs with (`-F`), up to date with the JSON."""
    refresh()
    return _state["ssh"] or default_ssh_config_path()


def host_lists() -> Dict[str, List[str]]:
    inv = current()
    return inv.host_lists() if inv else {env: [] for env in ENVS}


def endpoint(name: str) -> Optional[Tuple[str, int]]:
    inv = current()
    return inv.endpoint(name) if inv else None


def jump_of(name: str) -> Optional[str]:
    inv = current()
    return inv.jump_of(name) if inv else None


def env_of(name: str) -> Optional[str]:
    inv = current()
    return inv.env_of(name) if inv else None


def forwards_of(name: str) -> List[PortForward]:
    inv = current()
    return inv.forwards_of(name) if inv else []


_MIGRATION_NAMES = ("MigrationResult", "from_ssh_config", "migrate", "probe_hosts",
                    "verify_equivalence")


def __getattr__(name: str):
    """Migration lives in config.inventory_migrate; `inventory.migrate` & co.
    resolve there (lazily: that module imports this one)."""
    if name in _MIGRATION_NAMES:
        from . import inventory_migrate
        return getattr(inventory_migrate, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
