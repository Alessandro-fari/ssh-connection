"""
Settings dialog on the JSON inventory (phase 2b-UI).

Logic only: the dialog is built hidden (never shown, no focus change), exactly
like in test_config_editor. The real ssh.exe is used for the migration
(`ssh -G`, no network); nothing is written outside a temporary folder.

    py tests/test_inventory_settings.py
"""

import copy
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config import inventory, inventory_setup
from ssh_connection.config.app_settings import AppSettings
from ssh_connection.config.config_loader import ConfigLoader
from ssh_connection.ssh.ssh_config_editor import ConfigError, PortForward

EXAMPLE = project_root / "example_config" / "config"
TMP = Path(tempfile.mkdtemp(prefix="sshcm-invset-"))

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Var:
    """Stand-in for a tk.StringVar (HostForm._ok is driven without a window)."""

    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Top:
    destroyed = False

    def destroy(self):
        self.destroyed = True


def test_migrate_logic(dlg):
    print("\n[1] _do_migrate: new file, replace (with .bak), refusals")
    target = TMP / "mig.json"
    ok, msg = dlg._do_migrate(target, overwrite=False, source=EXAMPLE)
    check("migration of the example config writes the JSON", ok and target.exists(), msg)
    check("the message says it was verified and that ~/.ssh/config is untouched",
          "ssh -G" in msg and "non è stato toccato" in msg, msg)
    first = target.read_bytes()

    ok, msg = dlg._do_migrate(target, overwrite=False, source=EXAMPLE)
    check("an existing file is never replaced without the confirmation",
          not ok and target.read_bytes() == first, msg)

    marker = copy.deepcopy(read_json(target))
    marker["preferences"] = {"dark_theme": True}
    target.write_text(json.dumps(marker), encoding="utf-8")
    before = target.read_bytes()
    ok, msg = dlg._do_migrate(target, overwrite=True, source=EXAMPLE)
    check("with the confirmation the file is replaced", ok, msg)
    check("the previous content is kept in the .bak",
          (TMP / "mig.json.bak").read_bytes() == before)
    check("the new file is a valid inventory with the hosts of the config",
          bool(inventory.Inventory.load(target).host_lists()["TEST"]))

    missing = TMP / "nothing.json"
    ok, msg = dlg._do_migrate(missing, overwrite=False, source=TMP / "no-such-config")
    check("no source config: refused, nothing written", not ok and not missing.exists(), msg)


def test_choice(dlg):
    print("\n[2] Choosing the file: staged until Salva, validated")
    good = TMP / "good.json"
    shutil.copy(TMP / "mig.json", good)
    check("starts with no pending choice", dlg._pending_inv_path is None)
    err = dlg._apply_inventory_choice(good)
    check("a valid file is accepted and staged", err is None and dlg._pending_inv_path == str(good))
    check("nothing is written to the local pointer yet", AppSettings.inventory_path() == "")
    check("the status says it is used from the next start",
          "prossimo avvio" in dlg._var_inv_path.get() and str(good) in dlg._var_inv_path.get(),
          dlg._var_inv_path.get())
    bad = TMP / "bad.json"
    bad.write_text("{ not json", encoding="utf-8")
    err = dlg._apply_inventory_choice(bad)
    check("an invalid file is refused and the staged choice is kept",
          err and "non è un file di configurazione valido" in err
          and dlg._pending_inv_path == str(good), str(err))
    err = dlg._apply_inventory_choice(TMP / "new-dir" / "later.json")
    check("a missing file is accepted: the migration creates it at start",
          err is None and "verrà creato" in dlg._var_inv_note.get(), dlg._var_inv_note.get())
    check("the Salva pointer is not written by choosing", AppSettings.inventory_path() == "")


def test_status(dlg):
    print("\n[3] Status text and the configuration file shown")
    dlg._pending_inv_path = None
    active = inventory.inventory_path()
    check("active but another file is the one the next start will use: says so",
          "Usato dal prossimo avvio" in dlg._inventory_status()
          and str(active) in dlg._inventory_status(), dlg._inventory_status())
    AppSettings.set_inventory_path(active)         # what the start-up did to get here
    try:
        check("active and chosen = in use", "In uso" in dlg._inventory_status(),
              dlg._inventory_status())
    finally:
        AppSettings.set_inventory_path("")
    check("Info and Apri point to the JSON when active", dlg._config_file() == Path(active))
    generated = inventory._state["ssh"]          # the test's generated config, never ~/.ssh_connection
    inventory.deactivate()
    try:
        check("not active: it says the hosts still come from ~/.ssh/config",
              "ancora letti da ~/.ssh/config" in dlg._inventory_status()
              and "~/.ssh/config" in dlg._inventory_status(), dlg._inventory_status())
        check("not active: Apri opens ~/.ssh/config", dlg._config_file() == Path(dlg._ssh_config_path))
    finally:
        inventory.activate(active, generated)


def test_save_flow(dlg, on_ui, saved, json_path):
    print("\n[4] Host page on InventoryDocument, Salva writes the JSON")
    out = {}

    def load():
        dlg._load_values()
        out["doc_type"] = type(dlg._doc).__name__
        out["rows"] = list(dlg._host_tree.get_children())
        out["jump"] = dlg._var_jump["TEST"].get()
        out["info"] = dlg._var_info_config.get()
        out["hint"] = dlg._var_hosts_hint.get()
    on_ui(load)
    check("the working copy is an InventoryDocument", out["doc_type"] == "InventoryDocument", str(out))
    check("the host table is filled from the JSON", len(out["rows"]) > 3, str(out["rows"]))
    check("the jump host address is loaded", out["jump"] != "", str(out))
    check("Info shows the JSON path", out["info"] == str(json_path), out["info"])
    check("the hosts hint mentions the .bak of the JSON", ".bak" in out["hint"], out["hint"])

    before_prefs = read_json(json_path).get("preferences", {})

    def edit_and_save():
        dlg._doc.add_host("TEST", "uihost1", description="from the dialog")
        dlg._var_dark.set(True)
        dlg._save()
        out["error"] = dlg._var_error.get()
        out["dirty"] = dlg._doc.dirty
    on_ui(edit_and_save)
    data = read_json(json_path)
    names = [h["name"] for h in data["environments"]["TEST"]["hosts"]]
    check("Salva wrote the new host into the JSON", "uihost1" in names, out["error"])
    check("the preferences of the same Salva are in the JSON too (on_save ran first)",
          data.get("preferences", {}).get("dark_theme") is True, str(data.get("preferences")))
    check("the dialog reports success", out["error"] == dlg.SAVED_MESSAGE, out["error"])
    check("the working copy is clean after the save", out["dirty"] is False)
    check("the previous version is in the .bak", (json_path.with_name(json_path.name + ".bak")).exists())
    check("the generated ssh config knows the new host",
          "uihost1" in Path(inventory.ssh_config_path()).read_text(encoding="utf-8"))
    check("other keys of the file survived", data.get("format") == "ssh-connection-manager"
          and data["environments"]["TEST"].get("jump"), str(list(data)))
    check("the preferences of before were not lost",
          all(data.get("preferences", {}).get(k) == v for k, v in before_prefs.items()
              if k != "dark_theme"), "")

    # --- a change made by somebody else to the HOSTS between load and save: refused
    def stale():
        dlg._load_values()
        dlg._doc.add_host("TEST", "mine1")
        other = read_json(json_path)
        other["environments"]["TEST"]["hosts"].append(
            {"name": "theirs1", "hostname": "10.9.9.9", "description": ""})
        json_path.write_text(json.dumps(other), encoding="utf-8")
        dlg._save()
        out["conflict"] = dlg._var_error.get()
    on_ui(stale)
    names = [h["name"] for h in read_json(json_path)["environments"]["TEST"]["hosts"]]
    check("hosts changed on disk meanwhile: refused with a clear message",
          "modificato da un altro programma" in out["conflict"], out["conflict"])
    check("...and neither side was overwritten", "theirs1" in names and "mine1" not in names, str(names))

    # --- a preference changed by somebody else is not a conflict
    def prefs_elsewhere():
        dlg._load_values()
        dlg._doc.add_host("TEST", "mine2")
        other = read_json(json_path)
        other.setdefault("preferences", {})["keepalive_interval"] = 120
        json_path.write_text(json.dumps(other), encoding="utf-8")
        dlg._save()
        out["noconf"] = dlg._var_error.get()
    on_ui(prefs_elsewhere)
    names = [h["name"] for h in read_json(json_path)["environments"]["TEST"]["hosts"]]
    check("preferences changed elsewhere do not block the hosts", "mine2" in names, out["noconf"])


def test_last_error_and_pointer(dlg, on_ui, saved, json_path):
    print("\n[5] Salva: AppSettings.last_error, local pointer")
    out = {}
    real = dlg._on_save

    def failing(values):
        AppSettings.last_error = "Preferenze non salvate: file in sola lettura."
        return None

    def run_fail():
        dlg._load_values()
        dlg._doc.add_host("TEST", "neverwritten")
        dlg._on_save = failing
        dlg._save()
        out["err"] = dlg._var_error.get()
    on_ui(run_fail)
    dlg._on_save = real
    check("a shared write that failed is reported and keeps the dialog on the error",
          "sola lettura" in out["err"], out["err"])
    names = [h["name"] for h in read_json(json_path)["environments"]["TEST"]["hosts"]]
    check("...and the hosts were not written either", "neverwritten" not in names, str(names))

    target = TMP / "elsewhere.json"
    shutil.copy(json_path, target)

    def choose_and_save():
        dlg._load_values()
        out["err2"] = dlg._apply_inventory_choice(target)
        out["before"] = AppSettings.inventory_path()
        dlg._save()
        out["after"] = AppSettings.inventory_path()
        out["pending"] = dlg._pending_inv_path
        out["status"] = dlg._var_inv_path.get()
    on_ui(choose_and_save)
    check("choosing does not write the pointer", out["before"] == "", out["before"])
    check("Salva writes the local pointer", out["after"] == str(target), str(out))
    check("the status afterwards says it is used from the next start, nothing pending",
          out["pending"] is None and "prossimo avvio" in out["status"]
          and "ora in uso" in out["status"], out["status"])
    AppSettings.set_inventory_path("")


def test_cancel(dlg, on_ui, json_path):
    print("\n[6] Annulla drops the staged choice and the host edits")
    out = {}

    def run():
        dlg._load_values()
        dlg._doc.add_host("TEST", "cancelled")
        dlg._apply_inventory_choice(TMP / "ignored.json")
        dlg._load_values()                     # what opening the dialog again does
        out["pending"] = dlg._pending_inv_path
        out["has"] = dlg._doc.host("cancelled") is not None
    on_ui(run)
    check("reopening drops the staged file choice", out["pending"] is None)
    check("reopening drops the edits of the host list", out["has"] is False)
    check("the pointer was never written", AppSettings.inventory_path() == "")


def test_host_form_restore(dlg, on_ui):
    print("\n[7] HostForm: all-or-nothing with snapshot()/restore()")
    from ssh_connection.gui.settings_dialog import HostForm
    out = {}

    def make(entry=None, forwards=None):
        form = HostForm.__new__(HostForm)
        form._dlg, form._entry, form._doc = dlg, entry, dlg._doc
        form._vars = {k: Var(v) for k, v in dict(
            name="formhost", dest="", dest_port="22", local_port="", description="d",
            hostname="", port="").items()}
        form._var_env = Var("TEST")
        form._forwards = forwards or []
        form._forwards_loaded = []
        form._rules, form._rules_loaded = {}, {}        # no shared blocks here
        form._new_group_error = lambda: ""
        form._apply_membership = lambda name: None
        form._var_error = Var()
        form._top = Top()
        return form

    def run():
        dlg._load_values()
        doc = dlg._doc
        out["start"] = len(doc.hosts())
        good = make()
        good._ok()
        out["after_ok"] = (len(doc.hosts()), doc.host("formhost") is not None, good._top.destroyed)
        # a host + a forward that does not validate: the host must not stay
        bad = make(forwards=[PortForward(local_port=0)])
        bad._vars["name"].set("formhost2")
        bad._ok()
        out["after_bad"] = (len(doc.hosts()), doc.host("formhost2") is not None,
                            bad._top.destroyed, bad._var_error.get())
        # a duplicate name: refused, the working copy unchanged
        dup = make()
        dup._ok()
        out["after_dup"] = (len(doc.hosts()), dup._top.destroyed, dup._var_error.get())
    on_ui(run)
    check("a valid form adds the host to the working copy and closes",
          out["after_ok"] == (out["start"] + 1, True, True), str(out))
    check("a host + forwards that fail leave no half-added host and keep the form open",
          out["after_bad"][:3] == (out["start"] + 1, False, False) and out["after_bad"][3],
          str(out["after_bad"]))
    check("a duplicate name is refused with a message, the copy unchanged",
          out["after_dup"][0] == out["start"] + 1 and out["after_dup"][1] is False
          and out["after_dup"][2], str(out["after_dup"]))


def test_stage_inventory(dlg, on_ui):
    print("\n[8] Import: an inventory is staged into the working copy (nothing written)")
    out = {}

    def run():
        dlg._load_values()
        doc = dlg._doc
        new = copy.deepcopy(doc.data)
        new["environments"]["TEST"]["hosts"].append(
            {"name": "imported1", "hostname": "10.1.1.1", "description": ""})
        new["preferences"] = {"keepalive_interval": 999}       # not taken from here
        dlg._stage_inventory(new)
        out["dirty"] = doc.dirty
        out["host"] = doc.host("imported1") is not None
        out["prefs"] = doc.data.get("preferences", {}).get("keepalive_interval")
        broken = copy.deepcopy(new)
        broken["environments"]["TEST"]["hosts"].append({"name": "x"})     # no hostname
        before = copy.deepcopy(doc.data)
        try:
            dlg._stage_inventory(broken)
            out["refused"] = False
        except ConfigError:
            out["refused"] = doc.data == before
    on_ui(run)
    check("the hosts of the import are in the working copy, marked as unsaved",
          out["dirty"] and out["host"], str(out))
    check("its preferences are not taken from there", out["prefs"] != 999, str(out["prefs"]))
    check("an invalid inventory is refused and changes nothing", out["refused"] is True)


def main():
    from ssh_connection.gui.search_dialog import SearchPopup
    from ssh_connection.gui.settings_dialog import SettingsDialog

    AppSettings.path = TMP / "local.json"
    AppSettings._shared_cache.update(at=None, inv=None)
    inventory.deactivate()
    inventory.set_configured_path(None)
    json_path = TMP / "main.json"
    creds = TMP / "settings.xml"
    ConfigLoader.save_maven_credentials("u1", "p1", creds)
    real_path = ConfigLoader.maven_settings_path
    ConfigLoader.maven_settings_path = staticmethod(lambda: creds)

    popup = SearchPopup(host_provider=lambda: list(inventory.host_lists().items()),
                        on_select=lambda h: None)
    popup.start()
    done = threading.Event()

    def on_ui(fn):
        def wrapped():
            try:
                fn()
            finally:
                done.set()
        done.clear()
        popup.run_on_ui(wrapped)
        return done.wait(30)

    saved = {}

    def on_save(values):
        values = {k: v for k, v in values.items() if k not in ("hotkey", "autostart")}
        saved.update(values)
        AppSettings.update(**values)
        return None

    try:
        res = inventory.migrate(source=EXAMPLE, target=json_path, preferences={}, groups={})
        assert res.ok, res.message
        inventory.activate(json_path, TMP / "generated_ssh_config")
        AppSettings._shared_cache.update(at=None, inv=None)
        dlg = SettingsDialog(ui_host=popup, host_provider=lambda: list(inventory.host_lists().items()),
                             version="9", on_save=on_save,
                             ssh_config_path=TMP / "legacy_config")
        dlg.prewarm()                        # built withdrawn: no window, no focus change
        on_ui(dlg._load_values)

        test_migrate_logic(dlg)
        on_ui(lambda: test_choice(dlg))
        on_ui(lambda: test_status(dlg))
        test_save_flow(dlg, on_ui, saved, json_path)
        test_last_error_and_pointer(dlg, on_ui, saved, json_path)
        test_cancel(dlg, on_ui, json_path)
        test_host_form_restore(dlg, on_ui)
        test_stage_inventory(dlg, on_ui)
    finally:
        ConfigLoader.maven_settings_path = real_path
        popup.stop()
        inventory.deactivate()
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name in FAILED:
            print(f"  FAILED: {name}")
        sys.exit(1)


if __name__ == "__main__":
    main()
