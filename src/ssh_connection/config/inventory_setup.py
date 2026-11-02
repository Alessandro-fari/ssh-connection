"""
Start-up of the JSON inventory: which file, activate it or migrate to it.

`startup()` is called once by the application (daemon and CLI modes), after
logging is configured and before anything asks for hosts:

- the JSON exists and is valid           -> `inventory.activate()`;
- the JSON does not exist                -> `inventory.migrate()` converts the
  user's ~/.ssh/config (only ever read), after checking with the real
  `ssh -G` that the generated config behaves identically for every host; if
  that succeeds the inventory is activated, if not NOTHING is written and the
  app stays in the old mode, reading ~/.ssh/config as before;
- the JSON exists but does not parse     -> not activated (a half-written file
  must not replace a working setup); the message says where the error is.

Which file: an explicit path (command line), else the pointer saved in the
local preferences file (`inventory_path`, set by the settings), else
$SSHCM_INVENTORY, else ~/.ssh_connection/ssh-connection.json.

`startup()` never raises: the application has to start whatever happens here.
Its outcome is kept in `last_result()`; `announce()` shows it in a tray
balloon once the tray exists, and `poll()` (called by the tray refresh loop)
tells when the file turns invalid or valid again while the app runs.
"""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from .. import notifications
from . import inventory
from .app_settings import AppSettings, LOCAL_KEYS


@dataclass
class StartupResult:
    active: bool = False
    path: Optional[Path] = None
    migrated: bool = False
    message: str = ""         # for the user; "" = nothing to say
    title: str = ""


_last: Optional[StartupResult] = None
_announced = False
_last_error_msg = ""


def resolve_path(explicit=None) -> Path:
    """The inventory file to use (see the module docstring for the order)."""
    if explicit:
        return Path(str(explicit)).expanduser()
    pointer = AppSettings.inventory_path()
    if pointer:
        return Path(pointer).expanduser()
    env = os.environ.get(inventory.ENV_VAR, "").strip()
    return Path(env).expanduser() if env else inventory.default_inventory_path()


def shared_preferences() -> Tuple[dict, dict]:
    """(preferences, groups) the JSON starts with: the current shared ones, i.e.
    everything but the keys that stay local to the person and the machine."""
    values = AppSettings.all()
    prefs = {k: v for k, v in values.items() if k not in LOCAL_KEYS and k != "host_groups"}
    return prefs, values["host_groups"]


def last_result() -> Optional[StartupResult]:
    return _last


def startup(path=None, source=None, log: bool = True) -> StartupResult:
    """Choose, activate or migrate the inventory. `source` overrides the
    ssh config a migration reads (tests; default ~/.ssh/config). Never raises."""
    global _last, _announced, _last_error_msg
    _announced = False
    _last_error_msg = ""
    try:
        result = _startup(path, source)
    except Exception as e:                      # the app must start anyway
        logging.error(f"Inventory start-up failed: {e}", exc_info=True)
        try:
            inventory.deactivate()
        except Exception:
            pass
        result = StartupResult(
            message=f"Non riesco a usare l'inventario JSON ({e}): uso ~/.ssh/config come prima.",
            title="Configurazione")
    _last = result
    if log:
        if result.active:
            logging.info(f"Inventory active: {result.path}"
                         + (" (migrated from ~/.ssh/config)" if result.migrated else ""))
        else:
            logging.warning(f"Inventory NOT active, using ~/.ssh/config: {result.message}")
    return result


def _startup(path, source) -> StartupResult:
    inventory.deactivate()                      # the preferences below must be the local ones
    target = resolve_path(path)
    if target.exists():
        try:
            inventory.Inventory.load(target)
        except inventory.InventoryError as e:
            return StartupResult(
                path=target, title="Configurazione non valida",
                message=f"{e} Finché non la correggi uso ~/.ssh/config come prima.")
        inventory.activate(target)
        return StartupResult(active=True, path=target)

    prefs, groups = shared_preferences()
    res = inventory.migrate(source=source, target=target, preferences=prefs, groups=groups)
    if not res.ok:
        detail = res.message
        if res.differences:
            detail += f" Prima differenza: {res.differences[0]}"
        return StartupResult(
            path=target, title="Migrazione non riuscita",
            message=f"{detail} Non ho creato {target}: uso ~/.ssh/config come prima.")
    inventory.activate(target)
    note = f" ({len(res.warnings)} avvisi nel log)" if res.warnings else ""
    for w in res.warnings:
        logging.warning(f"Migration warning: {w}")
    return StartupResult(
        active=True, path=target, migrated=True, title="Configurazione migrata",
        message=f"Gli host sono ora in {target} ({res.hosts_checked} host verificati con ssh -G{note}). "
                f"~/.ssh/config non è stato toccato.")


def migrate_command(path=None, source=None) -> int:
    """`--migrate`: convert ~/.ssh/config into the JSON inventory and say how it
    went (command line only; the tray is not started). 0 = written, 1 = not."""
    target = resolve_path(path)
    prefs, groups = shared_preferences()
    res = inventory.migrate(source=source, target=target, preferences=prefs, groups=groups)
    print(res.message)
    print(f"Host controllati con ssh -G: {res.hosts_checked}")
    for d in res.differences:
        print(f"  differenza: {d}")
    for w in res.warnings:
        print(f"  avviso: {w}")
    if res.ok:
        print(f"Scritto: {res.json_path}")
        print("~/.ssh/config non è stato modificato.")
    else:
        print(f"Non scritto: {target}")
    return 0 if res.ok else 1


def announce() -> None:
    """Tell the start-up outcome in a tray balloon, once, if there is anything
    to say (first migration, or why the inventory is not in use). Called once
    the tray exists: before that there is no sink to show it."""
    global _announced
    r = _last
    if _announced or r is None or not r.message:
        return
    _announced = True
    notifications.notify("init", r.title or "Configurazione", r.message)


def poll() -> None:
    """Called every tick of the tray refresh loop (one `stat`): a balloon the
    first time the file turns invalid at runtime (and again if the error
    changes), another when it is valid again. The last good version stays in
    use meanwhile (`inventory.refresh` never raises)."""
    global _last_error_msg
    if not inventory.is_active():
        return
    try:
        inventory.refresh()
        error = inventory.last_error()
    except Exception as e:
        logging.debug(f"Inventory poll failed: {e}")
        return
    message = str(error) if error else ""
    if message == _last_error_msg:
        return
    previous, _last_error_msg = _last_error_msg, message
    if message:
        notifications.notify("init", "Configurazione non valida",
                             f"{message} Resta in uso l'ultima versione valida.")
    elif previous:
        notifications.notify("init", "Configurazione ricaricata",
                             "Il file di configurazione è di nuovo valido ed è stato ricaricato.")
