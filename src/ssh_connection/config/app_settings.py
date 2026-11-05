"""
User preferences of the application (not the SSH config, not the credentials).

Stored as JSON in ~/.ssh_connection_prefs.json — the same file the search
popup already used for its environment filter, so existing installs keep
their saved `search_env`. Every write is a read-modify-write of the whole
document under a lock, so a component saving its own key can never clobber
the keys of another one.

Keys (all optional in the file; defaults below):
  search_env          'Tutti' | 'TEST' | 'PROD' — popup environment filter
  hotkey              e.g. 'Ctrl+Shift+Space' — global search shortcut
  keepalive_interval  seconds between `date` runs of the keepalive `watch`
  tunnel_timeout      seconds to wait for a jump host's tunnel port
  notifications       {kind: bool} — see NOTIFICATION_KINDS
  favorites           [host, ...] — pinned at the top of menu and popup
  recents             [host, ...] — most recent first, at most MAX_RECENTS
  prod_console_theme  colour scheme of PROD consoles ('Nessuno' = none),
                      see ssh.console_themes
  file_search_paths   {host: [path, ...]} — remote folders used in the file
                      search window, most recent first (MAX_FILE_PATHS)
  dark_theme          bool — One Half Dark theme for the app windows
  text_editor         path of the .exe opening the text files (config, log,
                      files of Cerca file); '' = ask every time (gui.text_editor)
  host_groups         {group: [host, ...]} — free-form groups, independent of the
                      TEST/PROD sections of the ssh config (a host may be in
                      several groups, or none); dict order = display order
  search_group        last group chosen in the search popup / Cerca file ('' = all)
  group_styles        {group: {"color": "#rrggbb" | "", "scheme": name | ""}} — look of a
                      group: tab colour (Windows Terminal tabs) and console colour
                      scheme. On PROD hosts too: the group's look wins, PROD keeps title
                      and banner, and falls back to `prod_console_theme` and the red
                      tab where the group sets none. A host in several
                      groups takes, for each field, the first group (in `host_groups`
                      order) that sets it. An unknown scheme name just means no scheme.
  color_schemes       {name: scheme} — colour schemes imported by the user, in Windows
                      Terminal's JSON format (see ssh.console_themes)
  terminal_mode       'separate' (one console window per host, default) |
                      'tabs_env' (Windows Terminal: one window for TEST, one for
                      PROD, a tab per host) | 'tabs_all' (a single window)
  auto_reconnect      {env: bool} — reopen a dropped session by itself (see
                      ssh.session_monitor); PROD is off by default, since its
                      login needs a 2FA token and a deliberate action

Where they live. By default everything is in the local file above. When the
JSON inventory is active (`config.inventory`), the SHARED keys — all of the
above except LOCAL_KEYS — are read from and written to its `preferences`
section (`host_groups` is its `groups` section), so the people sharing that
file share favorites, groups, theme, hotkey... The LOCAL_KEYS (history and
per-machine choices: recents, file_search_paths, search_env, search_group,
text_editor) and the pointer `inventory_path` stay in the local file, so they
are never rewritten into a file other people edit. A shared write re-reads the
JSON, changes only the keys it touches and saves (retrying if somebody else
saved in between); reads come from a cache re-checked at most every
SHARED_CACHE_SECONDS (the file may be on a network share).
"""

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

PREFS_FILE = Path.home() / ".ssh_connection_prefs.json"

MAX_RECENTS = 5
MAX_FILE_PATHS = 10

TERMINAL_MODES = {
    "separate": "Una finestra per host",
    "tabs_env": "Una finestra per ambiente (TEST / PROD), una scheda per host",
    "tabs_all": "Una sola finestra, una scheda per host",
}
AUTO_RECONNECT_ENVS = ("TEST", "PROD")

# kind -> label shown in the settings dialog
NOTIFICATION_KINDS = {
    "init": "Esito di Init TEST / PROD",
    "connection_lost": "Connessione chiusa inaspettatamente",
    "tunnel_lost": "Tunnel perso (porta LocalForward non in ascolto)",
    "keepalive_failed": "Keepalive non avviato",
}

DEFAULTS: Dict[str, Any] = {
    "search_env": "Tutti",
    "hotkey": "Ctrl+Shift+Space",
    "keepalive_interval": 240,
    "tunnel_timeout": 120,
    "notifications": {k: True for k in NOTIFICATION_KINDS},
    "favorites": [],
    "recents": [],
    "prod_console_theme": "Ubuntu-ColorScheme",
    "file_search_paths": {},
    "dark_theme": False,
    "text_editor": "",
    "host_groups": {},
    "search_group": "",
    "group_styles": {},
    "color_schemes": {},
    "terminal_mode": "separate",
    "auto_reconnect": {"TEST": True, "PROD": False},
}

# Preferences that belong to the person / the machine, not to the shared JSON
# inventory: they stay in the local file even when the inventory is active.
LOCAL_KEYS = frozenset({"recents", "file_search_paths", "search_env", "search_group",
                        "text_editor"})

# (min, max) accepted for the numeric settings
LIMITS = {
    "keepalive_interval": (30, 3600),
    "tunnel_timeout": (10, 600),
}


class AppSettings:
    """Thread-safe access to the preferences file (all classmethods)."""

    _lock = threading.RLock()
    path: Path = PREFS_FILE          # the LOCAL file

    # JSON inventory side (see the module docstring)
    SHARED_CACHE_SECONDS = 0.5
    SHARED_WRITE_TRIES = 3
    _now = staticmethod(time.monotonic)
    _shared_cache: Dict[str, Any] = {"at": None, "inv": None}
    last_error = ""                  # why the last shared write failed ("" = fine)

    # ------------------------------------------------------------------
    # Raw document

    @classmethod
    def _read_local(cls) -> Dict[str, Any]:
        try:
            data = json.loads(cls.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except Exception as e:
            logging.warning(f"Unreadable preferences file {cls.path}: {e}")
            return {}

    @classmethod
    def _read(cls) -> Dict[str, Any]:
        """The whole document as the rest of the app sees it: the local file
        and, when the inventory is active, the shared keys from the JSON."""
        local = cls._read_local()
        if not cls.shared_active():
            return local
        merged = {k: v for k, v in local.items() if k in LOCAL_KEYS or k not in DEFAULTS}
        for key in DEFAULTS:
            if key not in LOCAL_KEYS:
                found, value = cls._shared_get(key)
                if found:
                    merged[key] = value
        return merged

    @classmethod
    def _write(cls, data: Dict[str, Any]) -> None:
        # Write-then-rename: a crash mid-write never leaves a truncated file.
        tmp = cls.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cls.path)

    # ------------------------------------------------------------------
    # The shared side: preferences kept in the JSON inventory

    @staticmethod
    def _inventory():
        from . import inventory          # lazy: inventory pulls in the ssh package
        return inventory

    @classmethod
    def shared_active(cls) -> bool:
        """True when the shared keys live in the JSON inventory."""
        return cls._inventory().is_active()

    @classmethod
    def _shared_inventory(cls):
        """The active inventory document, re-checked on disk at most every
        SHARED_CACHE_SECONDS (the stat of a file on a network share is not free
        and `get()` is called all the time)."""
        cache = cls._shared_cache
        now = cls._now()
        if cache["at"] is None or now - cache["at"] >= cls.SHARED_CACHE_SECONDS:
            cache["inv"] = cls._inventory().current()
            cache["at"] = now
        return cache["inv"]

    @classmethod
    def _shared_get(cls, key: str):
        """(found, raw value) of a shared key in the JSON."""
        inv = cls._shared_inventory()
        if inv is None:
            return False, None
        data = inv.data
        if key == "host_groups":
            return ("groups" in data), data.get("groups")
        prefs = data.get("preferences")
        if isinstance(prefs, dict) and key in prefs:
            return True, prefs[key]
        return False, None

    @classmethod
    def _fail(cls, message: str) -> None:
        cls.last_error = message
        logging.error(message)
        try:                              # said once per distinct message
            from .. import notifications
            notifications.notify("init", "Preferenze non salvate", message)
        except Exception:
            pass

    @classmethod
    def _update_shared(cls, mutate) -> bool:
        """Read-modify-write of the JSON: load it fresh, let `mutate(data)`
        change only what it touches, save. A save refused because somebody else
        saved in between is retried on the new content. True when saved."""
        inv_mod = cls._inventory()
        path = inv_mod.inventory_path()
        if path is None:
            return False
        last = ""
        for attempt in range(cls.SHARED_WRITE_TRIES):
            try:
                doc = inv_mod.InventoryDocument.load(path)
            except Exception as e:
                cls._fail(f"Preferenze non salvate: {e}")
                return False
            mutate(doc.data)
            try:
                doc.save()
            except inv_mod.InventoryError as e:          # our change does not validate
                cls._fail(f"Preferenze non salvate: {e}")
                return False
            except Exception as e:                       # changed on disk meanwhile: retry
                last = str(e)
                time.sleep(0.05 * (attempt + 1))
                continue
            cls._shared_cache["at"] = None
            try:
                inv_mod.refresh()                         # pick up our own write
            except Exception as e:
                logging.debug(f"Inventory refresh after a save failed: {e}")
            cls.last_error = ""
            return True
        cls._fail(f"Preferenze non salvate in {path.name}: {last}")
        return False

    @classmethod
    def _apply_shared(cls, data: Dict[str, Any], values: Dict[str, Any]) -> None:
        """Put sanitized `values` (shared keys) into the JSON `data`."""
        prefs = data.setdefault("preferences", {})
        if not isinstance(prefs, dict):
            prefs = data["preferences"] = {}
        for key, value in values.items():
            clean = cls._sanitize(key, value)
            if key == "host_groups":
                data["groups"] = clean
            else:
                prefs[key] = clean

    @classmethod
    def _shared_in(cls, data: Dict[str, Any], key: str, default=None):
        """Current sanitized value of a shared key inside the JSON `data`."""
        if key == "host_groups":
            raw = data.get("groups", default)
        else:
            raw = (data.get("preferences") or {}).get(key, default)
        return cls._sanitize(key, raw)

    # ------------------------------------------------------------------
    # Local pointer to the inventory file

    @classmethod
    def inventory_path(cls) -> str:
        """Where the JSON inventory is, as chosen in the settings ('' = not
        chosen: the default location). Always local: it says where the shared
        file is, so it cannot live in it."""
        value = cls._read_local().get("inventory_path")
        return value.strip() if isinstance(value, str) else ""

    @classmethod
    def set_inventory_path(cls, path) -> None:
        with cls._lock:
            data = cls._read_local()
            text = str(path).strip() if path else ""
            if text:
                data["inventory_path"] = text
            else:
                data.pop("inventory_path", None)
            try:
                cls._write(data)
            except Exception as e:
                logging.error(f"Could not save preferences: {e}")

    # ------------------------------------------------------------------
    # Generic get / update

    @classmethod
    def get(cls, key: str) -> Any:
        with cls._lock:
            if key in DEFAULTS and key not in LOCAL_KEYS and cls.shared_active():
                found, value = cls._shared_get(key)     # no local file read at all
                if not found:
                    value = DEFAULTS.get(key)
            else:
                value = cls._read().get(key, DEFAULTS.get(key))
        return cls._sanitize(key, value)

    @classmethod
    def all(cls) -> Dict[str, Any]:
        with cls._lock:
            data = cls._read()
        return {k: cls._sanitize(k, data.get(k, DEFAULTS[k])) for k in DEFAULTS}

    @classmethod
    def update(cls, **values: Any) -> None:
        """Merge `values` into the file (other keys are preserved). With the
        inventory active the shared keys go to its JSON (only those keys are
        changed, on a fresh read) and the local ones to the local file."""
        with cls._lock:
            local = values
            if cls.shared_active():
                shared = {k: v for k, v in values.items()
                          if k in DEFAULTS and k not in LOCAL_KEYS}
                local = {k: v for k, v in values.items() if k not in shared}
                if shared:
                    cls._update_shared(lambda data: cls._apply_shared(data, shared))
            if not local:
                return
            data = cls._read_local()
            for key, value in local.items():
                data[key] = cls._sanitize(key, value)
            try:
                cls._write(data)
            except Exception as e:
                logging.error(f"Could not save preferences: {e}")

    @staticmethod
    def _sanitize(key: str, value: Any) -> Any:
        default = DEFAULTS.get(key)
        if key in LIMITS:
            lo, hi = LIMITS[key]
            try:
                return max(lo, min(hi, int(value)))
            except (TypeError, ValueError):
                return default
        if key == "notifications":
            merged = dict(default)
            if isinstance(value, dict):
                merged.update({k: bool(v) for k, v in value.items() if k in merged})
            return merged
        if key in ("favorites", "recents"):
            if not isinstance(value, list):
                return []
            seen, out = set(), []
            for h in value:
                if isinstance(h, str) and h and h not in seen:
                    seen.add(h)
                    out.append(h)
            return out[:MAX_RECENTS] if key == "recents" else out
        if key == "search_env":
            return value if value in ("Tutti", "TEST", "PROD") else default
        if key in ("hotkey", "prod_console_theme"):
            return value if isinstance(value, str) and value else default
        if key == "text_editor":
            return value.strip() if isinstance(value, str) else default
        if key == "dark_theme":
            return value if isinstance(value, bool) else default
        if key == "group_styles":
            return AppSettings._clean_group_styles(value)
        if key == "color_schemes":
            return AppSettings._clean_color_schemes(value)
        if key == "search_group":
            return value.strip() if isinstance(value, str) else default
        if key == "terminal_mode":
            return value if value in TERMINAL_MODES else default
        if key == "auto_reconnect":
            merged = dict(default)
            if isinstance(value, dict):
                merged.update({k: bool(v) for k, v in value.items() if k in merged})
            return merged
        if key == "host_groups":
            if not isinstance(value, dict):
                return {}
            out = {}
            for group, hosts in value.items():
                name = group.strip() if isinstance(group, str) else ""
                if not name or not isinstance(hosts, list):
                    continue
                clean = out.setdefault(name, [])
                for h in hosts:
                    if isinstance(h, str) and h and h not in clean:
                        clean.append(h)
            return out
        if key == "file_search_paths":
            if not isinstance(value, dict):
                return {}
            out = {}
            for host, paths in value.items():
                if isinstance(host, str) and isinstance(paths, list):
                    clean = []
                    for p in paths:
                        if isinstance(p, str) and p.strip() and p.strip() not in clean:
                            clean.append(p.strip())
                    if clean:
                        out[host] = clean[:MAX_FILE_PATHS]
            return out
        return value

    # ------------------------------------------------------------------
    # Typed helpers

    @classmethod
    def notification_enabled(cls, kind: str) -> bool:
        return cls.get("notifications").get(kind, True)

    @classmethod
    def favorites(cls) -> List[str]:
        return cls.get("favorites")

    @classmethod
    def is_favorite(cls, host: str) -> bool:
        return host in cls.favorites()

    @classmethod
    def toggle_favorite(cls, host: str) -> bool:
        """Add/remove `host` from the favorites. Returns the new state."""
        with cls._lock:
            if cls.shared_active():
                result = {}

                def mutate(data):
                    favs = cls._shared_in(data, "favorites", [])
                    result["now"] = host not in favs
                    if host in favs:
                        favs.remove(host)
                    else:
                        favs.append(host)
                    cls._apply_shared(data, {"favorites": favs})
                if cls._update_shared(mutate):
                    return result["now"]
                return host in cls.favorites()          # could not save: unchanged
            favs = cls.favorites()
            if host in favs:
                favs.remove(host)
                now = False
            else:
                favs.append(host)
                now = True
            cls.update(favorites=favs)
        return now

    @classmethod
    def recents(cls) -> List[str]:
        return cls.get("recents")

    @classmethod
    def add_recent(cls, host: str) -> None:
        """Move `host` to the front of the recents list."""
        with cls._lock:
            rec = [h for h in cls.recents() if h != host]
            cls.update(recents=[host] + rec)

    @classmethod
    def file_search_paths(cls, host: str) -> List[str]:
        """Remote folders searched on `host`, most recent first."""
        return list(cls.get("file_search_paths").get(host, []))

    @classmethod
    def add_file_search_path(cls, host: str, path: str) -> None:
        """Move `path` to the front of `host`'s folder history."""
        path = path.strip()
        if not path:
            return
        with cls._lock:
            all_paths = cls.get("file_search_paths")
            all_paths[host] = [path] + [p for p in all_paths.get(host, []) if p != path]
            cls.update(file_search_paths=all_paths)

    @staticmethod
    def _clean_group_styles(value: Any) -> Dict[str, Dict[str, str]]:
        from ..ssh import console_themes
        if not isinstance(value, dict):
            return {}
        out: Dict[str, Dict[str, str]] = {}
        for group, style in value.items():
            name = group.strip() if isinstance(group, str) else ""
            if not name or not isinstance(style, dict):
                continue
            color = console_themes.normalize_color(style.get("color"), upper=False) or ""
            scheme = style.get("scheme")
            scheme = scheme.strip() if isinstance(scheme, str) else ""
            if scheme == console_themes.NO_THEME:
                scheme = ""
            if color or scheme:
                out[name] = {"color": color, "scheme": scheme}
        return out

    @staticmethod
    def _clean_color_schemes(value: Any) -> Dict[str, Dict[str, str]]:
        from ..ssh import console_themes
        if not isinstance(value, dict):
            return {}
        out: Dict[str, Dict[str, str]] = {}
        for name, scheme in value.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(scheme, dict):
                continue
            cleaned = console_themes.clean_scheme(dict(scheme, name=name.strip()))
            if cleaned:
                out[name.strip()] = cleaned
        return out

    # ------------------------------------------------------------------
    # Host groups (a free-form axis, independent of the TEST/PROD sections)

    @classmethod
    def groups(cls) -> Dict[str, List[str]]:
        """{group: [host, ...]} in display order."""
        return cls.get("host_groups")

    @classmethod
    def groups_of(cls, host: str) -> List[str]:
        return [g for g, hosts in cls.groups().items() if host in hosts]

    @classmethod
    def set_groups(cls, groups: Dict[str, List[str]]) -> None:
        cls.update(host_groups=groups)

    @classmethod
    def rename_host(cls, old: str, new: str) -> None:
        """Follow a host rename in favorites, recents and groups."""
        if old == new:
            return
        with cls._lock:
            swap = lambda hosts: [new if h == old else h for h in hosts]
            if cls.shared_active():
                cls._update_shared(lambda data: cls._apply_shared(data, {
                    "favorites": swap(cls._shared_in(data, "favorites", [])),
                    "host_groups": {g: swap(h) for g, h in
                                    cls._shared_in(data, "host_groups", {}).items()}}))
                cls.update(recents=swap(cls.recents()))
                return
            cls.update(favorites=swap(cls.favorites()), recents=swap(cls.recents()),
                       host_groups={g: swap(h) for g, h in cls.groups().items()})

    @classmethod
    def forget_host(cls, host: str) -> None:
        """Drop a deleted host from favorites, recents and groups."""
        with cls._lock:
            drop = lambda hosts: [h for h in hosts if h != host]
            if cls.shared_active():
                cls._update_shared(lambda data: cls._apply_shared(data, {
                    "favorites": drop(cls._shared_in(data, "favorites", [])),
                    "host_groups": {g: drop(h) for g, h in
                                    cls._shared_in(data, "host_groups", {}).items()}}))
                cls.update(recents=drop(cls.recents()))
                return
            cls.update(favorites=drop(cls.favorites()), recents=drop(cls.recents()),
                       host_groups={g: drop(h) for g, h in cls.groups().items()})

    @classmethod
    def auto_reconnect_enabled(cls, env: str) -> bool:
        return bool(cls.get("auto_reconnect").get(env, False))

    @classmethod
    def group_style(cls, group: str) -> Dict[str, str]:
        """{"color", "scheme"} of `group` ("" where not set)."""
        style = cls.get("group_styles").get(group) or {}
        return {"color": style.get("color", ""), "scheme": style.get("scheme", "")}

    @classmethod
    def resolved_style(cls, host: str, prefer: str = "") -> Dict[str, str]:
        """Look of `host` from its groups: for colour and for scheme, the first
        group (in display order) that sets it. A host opened from a group
        (`prefer`) takes that group's look first. Whether it applies is up to
        the caller: PROD hosts fall back to their own red tab / scheme where the
        group sets none (see SshLauncher._console_preamble)."""
        styles = cls.get("group_styles")
        color = scheme = ""
        groups = cls.groups()
        order = ([prefer] if prefer in groups else []) + [g for g in groups if g != prefer]
        for group in order:
            hosts = groups[group]
            if host not in hosts:
                continue
            style = styles.get(group) or {}
            color = color or style.get("color", "")
            scheme = scheme or style.get("scheme", "")
        return {"color": color, "scheme": scheme}
