#!/usr/bin/env python3
"""
Tests for the wiring of the JSON inventory into the application: start-up
(activate / migrate / refuse), `-F` on every ssh the app runs, the preferences
that live in the JSON (and the ones that never do), hot reload state of the
tray and the balloons about an invalid file.

The real ssh.exe is run (`ssh -G`, which never connects) to prove that the
config generated from the JSON is the one ssh and the app's helpers use.
Everything lives in a temporary folder: neither the real home, nor the real
~/.ssh/config, nor the real preferences file is touched. No windows.

Run:  py tests/test_inventory_wiring.py
"""

import contextlib
import io
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection import notifications
from ssh_connection.config import inventory, inventory_setup
from ssh_connection.config.app_settings import DEFAULTS, LOCAL_KEYS, AppSettings
from ssh_connection.ssh.connection_tracker import tracker
from ssh_connection.ssh.session_monitor import SessionMonitor
from ssh_connection.ssh.ssh_config_editor import ConfigError
from ssh_connection.ssh.ssh_config_parser import SshConfigParser
from ssh_connection.ssh.ssh_launcher import SshLauncher

EXAMPLE = project_root / "example_config" / "config"
TMP = Path(tempfile.mkdtemp(prefix="sshcm-wiring-"))
os.environ.pop(inventory.ENV_VAR, None)

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


def reset(local_name="local.json"):
    """Clean slate: inventory off, a fresh local preferences file, empty caches."""
    inventory.deactivate()
    inventory.set_configured_path(None)
    AppSettings.path = TMP / local_name
    AppSettings.path.unlink(missing_ok=True)
    AppSettings._shared_cache.update(at=None, inv=None)
    AppSettings._now = staticmethod(time.monotonic)
    AppSettings.last_error = ""
    inventory_setup._last = None
    inventory_setup._announced = False
    inventory_setup._last_error_msg = ""
    notifications.set_sink(None)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ssh_g(host, config):
    """`ssh -G -F config host` with the real ssh.exe -> {key: [values]} (no network)."""
    out = subprocess.run([SshLauncher._ssh_executable(), "-F", str(config), "-G", host],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    values = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        values.setdefault(key.lower(), []).append(value.strip())
    return values


# One verified migration of the example config, copied for each case.
BASE = TMP / "base.json"


def make_base():
    res = inventory.migrate(source=EXAMPLE, target=BASE, preferences={}, groups={})
    assert res.ok, res.message


def fresh_json(name):
    path = TMP / name
    shutil.copy(BASE, path)
    return path


# ----------------------------------------------------------------------

def test_startup():
    print("\n[1] Start-up: activate, migrate, refuse")
    reset()
    a = fresh_json("a.json")
    res = inventory_setup.startup(path=a, source=EXAMPLE, log=False)
    check("an existing valid JSON is activated, nothing to say",
          res.active and not res.migrated and res.message == "" and res.path == a
          and inventory.is_active() and inventory.inventory_path() == a, str(res))
    check("the generated ssh config exists next to the app data and is the one in use",
          inventory.ssh_config_path().exists())

    # first run: no JSON -> migrate, carrying the current shared preferences and groups
    reset()
    AppSettings.update(favorites=["app-server-tf01"], dark_theme=True, recents=["web-server-te01"],
                       host_groups={"Settle": ["app-server-tf01"]}, search_env="TEST")
    b = TMP / "b.json"
    res = inventory_setup.startup(path=b, source=EXAMPLE, log=False)
    check("no JSON: the config is migrated, verified, and the inventory is active",
          res.active and res.migrated and b.exists() and inventory.is_active(), res.message)
    check("the message names the file and says ~/.ssh/config was not touched",
          str(b) in res.message and "non è stato toccato" in res.message, res.message)
    data = read_json(b)
    check("the current shared preferences and the groups went into the JSON",
          data["preferences"].get("favorites") == ["app-server-tf01"]
          and data["preferences"].get("dark_theme") is True
          and data["groups"] == {"Settle": ["app-server-tf01"]}, str(data["preferences"]))
    check("local-only keys did NOT go into the JSON",
          not (set(data["preferences"]) & LOCAL_KEYS), str(sorted(data["preferences"])))
    check("after the migration the app reads the shared values from the JSON",
          AppSettings.get("favorites") == ["app-server-tf01"] and AppSettings.groups()
          == {"Settle": ["app-server-tf01"]})
    check("the local file keeps its own keys", AppSettings.get("recents") == ["web-server-te01"]
          and AppSettings.get("search_env") == "TEST")

    # refused migrations never write and never activate
    reset()
    nope = TMP / "no-source.json"
    res = inventory_setup.startup(path=nope, source=TMP / "does-not-exist", log=False)
    check("no ~/.ssh/config to migrate: not active, a clear message, no file",
          not res.active and not nope.exists() and "non esiste" in res.message
          and "come prima" in res.message, res.message)
    check("...and the app stays in the old mode", not inventory.is_active())

    reset()
    from ssh_connection.config import inventory_migrate
    real_verify = inventory_migrate.verify_equivalence
    inventory_migrate.verify_equivalence = lambda *a, **k: ["host-x: hostname: 'a' != 'b'"]
    try:
        diff = TMP / "diff.json"
        res = inventory_setup.startup(path=diff, source=EXAMPLE, log=False)
    finally:
        inventory_migrate.verify_equivalence = real_verify
    check("ssh -G finds a difference: nothing is written, not active, the difference is told",
          not res.active and not diff.exists() and "host-x" in res.message
          and "Migrazione non riuscita" == res.title and not inventory.is_active(), res.message)

    # an invalid file is never activated and never touched
    reset()
    bad = TMP / "bad.json"
    bad.write_text('{\n  "format": "ssh-connection-manager",\n  "environments": {\n', encoding="utf-8")
    before = bad.read_bytes()
    res = inventory_setup.startup(path=bad, source=EXAMPLE, log=False)
    check("an invalid JSON: not active, the message says where (riga/colonna)",
          not res.active and "riga" in res.message and "colonna" in res.message
          and res.title == "Configurazione non valida" and not inventory.is_active(), res.message)
    check("...and the file is untouched", bad.read_bytes() == before)

    # never raises
    reset()
    real = inventory_setup._startup
    inventory_setup._startup = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    logging.disable(logging.CRITICAL)            # the traceback it logs is the point of the test
    try:
        res = inventory_setup.startup(path=a, log=False)
    finally:
        logging.disable(logging.NOTSET)
        inventory_setup._startup = real
    check("an unexpected error never stops the start-up",
          not res.active and "boom" in res.message and not inventory.is_active(), res.message)

    # which file
    reset()
    ptr = TMP / "from-pointer.json"
    AppSettings.set_inventory_path(ptr)
    check("the pointer is saved in the LOCAL file", AppSettings.inventory_path() == str(ptr)
          and read_json(AppSettings.path)["inventory_path"] == str(ptr))
    check("resolve: explicit path wins", inventory_setup.resolve_path(TMP / "x.json") == TMP / "x.json")
    check("resolve: then the saved pointer", inventory_setup.resolve_path() == ptr)
    AppSettings.set_inventory_path("")
    os.environ[inventory.ENV_VAR] = str(TMP / "from-env.json")
    try:
        check("resolve: then $SSHCM_INVENTORY", inventory_setup.resolve_path() == TMP / "from-env.json")
    finally:
        os.environ.pop(inventory.ENV_VAR, None)
    check("resolve: else the default location",
          inventory_setup.resolve_path() == inventory.default_inventory_path())
    check("the pointer is not a preference (not in all(), not exported)",
          "inventory_path" not in AppSettings.all())


def test_ssh_f():
    print("\n[2] -F on every ssh the app runs (real ssh.exe -G)")
    reset()
    exe = SshLauncher._ssh_executable()
    check("inactive: just the executable, exactly as before",
          SshLauncher.ssh_base_args() == [exe] and SshLauncher.ps_ssh() == f"& '{exe}'")

    j = fresh_json("f.json")
    inventory_setup.startup(path=j, log=False)
    args = SshLauncher.ssh_base_args()
    cfg = inventory.ssh_config_path()
    check("active: the executable, -F and the generated config",
          args == [exe, "-F", str(cfg)] and cfg.exists(), str(args))
    check("active: the PowerShell command line carries -F, quoted",
          SshLauncher.ps_ssh() == f"& '{exe}' -F '{cfg}'", SshLauncher.ps_ssh())

    # a path with an apostrophe must survive PowerShell quoting
    odd = TMP / "o'brien"
    odd.mkdir()
    shutil.copy(BASE, odd / "inv.json")
    inventory.deactivate()
    inventory.activate(odd / "inv.json", odd / "ssh_config")
    ps = SshLauncher.ps_ssh()
    check("an apostrophe in the path is doubled for PowerShell",
          "o''brien" in ps and ps.count("'") % 2 == 0, ps)

    # the generated config really drives ssh and the helpers
    inventory.deactivate()
    inventory.activate(j, TMP / "gen" / "ssh_config")
    want = ssh_g("app-server-tf01", EXAMPLE)
    got = ssh_g("app-server-tf01", inventory.ssh_config_path())
    check("real ssh -G -F on the generated config = on the original (host, port, forwards)",
          got["hostname"] == want["hostname"] and got["port"] == want["port"]
          and sorted(got.get("localforward", [])) == sorted(want.get("localforward", []))
          and want.get("localforward"), f"{got.get('hostname')} {got.get('port')} / {want.get('hostname')}")
    from ssh_connection.ssh import remote_files
    host, port, user, jump = remote_files.ssh_endpoint("app-server-tf01")
    check("remote_files.ssh_endpoint goes through the generated config",
          (host, str(port)) == (want["hostname"][0], want["port"][0]) and jump is None,
          f"{host}:{port} vs {want['hostname']}:{want['port']}")
    expected_ports = sorted({int(l.split()[0].rsplit(":", 1)[-1].strip("[]"))
                             for l in want.get("localforward", [])})
    check("SessionMonitor.resolve_forward_ports (ssh -G) uses it too",
          SessionMonitor.resolve_forward_ports("app-server-tf01") == expected_ports,
          f"{SessionMonitor.resolve_forward_ports('app-server-tf01')} vs {expected_ports}")
    specs = SessionMonitor.resolve_forward_specs("app-server-tf01")
    check("SessionMonitor.resolve_forward_specs (ssh -G) uses it too",
          sorted(specs) == expected_ports and all(v.startswith(f"{k}:") for k, v in specs.items()),
          str(specs))
    inventory.deactivate()


def test_equivalence_of_lookups():
    print("\n[3] The launcher's lookups give the same answers with the inventory as with the text")
    reset()
    real_path = SshConfigParser.get_config_path
    SshConfigParser.get_config_path = staticmethod(lambda: EXAMPLE)
    try:
        legacy_sections = SshConfigParser.parse_ssh_config()
        hosts = [h for hs in legacy_sections.values() for h in hs]
        legacy = {h: (SshLauncher._host_endpoint(h), SshLauncher._required_jump_host(h),
                      SshLauncher.environment_of(h)) for h in hosts}
    finally:
        SshConfigParser.get_config_path = real_path
    inventory_setup.startup(path=fresh_json("eq.json"), log=False)
    sections = SshConfigParser.parse_ssh_config()
    check("parse_ssh_config: the same sections and order", sections == legacy_sections,
          f"{sections} vs {legacy_sections}")
    wrong = [h for h in hosts if (SshLauncher._host_endpoint(h), SshLauncher._required_jump_host(h),
                                  SshLauncher.environment_of(h)) != legacy[h]]
    check(f"_host_endpoint / _required_jump_host / environment_of agree on all {len(hosts)} hosts",
          not wrong, str(wrong[:3]))
    check("an unknown host has no endpoint, jump host or environment",
          SshLauncher._host_endpoint("nope") is None and SshLauncher._required_jump_host("nope") is None
          and SshLauncher.environment_of("nope") is None)
    inventory.deactivate()


def test_settings_shared():
    print("\n[4] AppSettings: shared keys in the JSON, local keys in the local file")
    reset()
    j = fresh_json("s.json")
    inventory_setup.startup(path=j, log=False)
    AppSettings.update(hotkey="Ctrl+Alt+K", favorites=["app-server-tf01", "x", "x"],
                       dark_theme=True, recents=["r1"], search_env="PROD",
                       search_group="G", text_editor="C:/ed.exe")
    AppSettings.add_recent("r2")
    AppSettings.add_file_search_path("app-server-tf01", "/var/log")
    data, local = read_json(j), read_json(AppSettings.path)
    prefs = data["preferences"]
    check("shared keys are in the JSON (sanitized)",
          prefs.get("hotkey") == "Ctrl+Alt+K" and prefs.get("favorites") == ["app-server-tf01", "x"]
          and prefs.get("dark_theme") is True, str(prefs))
    check("local keys are in the local file",
          local.get("recents") == ["r2", "r1"] and local.get("search_env") == "PROD"
          and local.get("search_group") == "G" and local.get("text_editor") == "C:/ed.exe"
          and local.get("file_search_paths") == {"app-server-tf01": ["/var/log"]}, str(local))
    check("volatile / per-machine keys are never in the shared JSON",
          not (set(prefs) & LOCAL_KEYS) and "file_search_paths" not in json.dumps(data)
          and "C:/ed.exe" not in json.dumps(data))
    check("shared keys are not duplicated into the local file",
          not (set(local) & (set(DEFAULTS) - LOCAL_KEYS)), str(sorted(local)))
    check("get() merges both sides", AppSettings.get("hotkey") == "Ctrl+Alt+K"
          and AppSettings.get("recents") == ["r2", "r1"] and AppSettings.get("search_env") == "PROD")
    allv = AppSettings.all()
    check("all() has every key, from both places",
          set(allv) == set(DEFAULTS) and allv["dark_theme"] is True and allv["recents"] == ["r2", "r1"])

    AppSettings.update(terminal_mode="bogus", keepalive_interval=99999, notifications={"init": False, "zz": 1})
    prefs = read_json(j)["preferences"]
    check("the JSON never holds unsanitized values",
          prefs["terminal_mode"] == "separate" and prefs["keepalive_interval"] == 3600
          and prefs["notifications"]["init"] is False and "zz" not in prefs["notifications"], str(prefs))

    AppSettings.set_groups({"G1": ["app-server-tf01", "web-server-te01"], "G2": []})
    check("groups live in the JSON's `groups` section",
          read_json(j)["groups"] == {"G1": ["app-server-tf01", "web-server-te01"], "G2": []}
          and AppSettings.groups_of("app-server-tf01") == ["G1"])
    check("toggle_favorite adds, then removes, in the JSON",
          AppSettings.toggle_favorite("web-server-te01") is True
          and "web-server-te01" in read_json(j)["preferences"]["favorites"]
          and AppSettings.toggle_favorite("web-server-te01") is False
          and "web-server-te01" not in read_json(j)["preferences"]["favorites"])
    AppSettings.rename_host("app-server-tf01", "renamed")
    data = read_json(j)
    check("rename_host follows in the JSON's favorites and groups, and in the local recents",
          "renamed" in data["preferences"]["favorites"] and "app-server-tf01" not in data["preferences"]["favorites"]
          and data["groups"]["G1"][0] == "renamed")
    AppSettings.add_recent("renamed")
    AppSettings.rename_host("renamed", "again")
    check("...and in the local recents", AppSettings.get("recents")[0] == "again")
    AppSettings.forget_host("again")
    data = read_json(j)
    check("forget_host drops it from the JSON and from the local file",
          "again" not in data["preferences"]["favorites"] and "again" not in data["groups"]["G1"]
          and "again" not in AppSettings.get("recents"))

    # the old behaviour when nothing is active
    inventory.deactivate()
    AppSettings._shared_cache.update(at=None, inv=None)
    check("inactive again: shared keys read from the local file (defaults here), as always",
          AppSettings.get("hotkey") == DEFAULTS["hotkey"] and AppSettings.favorites() == [])
    before = j.read_bytes()
    AppSettings.update(hotkey="Ctrl+Shift+F1", favorites=["q"])
    check("inactive: a write goes to the local file and the JSON is not touched",
          read_json(AppSettings.path)["hotkey"] == "Ctrl+Shift+F1" and j.read_bytes() == before)


def test_settings_cache_and_concurrency():
    print("\n[5] AppSettings on the JSON: cache, read-modify-write, failures")
    reset()
    j = fresh_json("c.json")
    inventory_setup.startup(path=j, log=False)
    AppSettings.update(favorites=["a"])

    # cache
    clock = {"t": 1000.0}
    AppSettings._now = staticmethod(lambda: clock["t"])
    AppSettings._shared_cache.update(at=None, inv=None)
    calls, loads = [], []
    real_current, real_from_bytes = inventory.current, inventory.InventoryDocument.from_bytes
    inventory.current = lambda: calls.append(1) or real_current()
    inventory.InventoryDocument.from_bytes = classmethod(
        lambda cls, raw, path=None: loads.append(1) or real_from_bytes.__func__(cls, raw, path))
    try:
        for _ in range(200):
            AppSettings.get("favorites")
            AppSettings.get("dark_theme")
            AppSettings.groups()
        check("200 x 3 get() with the clock standing still = ONE look at the file",
              len(calls) == 1 and not loads, f"{len(calls)} checks, {len(loads)} loads")
        clock["t"] += 0.2
        AppSettings.get("favorites")
        check("still cached within SHARED_CACHE_SECONDS", len(calls) == 1)
        clock["t"] += 1.0
        AppSettings.get("favorites")
        check("after the interval the file is checked again (a stat, not a parse)",
              len(calls) == 2 and not loads, f"{len(calls)} checks, {len(loads)} loads")
        # somebody else edits the JSON
        doc = real_from_bytes.__func__(inventory.InventoryDocument, j.read_bytes(), j)
        doc.data["preferences"]["favorites"] = ["external"]
        doc.save()
        clock["t"] += 1.0
        check("an external edit is seen after the interval (one parse)",
              AppSettings.get("favorites") == ["external"] and len(loads) == 1, f"{loads}")
    finally:
        inventory.current = real_current
        inventory.InventoryDocument.from_bytes = real_from_bytes
        AppSettings._now = staticmethod(time.monotonic)

    # read-modify-write: another person's change to a DIFFERENT key survives
    AppSettings._shared_cache.update(at=None, inv=None)
    doc = inventory.InventoryDocument.load(j)
    doc.data["preferences"]["favorites"] = ["theirs"]
    doc.data["groups"] = {"Theirs": ["web-server-te01"]}
    doc.save()
    AppSettings.update(dark_theme=True)           # our cache is stale on purpose
    data = read_json(j)
    check("a save changes only the keys it touches (the other person's edits stay)",
          data["preferences"]["favorites"] == ["theirs"] and data["groups"] == {"Theirs": ["web-server-te01"]}
          and data["preferences"]["dark_theme"] is True, str(data["preferences"]))
    check("the next read sees both", AppSettings.get("favorites") == ["theirs"]
          and AppSettings.get("dark_theme") is True)
    AppSettings.toggle_favorite("mine")
    check("toggle_favorite works on the fresh content, not on the cached one",
          read_json(j)["preferences"]["favorites"] == ["theirs", "mine"])

    # a save refused because the file changed meanwhile is retried
    real_save, attempts = inventory.InventoryDocument.save, []

    def flaky(self):
        attempts.append(1)
        if len(attempts) == 1:
            raise ConfigError("c.json è stato modificato da un altro programma")
        return real_save(self)
    inventory.InventoryDocument.save = flaky
    try:
        AppSettings.update(hotkey="Ctrl+Alt+R")
    finally:
        inventory.InventoryDocument.save = real_save
    check("a save that lost the race is retried and then works",
          len(attempts) == 2 and read_json(j)["preferences"]["hotkey"] == "Ctrl+Alt+R"
          and AppSettings.last_error == "", f"{attempts} {AppSettings.last_error}")

    # always failing: no exception, an error, a balloon, nothing half written
    shown = []
    notifications.set_sink(lambda title, msg: shown.append((title, msg)))
    inventory.InventoryDocument.save = lambda self: (_ for _ in ()).throw(ConfigError("sempre rifiutato"))
    before = j.read_bytes()
    try:
        AppSettings.update(hotkey="Ctrl+Alt+Z")
    finally:
        inventory.InventoryDocument.save = real_save
    check("a shared write that keeps failing never raises, and says so",
          "sempre rifiutato" in AppSettings.last_error and j.read_bytes() == before
          and [t for t, _ in shown] == ["Preferenze non salvate"], f"{AppSettings.last_error} {shown}")

    # not writable (read-only file)
    shown.clear()
    os.chmod(j, stat.S_IREAD)
    try:
        AppSettings.update(hotkey="Ctrl+Alt+W")
        failed = AppSettings.last_error
    finally:
        os.chmod(j, stat.S_IREAD | stat.S_IWRITE)
    check("a read-only JSON: the preference is not lost silently",
          "Preferenze non salvate" in failed and read_json(j)["preferences"]["hotkey"] == "Ctrl+Alt+R",
          failed)
    AppSettings.update(hotkey="Ctrl+Alt+Q")
    check("...and it works again once writable", read_json(j)["preferences"]["hotkey"] == "Ctrl+Alt+Q"
          and AppSettings.last_error == "")

    # the JSON broken on disk while the app runs
    shown.clear()
    j.write_text("{ not json", encoding="utf-8")
    AppSettings._shared_cache.update(at=None, inv=None)
    inventory.refresh()
    check("a broken JSON at runtime: reads keep the last good values",
          AppSettings.get("hotkey") == "Ctrl+Alt+Q")
    AppSettings.update(hotkey="Ctrl+Alt+B")
    check("...a write is refused with a message and leaves the broken file alone",
          "Preferenze non salvate" in AppSettings.last_error and j.read_text(encoding="utf-8") == "{ not json"
          and AppSettings.get("hotkey") == "Ctrl+Alt+Q", AppSettings.last_error)
    # local keys still work
    AppSettings.update(recents=["still-works"])
    check("...while the local keys keep working", AppSettings.get("recents") == ["still-works"])
    notifications.set_sink(None)
    inventory.deactivate()


def test_tray_state_and_poll():
    print("\n[6] Tray refresh state and the balloons about an invalid file")
    reset()
    from ssh_connection.gui import tray_icon_manager as tim
    mgr = tim.TrayIconManager()
    state = mgr._current_state()
    check("inactive: the state has a json slot, empty", len(state) == 6 and state[-1] is None, str(state))

    j = fresh_json("t.json")
    inventory_setup.startup(path=j, log=False)
    state = mgr._current_state()
    check("active: the JSON's mtime is part of the state", len(state) == 6 and state[-1] == j.stat().st_mtime_ns,
          str(state))
    import psutil
    tracker.register("app-server-tf01", psutil.Process().pid)
    try:
        s2 = mgr._current_state()
        check("the active hosts are state[2] (the icon counter reads it) and the dropped ones state[3]",
              s2[2] == frozenset({"app-server-tf01"}) and s2[3] == frozenset({"app-server-tf01"}),
              str(s2[2:4]))
    finally:
        tracker._connections.clear()
    s_before = mgr._current_state()
    time.sleep(0.02)
    AppSettings.update(favorites=["x-favorite"])
    check("a preference saved in the JSON changes the state (so the menu is redrawn)",
          mgr._current_state() != s_before)

    # balloons
    shown = []
    notifications.set_sink(lambda title, msg: shown.append((title, msg)))
    inventory_setup._last_error_msg = ""
    inventory_setup.poll()
    check("a valid file: nothing to say", shown == [])
    good = j.read_bytes()
    j.write_text('{\n  "format": "ssh-connection-manager",\n  "environments": {\n', encoding="utf-8")
    inventory_setup.poll()
    check("the file turns invalid: ONE balloon with riga/colonna and the reassurance",
          len(shown) == 1 and shown[0][0] == "Configurazione non valida" and "riga" in shown[0][1]
          and "ultima versione valida" in shown[0][1], str(shown))
    inventory_setup.poll()
    inventory_setup.poll()
    check("the same error is not repeated", len(shown) == 1, str(shown))
    check("the last good configuration stays in use meanwhile",
          SshConfigParser.parse_ssh_config()["TEST"] != [])
    j.write_text('{ "format": "ssh-connection-manager", "environments": 5 }', encoding="utf-8")
    inventory_setup.poll()
    check("a different error says so again", len(shown) == 2 and shown[1][0] == "Configurazione non valida",
          str(shown))
    j.write_bytes(good)
    inventory_setup.poll()
    check("valid again: one balloon says it was reloaded",
          len(shown) == 3 and shown[2][0] == "Configurazione ricaricata", str(shown))
    inventory_setup.poll()
    check("...and then silence", len(shown) == 3)
    inventory.deactivate()
    inventory_setup.poll()
    check("poll() does nothing when the inventory is not active", len(shown) == 3)

    # announce
    reset()
    shown = []
    notifications.set_sink(lambda title, msg: shown.append((title, msg)))
    inventory_setup.startup(path=TMP / "ann.json", source=EXAMPLE, log=False)
    inventory_setup.announce()
    inventory_setup.announce()
    check("the first migration is announced once, with the file's path",
          len(shown) == 1 and shown[0][0] == "Configurazione migrata" and "ann.json" in shown[0][1], str(shown))
    shown.clear()
    inventory_setup.startup(path=TMP / "ann.json", source=EXAMPLE, log=False)
    inventory_setup.announce()
    check("a normal start-up has nothing to announce", shown == [], str(shown))
    shown.clear()
    inventory_setup.startup(path=TMP / "ann-bad.json", source=TMP / "none", log=False)
    inventory_setup.announce()
    check("a refused migration is announced with its reason",
          len(shown) == 1 and shown[0][0] == "Migrazione non riuscita" and "come prima" in shown[0][1],
          str(shown))
    notifications.set_sink(None)
    inventory.deactivate()


def test_cli():
    print("\n[7] Command line: --migrate, --inventory, --list-hosts")
    reset()
    target = TMP / "cli.json"
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = inventory_setup.migrate_command(target, source=EXAMPLE)
    text = out.getvalue()
    check("--migrate writes the JSON, says how many hosts were verified and that ~/.ssh/config is untouched",
          code == 0 and target.exists() and "Scritto" in text and "Host controllati con ssh -G" in text
          and "non è stato modificato" in text, text)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = inventory_setup.migrate_command(target, source=EXAMPLE)
    check("--migrate again refuses to overwrite", code == 1 and "esiste già" in out.getvalue()
          and "Non scritto" in out.getvalue(), out.getvalue())
    check("--migrate does not activate anything in the process", not inventory.is_active())

    from ssh_connection import main as app_main
    argv = sys.argv
    out, err = io.StringIO(), io.StringIO()
    sys.argv = ["ssh-connection", "--list-hosts", "--inventory", str(target)]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            app_main.main()
    finally:
        sys.argv = argv
    was_active, used = inventory.is_active(), inventory.inventory_path()
    legacy = None
    real_path = SshConfigParser.get_config_path
    inventory.deactivate()
    SshConfigParser.get_config_path = staticmethod(lambda: EXAMPLE)
    try:
        legacy = SshConfigParser.parse_ssh_config()
    finally:
        SshConfigParser.get_config_path = real_path
    listed = out.getvalue()
    check("--list-hosts --inventory FILE lists the hosts of that JSON, silently",
          all(f"  - {h}" in listed for hs in legacy.values() for h in hs) and err.getvalue() == "",
          listed[:200])
    check("--list-hosts activated the inventory like the daemon does", was_active and used == target)
    inventory.deactivate()

    # a missing JSON would migrate from the REAL ~/.ssh/config: point the source at nothing
    sys.argv = ["ssh-connection", "--list-hosts", "--inventory", str(TMP / "cli-missing-dir" / "x.json")]
    err, out = io.StringIO(), io.StringIO()
    real_startup = inventory_setup.startup
    inventory_setup.startup = lambda path=None, source=None, log=True: real_startup(
        path, source=TMP / "none", log=log)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            app_main.main()
    finally:
        inventory_setup.startup = real_startup
        sys.argv = argv
    check("--list-hosts says on stderr why the inventory is not in use",
          "Migrazione non riuscita" in err.getvalue(), err.getvalue())
    reset()


def test_no_direct_reads():
    print("\n[8] Nothing reads ~/.ssh/config behind the inventory's back")
    allowed = {"ssh_config_parser.py": "the legacy default, only when the inventory is not active",
               "inventory.py": "default source/doc strings", "inventory_migrate.py": "the migration's source",
               "inventory_setup.py": "docs", "remote_files.py": "known_hosts (stays)",
               "app_settings.py": "the local prefs file name"}
    offenders = []
    for path in (project_root / "src" / "ssh_connection").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if ('".ssh"' in text or "'.ssh'" in text) and path.name not in allowed:
            offenders.append(path.name)
    check("no module outside the known ones touches ~/.ssh directly", not offenders, str(offenders))
    text = (project_root / "src" / "ssh_connection" / "ssh" / "remote_files.py").read_text(encoding="utf-8")
    check("remote_files only reads known_hosts from ~/.ssh",
          text.count('".ssh"') == 1 and "known_hosts" in text.split('".ssh"')[1][:40])


def main():
    # The generated ssh config must never be written to the real home
    real_default = inventory.default_ssh_config_path
    inventory.default_ssh_config_path = lambda: TMP / "gen" / "ssh_config"
    make_base()
    try:
        test_startup()
        test_ssh_f()
        test_equivalence_of_lookups()
        test_settings_shared()
        test_settings_cache_and_concurrency()
        test_tray_state_and_poll()
        test_cli()
        test_no_direct_reads()
    finally:
        inventory.default_ssh_config_path = real_default
        inventory.deactivate()
        inventory.set_configured_path(None)
        notifications.set_sink(None)
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
