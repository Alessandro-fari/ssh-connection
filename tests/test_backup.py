#!/usr/bin/env python3
"""
Tests for the export / import of everything (config.backup) and for the
settings pages that use it: Backup, Gruppi, Sessioni (terminal mode,
automatic reconnection).

- format: marker, version, sections; credentials encrypted (never in clear,
  wrong passphrase / tampering / hostile KDF parameters all fail);
- compatibility: the old preferences file and a raw ssh config are accepted,
  a newer format_version is refused, older ones go through _MIGRATIONS;
- import is validated as a whole BEFORE writing (no partial import) and
  write_plan undoes what it wrote if a step fails;
- the settings dialog: groups editing, host rename / delete following into
  favorites, groups and recents, import staged in the dialog and written
  only by "Salva".

Everything works on temporary files: the real preferences, ~/.ssh/config
and ~/.m2/settings.xml are never touched.

Run:  py tests/test_backup.py
"""

import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config import backup
from ssh_connection.config.app_settings import AppSettings
from ssh_connection.config.backup import BackupError
from ssh_connection.config.config_loader import ConfigLoader
from ssh_connection.ssh.ssh_config_editor import SshConfigDocument
from ssh_connection.ssh.ssh_config_parser import SshConfigParser

EXAMPLE_CONFIG = project_root / "example_config" / "config"
ROOT = Path(tempfile.mkdtemp(prefix="sshcm-backup-"))
USER, PASSWORD, PASSPHRASE = "DOM" + chr(92) + "mario.rossi", "s3gr3ta-Pw!-9", "frase lunga 123"

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    print(f"  {'OK' if condition else 'FAIL'}  {name}  {'' if condition else detail}")
    if not condition and os.environ.get("PYTEST_CURRENT_TEST"):
        raise AssertionError(f"{name} {detail}")


def raises(fn, *args, **kw):
    """The BackupError message, or None if fn did not raise it."""
    try:
        fn(*args, **kw)
    except BackupError as e:
        return str(e)
    return None


class Sandbox:
    def __init__(self, n: int):
        self.dir = ROOT / f"sb{n}"
        self.dir.mkdir()
        self.prefs = self.dir / "prefs.json"
        self.config = self.dir / "ssh" / "config"
        self.config.parent.mkdir()
        shutil.copy(EXAMPLE_CONFIG, self.config)
        self.creds = self.dir / "m2" / "settings.xml"


_count = [0]


@contextlib.contextmanager
def sandbox():
    """Fresh prefs file, ssh config and settings.xml, wired into the app."""
    _count[0] += 1
    sb = Sandbox(_count[0])
    saved = (AppSettings.path, SshConfigParser.__dict__["get_config_path"],
             ConfigLoader.__dict__["maven_settings_path"])
    AppSettings.path = sb.prefs
    SshConfigParser.get_config_path = staticmethod(lambda: sb.config)
    ConfigLoader.maven_settings_path = staticmethod(lambda: sb.creds)
    ConfigLoader.save_maven_credentials(USER, PASSWORD)
    try:
        yield sb
    finally:
        AppSettings.path, SshConfigParser.get_config_path, ConfigLoader.maven_settings_path = saved


def all_sections():
    return ("preferences", "ssh_config", "credentials")


# ----------------------------------------------------------------------

def test_roundtrip_and_encryption():
    print("\n[1] Export -> import roundtrip, credentials encrypted")
    with sandbox() as sb:
        AppSettings.update(favorites=["a", "b"], host_groups={"Settlement": ["a"], "Finance": ["b"]},
                           terminal_mode="tabs_env", dark_theme=True, keepalive_interval=300)
        original_config = sb.config.read_bytes().decode("utf-8")      # byte for byte (CRLF kept)
        out = sb.dir / "backup.json"
        lines = backup.export_backup(out, all_sections(), PASSPHRASE, app_version="1.2.3")
        text = out.read_text(encoding="utf-8")
        doc = json.loads(text)
        check("marker and version", doc["format"] == backup.FORMAT and
              doc["format_version"] == backup.FORMAT_VERSION and doc["app_version"] == "1.2.3")
        check("exported_at present", len(doc["exported_at"]) >= 19)
        check("preferences section carries groups and terminal mode",
              doc["preferences"]["host_groups"] == {"Settlement": ["a"], "Finance": ["b"]}
              and doc["preferences"]["terminal_mode"] == "tabs_env")
        check("ssh config embedded as is", doc["ssh_config"] == original_config)
        check("password never in clear", PASSWORD not in text and "s3gr3ta" not in text)
        check("username never in clear", "mario.rossi" not in text)
        check("credentials are an encrypted blob",
              doc["credentials"]["encrypted"] is True and doc["credentials"]["kdf"] == "scrypt"
              and set(("salt", "nonce", "ciphertext")) <= set(doc["credentials"]))
        check("export reports every section", len(lines) == 3, str(lines))

        # change everything, then import the backup back
        AppSettings.update(favorites=["zzz"], host_groups={}, terminal_mode="separate",
                           dark_theme=False, keepalive_interval=60)
        sb.config.write_bytes((original_config + "\n# local change\n").encode("utf-8"))
        ConfigLoader.save_maven_credentials("altro", "altra")
        bk = backup.read_backup(out)
        check("read_backup sees the three sections", bk.kind == "backup" and
              bk.sections == all_sections(), str(bk.sections))
        plan = backup.plan_import(bk, all_sections(), "replace", PASSPHRASE)
        check("plan decrypts the credentials", plan.credentials == (USER, PASSWORD))
        check("summary mentions preferences, config and user",
              len(plan.summary) == 3 and "mario.rossi" in plan.summary[2])
        check("summary never shows the password", PASSWORD not in "\n".join(plan.summary))
        written = backup.write_plan(plan)
        check("write_plan reports three steps", len(written) == 3, str(written))
        check("preferences restored", AppSettings.get("favorites") == ["a", "b"]
              and AppSettings.get("terminal_mode") == "tabs_env"
              and AppSettings.get("dark_theme") is True
              and AppSettings.get("keepalive_interval") == 300)
        check("groups restored", AppSettings.groups() == {"Settlement": ["a"], "Finance": ["b"]})
        check("ssh config restored byte for byte",
              sb.config.read_bytes().decode("utf-8") == original_config)
        check("config.bak holds the replaced file",
              (sb.config.parent / "config.bak").read_bytes().decode("utf-8")
              .endswith("# local change\n"))
        check("credentials restored",
              ConfigLoader.read_maven_credentials_raw() == (USER, PASSWORD))

        # credentials are opt-in
        light = sb.dir / "light.json"
        backup.export_backup(light, ("preferences", "ssh_config"))
        check("no credentials unless asked", "credentials" not in json.loads(
            light.read_text(encoding="utf-8")))
        check("credentials need a passphrase", "passphrase" in (raises(
            backup.export_backup, sb.dir / "x.json", all_sections(), "") or ""))
        check("failed export leaves no file", not (sb.dir / "x.json").exists())
        check("nothing to export is refused", raises(backup.export_backup, sb.dir / "y.json", ()))


def test_credentials_tampering():
    print("\n[2] Credentials: wrong passphrase, tampering, hostile parameters")
    with sandbox() as sb:
        out = sb.dir / "b.json"
        backup.export_backup(out, ("credentials",), PASSPHRASE)
        good = json.loads(out.read_text(encoding="utf-8"))
        bk = backup.read_backup(out)
        check("wrong passphrase refused", raises(backup.plan_import, bk, ["credentials"],
                                                 "replace", "sbagliata") is not None)
        check("missing passphrase refused", raises(backup.plan_import, bk, ["credentials"],
                                                   "replace", "") is not None)
        check("right passphrase accepted", backup.plan_import(
            bk, ["credentials"], "replace", PASSPHRASE).credentials == (USER, PASSWORD))

        def with_blob(**changes):
            doc = json.loads(json.dumps(good))
            doc["credentials"].update(changes)
            p = sb.dir / "t.json"
            p.write_text(json.dumps(doc), encoding="utf-8")
            return backup.read_backup(p)

        import base64
        ct = bytearray(base64.b64decode(good["credentials"]["ciphertext"]))
        ct[0] ^= 1
        tampered = with_blob(ciphertext=base64.b64encode(bytes(ct)).decode())
        check("flipped ciphertext bit refused", raises(
            backup.plan_import, tampered, ["credentials"], "replace", PASSPHRASE) is not None)
        salt = bytearray(base64.b64decode(good["credentials"]["salt"]))
        salt[0] ^= 1
        check("changed salt refused", raises(
            backup.plan_import, with_blob(salt=base64.b64encode(bytes(salt)).decode()),
            ["credentials"], "replace", PASSPHRASE) is not None)
        check("hostile scrypt cost refused without computing it", raises(
            backup.plan_import, with_blob(n=2 ** 30), ["credentials"], "replace",
            PASSPHRASE) is not None)
        check("unknown cipher refused", raises(
            backup.plan_import, with_blob(cipher="ROT13"), ["credentials"], "replace",
            PASSPHRASE) is not None)
        check("garbage base64 refused", raises(
            backup.plan_import, with_blob(nonce="!!!"), ["credentials"], "replace",
            PASSPHRASE) is not None)
        doc = json.loads(json.dumps(good))
        doc["credentials"] = {"username": "u", "password": "p"}
        p = sb.dir / "plain.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        check("credentials in clear in a file are refused", raises(backup.read_backup, p))


def test_old_formats():
    print("\n[3] Compatibility: old preferences file, raw ssh config")
    with sandbox() as sb:
        old = sb.dir / "old_prefs.json"
        old.write_text(json.dumps({"favorites": ["x", "y"], "hotkey": "Ctrl+Alt+K",
                                   "search_env": "PROD", "mystery_key": 1}), encoding="utf-8-sig")
        bk = backup.read_backup(old)
        check("old prefs file recognised (BOM tolerated)", bk.kind == "prefs" and
              bk.sections == ("preferences",))
        plan = backup.plan_import(bk, ["preferences"])
        check("old prefs applied", plan.preferences["favorites"] == ["x", "y"] and
              plan.preferences["hotkey"] == "Ctrl+Alt+K")
        check("unknown key ignored with a warning", "mystery_key" not in plan.preferences and
              any("mystery_key" in w for w in plan.warnings), str(plan.warnings))
        backup.write_plan(plan)
        check("old prefs written", AppSettings.get("search_env") == "PROD" and
              AppSettings.favorites() == ["x", "y"])

        raw = sb.dir / "config_dump"
        raw.write_text(EXAMPLE_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        bk = backup.read_backup(raw)
        check("raw ssh config recognised", bk.kind == "ssh_config" and
              bk.sections == ("ssh_config",))
        sb.config.write_text("Host solo\n    HostName 1.2.3.4\n", encoding="utf-8")
        plan = backup.plan_import(bk, ["ssh_config"])
        check("raw config plan counts hosts", "host" in plan.summary[0].lower() and
              "righe aggiunte" in plan.summary[0], plan.summary[0])
        backup.write_plan(plan)
        check("raw config written", sb.config.read_text(encoding="utf-8") ==
              EXAMPLE_CONFIG.read_text(encoding="utf-8"))

        for name, content in (("note.txt", "buongiorno a tutti\n"), ("arr.json", "[1, 2]"),
                              ("other.json", '{"a": 1}'), ("empty.json", "{}"),
                              ("bin.dat", "Host x\x00\x01")):
            p = sb.dir / name
            p.write_bytes(content.encode())
            check(f"{name} refused", raises(backup.read_backup, p) is not None)
        check("missing file refused", raises(backup.read_backup, sb.dir / "nope.json"))
        big = sb.dir / "big.json"
        big.write_bytes(b" " * (backup.MAX_FILE_BYTES + 1))
        check("oversized file refused", raises(backup.read_backup, big))


def test_versions():
    print("\n[4] format_version: future refused, older migrated")
    with sandbox() as sb:
        def write(**top):
            doc = {"format": backup.FORMAT, "format_version": 1, "preferences": {"favorites": ["a"]}}
            doc.update(top)
            p = sb.dir / "v.json"
            p.write_text(json.dumps(doc), encoding="utf-8")
            return p
        msg = raises(backup.read_backup, write(format_version=backup.FORMAT_VERSION + 1))
        check("newer format refused with a clear message", msg and "più recente" in msg, str(msg))
        for bad in (0, "1", None, True, 1.5):
            check(f"format_version {bad!r} refused", raises(backup.read_backup,
                                                            write(format_version=bad)) is not None)
        check("marker without version refused", raises(backup.read_backup, _no_version(sb)))
        check("backup with no section refused", raises(
            backup.read_backup, write(preferences=None)) is not None)
        check("section of the wrong type refused", raises(
            backup.read_backup, write(preferences=["x"])) is not None)

        real_version, real_migrations = backup.FORMAT_VERSION, dict(backup._MIGRATIONS)
        try:
            backup.FORMAT_VERSION = 2
            check("old version without a migration refused", raises(
                backup.read_backup, write(format_version=1)) is not None)
            backup._MIGRATIONS[1] = lambda d: {**d, "preferences": {"favorites": ["migrated"]}}
            bk = backup.read_backup(write(format_version=1))
            check("migration applied", bk.preferences == {"favorites": ["migrated"]} and
                  bk.version == 2, str(bk))
        finally:
            backup.FORMAT_VERSION = real_version
            backup._MIGRATIONS.clear()
            backup._MIGRATIONS.update(real_migrations)
        check("unknown section warned", backup.read_backup(write(extra=1)).warnings != [])


def _no_version(sb):
    p = sb.dir / "nv.json"
    p.write_text(json.dumps({"format": backup.FORMAT, "preferences": {}}), encoding="utf-8")
    return p


def test_no_partial_import():
    print("\n[5] Validation before writing, rollback on failure")
    with sandbox() as sb:
        AppSettings.update(favorites=["keep"])
        before_prefs = sb.prefs.read_text(encoding="utf-8")
        before_config = sb.config.read_text(encoding="utf-8")
        before_creds = sb.creds.read_text(encoding="utf-8")

        def doc(**sections):
            p = sb.dir / "imp.json"
            p.write_text(json.dumps({"format": backup.FORMAT, "format_version": 1, **sections}),
                         encoding="utf-8")
            return backup.read_backup(p)

        for label, ssh in (("empty", "   \n"), ("no Host line", "# solo commenti\nPort 22\n"),
                           ("binary", "Host a\x00b\n")):
            bk = doc(preferences={"favorites": ["new"]}, ssh_config=ssh)
            check(f"invalid ssh config ({label}) refuses the whole import",
                  raises(backup.plan_import, bk, ["preferences", "ssh_config"]) is not None)
        bk = doc(preferences={"favorites": ["new"]}, ssh_config="Host a\n    HostName 1.1.1.1\n",
                 credentials={"encrypted": True, "cipher": "AES-256-GCM", "kdf": "scrypt",
                              "n": 1024, "r": 8, "p": 1, "salt": "AAAA", "nonce": "AAAA",
                              "ciphertext": "AAAA"})
        check("bad credentials refuse the whole import", raises(
            backup.plan_import, bk, all_sections(), "replace", "x") is not None)
        check("section not in the file refused", raises(
            backup.plan_import, doc(preferences={}), ["ssh_config"]) is not None)
        check("no section chosen refused", raises(backup.plan_import, doc(preferences={}), []))
        check("unknown mode refused", raises(
            backup.plan_import, doc(preferences={"favorites": []}), ["preferences"], "swap"))
        check("nothing was written by any failed plan",
              sb.prefs.read_text(encoding="utf-8") == before_prefs and
              sb.config.read_text(encoding="utf-8") == before_config and
              sb.creds.read_text(encoding="utf-8") == before_creds)

        # plan_import never writes, even when it succeeds
        good = doc(preferences={"favorites": ["new"]}, ssh_config="Host a\n    HostName 1.1.1.1\n")
        plan = backup.plan_import(good, ["preferences", "ssh_config"])
        check("a valid plan alone writes nothing",
              sb.prefs.read_text(encoding="utf-8") == before_prefs and
              sb.config.read_text(encoding="utf-8") == before_config)

        # rollback: credentials step fails after the config was replaced
        import ssh_connection.config.backup as bmod
        plan.credentials = ("u", "p")
        real_save = ConfigLoader.save_maven_credentials

        def boom(*a, **k):
            raise ValueError("disco pieno")
        ConfigLoader.save_maven_credentials = staticmethod(boom)
        try:
            msg = raises(bmod.write_plan, plan)
        finally:
            ConfigLoader.save_maven_credentials = real_save
        check("failed step reported to the user", msg and "disco pieno" in msg, str(msg))
        check("config restored after the failure", sb.config.read_text(encoding="utf-8")
              == before_config)
        check("preferences untouched after the failure", sb.prefs.read_text(encoding="utf-8")
              == before_prefs)

        # the file changed since it was read: the existing check still applies
        plan = backup.plan_import(good, ["ssh_config"])
        check("write_plan keeps working on a clean state", backup.write_plan(plan) != [])


def test_merge_and_sanitizing():
    print("\n[6] Merge mode, invalid values skipped")
    with sandbox():
        AppSettings.update(favorites=["a", "b"], recents=["r1"],
                           host_groups={"G1": ["a"], "G2": ["b"]},
                           file_search_paths={"h": ["/p1"]})
        bk = backup.Backup("prefs", preferences={
            "favorites": ["b", "c"], "recents": ["r2"],
            "host_groups": {"G1": ["a", "z"], "G3": ["c"]}, "file_search_paths": {"h": ["/p2"]},
            "terminal_mode": "tabs_all"})
        merged = backup.plan_import(bk, ["preferences"], "merge").preferences
        check("favorites merged without duplicates", merged["favorites"] == ["a", "b", "c"],
              str(merged["favorites"]))
        check("groups merged group by group", merged["host_groups"] ==
              {"G1": ["a", "z"], "G2": ["b"], "G3": ["c"]}, str(merged["host_groups"]))
        check("recents and folders merged", merged["recents"] == ["r1", "r2"] and
              merged["file_search_paths"] == {"h": ["/p1", "/p2"]})
        check("scalars come from the file in merge mode too", merged["terminal_mode"] == "tabs_all")
        replaced = backup.plan_import(bk, ["preferences"], "replace").preferences
        check("replace mode takes the file as is", replaced["favorites"] == ["b", "c"] and
              replaced["host_groups"] == {"G1": ["a", "z"], "G3": ["c"]})

        bad = backup.Backup("prefs", preferences={"terminal_mode": "wt-magico", "dark_theme": "si",
                                                  "search_env": "QA", "hotkey": "Ctrl",
                                                  "keepalive_interval": 99999})
        plan = backup.plan_import(bad, ["preferences"])
        check("invalid enum / bool / hotkey skipped", set(plan.preferences) == {"keepalive_interval"},
              str(plan.preferences))
        check("each skip warned", len(plan.warnings) == 4, str(plan.warnings))
        check("out-of-range number clamped like the settings do",
              plan.preferences["keepalive_interval"] == 3600)


# ----------------------------------------------------------------------
# JSON inventory

def _scheme(name, bg="#101010"):
    s = {"name": name, "background": bg, "foreground": "#eeeeee"}
    for k in ("black", "red", "green", "yellow", "blue", "purple", "cyan", "white"):
        s[k] = "#222222"
        s["bright" + k.capitalize()] = "#444444"
    return s


@contextlib.contextmanager
def inventory_sandbox(prefs=None, groups=None):
    """A sandbox whose hosts live in a JSON (migrated from the example config
    with the real ssh -G) and which is the active inventory."""
    from ssh_connection.config import inventory as inv_mod
    with sandbox() as sb:
        sb.json = sb.dir / "inv" / "ssh-connection.json"
        sb.generated = sb.dir / "inv" / "ssh_config"
        result = inv_mod.migrate(sb.config, sb.json, preferences=prefs or {}, groups=groups or {})
        assert result.ok, result.message
        inv_mod.activate(sb.json, sb.generated)
        try:
            yield sb
        finally:
            inv_mod.deactivate()


def _hosts(path):
    from ssh_connection.config import inventory as inv_mod
    return sorted(n for names in inv_mod.Inventory.load(path).host_lists().values() for n in names)


def _write_old_backup(sb):
    """A backup of the previous format: the ssh config text, no inventory."""
    p = sb.dir / "old.json"
    p.write_text(json.dumps({"format": backup.FORMAT, "format_version": 1,
                             "ssh_config": sb.config.read_text(encoding="utf-8"),
                             "preferences": {"favorites": ["from-old"]}}), encoding="utf-8")
    return p


def test_inventory_backup():
    print("\n[8] Inventory in the backup: export, import (also of an old ssh_config backup)")
    from ssh_connection.config import inventory as inv_mod
    from ssh_connection.config import inventory_migrate
    with inventory_sandbox(prefs={"favorites": ["keep-me"]}, groups={"G": ["keep-me"]}) as sb:
        names = _hosts(sb.json)
        check("the sandbox inventory has hosts", len(names) > 3, str(names))
        out = sb.dir / "b.json"
        lines = backup.export_backup(out, ("preferences", "ssh_config"))
        doc = json.loads(out.read_text(encoding="utf-8"))
        check("export carries the inventory, not the ssh config text",
              "inventory" in doc and "ssh_config" not in doc)
        in_doc = []
        for e in doc["inventory"]["environments"].values():
            in_doc += [h["name"] for h in e["hosts"]]
            if e.get("jump"):
                in_doc.append(e["jump"]["name"])
        check("the inventory section is the JSON document", sorted(in_doc) == names)
        check("export says how many hosts", any("Inventario JSON" in l and str(len(names)) in l
                                                for l in lines), str(lines))
        bk = backup.read_backup(out)
        check("read_backup sees the inventory section",
              bk.inventory is not None and "inventory" in bk.sections and bk.ssh_config is None)

        # replace: a host is deleted and a favorite changed, then the backup is imported
        doc2 = inv_mod.InventoryDocument.load(sb.json)
        gone = next(h.name for h in doc2.hosts() if not h.is_jump)
        doc2.delete_host(gone)
        doc2.save()
        AppSettings.update(favorites=["changed"])
        check("the host is really gone", gone not in _hosts(sb.json))
        plan = backup.plan_import(bk, ["ssh_config"], "replace")     # either name asks for the hosts
        check("plan prepared the inventory, not an ssh config", plan.inventory is not None
              and plan.ssh_config is None)
        check("summary counts the hosts", any("Host e tunnel" in l and ".bak" in l
                                              for l in plan.summary), str(plan.summary))
        check("nothing written by planning", gone not in _hosts(sb.json))
        written = backup.write_plan(plan)
        check("the host is back in the JSON", gone in _hosts(sb.json), str(written))
        check("the inventory's own preferences were not replaced",
              AppSettings.get("favorites") == ["changed"])
        check("a .bak of the previous JSON was made",
              sb.json.with_name(sb.json.name + ".bak").exists())
        lists = inv_mod.host_lists()
        check("the app sees the import", gone in lists["TEST"] + lists["PROD"])

        # old backup: ssh config text -> converted (really verified with ssh -G)
        old = backup.read_backup(_write_old_backup(sb))
        check("an old backup has the ssh_config text", old.ssh_config is not None and
              old.inventory is None)
        doc2 = inv_mod.InventoryDocument.load(sb.json)
        doc2.delete_host(gone)
        doc2.save()
        plan = backup.plan_import(old, ["ssh_config"], "replace")
        check("old ssh config converted into an inventory", plan.inventory is not None
              and plan.ssh_config is None and any("convertito" in w for w in plan.warnings),
              str(plan.warnings))
        backup.write_plan(plan)
        check("converted hosts equal the original ones", _hosts(sb.json) == names,
              str(_hosts(sb.json)))

        # a conversion ssh -G does not confirm is refused, nothing written
        before = sb.json.read_bytes()
        real = inventory_migrate.verify_equivalence
        inventory_migrate.verify_equivalence = lambda *a, **k: ["h1: port: 22 -> 2222"]
        try:
            msg = raises(backup.plan_import, old, ["ssh_config"])
        finally:
            inventory_migrate.verify_equivalence = real
        check("a non equivalent conversion is refused with the first difference",
              msg is not None and "h1: port" in msg, str(msg))
        check("and the JSON is untouched", sb.json.read_bytes() == before)

        # a broken inventory section in a backup
        bad = json.loads(out.read_text(encoding="utf-8"))
        bad["inventory"]["environments"]["QA"] = {"hosts": []}
        p = sb.dir / "bad.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        msg = raises(backup.read_backup, p)
        check("an invalid inventory in a backup is refused when read",
              msg is not None and "QA" in msg, str(msg))


def _make_with_creds(sb, inventory_backup):
    doc = json.loads(inventory_backup.read_text(encoding="utf-8"))
    doc["credentials"] = backup.encrypt_credentials(USER, PASSWORD, PASSPHRASE)
    p = sb.dir / "withcreds.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_inventory_merge_and_rollback():
    print("\n[9] Inventory: merge, rollback, app still on ~/.ssh/config")
    from ssh_connection.config import inventory as inv_mod
    from ssh_connection.config import inventory_migrate
    with inventory_sandbox(prefs={"favorites": ["keep-me"]}) as sb:
        out = sb.dir / "b.json"
        backup.export_backup(out, ("ssh_config",))
        bk = backup.read_backup(out)
        doc = inv_mod.InventoryDocument.load(sb.json)
        victims = [h.name for h in doc.hosts() if not h.is_jump][:2]
        for v in victims:
            doc.delete_host(v)
        doc.add_host("TEST", "only-here", "10.9.9.9", 22, 2999, "mine")
        doc.save()
        plan = backup.plan_import(bk, ["inventory"], "merge")
        backup.write_plan(plan)
        now = _hosts(sb.json)
        check("merge gives the missing hosts back", all(v in now for v in victims), str(now))
        check("merge keeps the host that is only here, as it was",
              any(h.name == "only-here" and h.description == "mine"
                  for h in inv_mod.InventoryDocument.load(sb.json).hosts()))
        plan = backup.plan_import(bk, ["inventory"], "merge")
        check("a second merge adds nothing", plan.summary and "+0 nuovi" in plan.summary[0],
              str(plan.summary))
        backup.write_plan(backup.plan_import(bk, ["inventory"], "replace"))
        check("replace drops the host that is only here", "only-here" not in _hosts(sb.json))

        # rollback: the credentials step fails after the inventory was written
        doc = inv_mod.InventoryDocument.load(sb.json)
        doc.delete_host(victims[0])
        doc.save()
        marker = sb.json.read_bytes()
        both = backup.read_backup(_make_with_creds(sb, out))
        plan = backup.plan_import(both, ["inventory", "credentials"], "replace", PASSPHRASE)
        real = ConfigLoader.save_maven_credentials

        def boom(*a):
            raise ValueError("disco pieno")
        ConfigLoader.save_maven_credentials = staticmethod(boom)
        try:
            msg = raises(backup.write_plan, plan)
        finally:
            ConfigLoader.save_maven_credentials = real
        check("write_plan fails with the credentials error",
              msg is not None and "disco pieno" in msg, str(msg))
        check("the inventory import was undone", sb.json.read_bytes() == marker)

    # the app still reads ~/.ssh/config: an inventory section becomes a generated config
    with sandbox() as sb:
        res = inventory_migrate.migrate(sb.config, sb.dir / "x.json")
        inv_doc = json.loads((sb.dir / "x.json").read_text(encoding="utf-8"))
        p = sb.dir / "inv-backup.json"
        p.write_text(json.dumps({"format": backup.FORMAT, "format_version": 1,
                                 "inventory": inv_doc}), encoding="utf-8")
        check("not active in this sandbox", not inv_mod.is_active())
        plan = backup.plan_import(backup.read_backup(p), ["ssh_config"])
        check("an inventory backup becomes the equivalent generated ssh config",
              plan.inventory is None and plan.ssh_config and "Host " in plan.ssh_config
              and any("non è attivo" in w for w in plan.warnings), str(plan.warnings))
        backup.write_plan(plan)
        check("and it is what the ssh config now holds",
              sb.config.read_text(encoding="utf-8") == plan.ssh_config
              and sb.config.with_name("config.bak").exists())
        check("export in this mode keeps the ssh_config text",
              "ssh_config" in backup.build_backup(("ssh_config",))[0])
        check("a file without hosts is refused",
              raises(backup.plan_import, backup.Backup("backup", preferences={}), ["ssh_config"])
              is not None)


def test_merge_styles_and_schemes():
    print("\n[10] Merge of group styles and colour schemes")
    with sandbox():
        AppSettings.update(group_styles={"Old": {"color": "#112233", "scheme": ""},
                                         "Both": {"color": "#aaaaaa", "scheme": ""}},
                           color_schemes={"Mine": _scheme("Mine"),
                                          "Both": _scheme("Both", "#000000")})
        bk = backup.Backup("prefs", preferences={
            "group_styles": {"New": {"color": "#445566", "scheme": "Mine"},
                             "Both": {"color": "#ffffff", "scheme": ""}},
            "color_schemes": {"Theirs": _scheme("Theirs"), "Both": _scheme("Both", "#ffffff")}})
        plan = backup.plan_import(bk, ["preferences"], "merge")
        gs, cs = plan.preferences["group_styles"], plan.preferences["color_schemes"]
        check("styles merged group by group", set(gs) == {"Old", "Both", "New"}, str(gs))
        check("a group already styled keeps its style", gs["Both"]["color"] == "#aaaaaa", str(gs))
        check("schemes merged by name, the existing one kept",
              set(cs) == {"Mine", "Theirs", "Both"} and cs["Both"]["background"] == "#000000",
              str(cs))
        check("summary says how many", "stili dei gruppi 3 (ora 2)" in plan.summary[0]
              and "schemi colore 3 (ora 2)" in plan.summary[0], plan.summary[0])
        rep = backup.plan_import(bk, ["preferences"], "replace").preferences
        check("replace takes the file's", set(rep["group_styles"]) == {"New", "Both"}
              and set(rep["color_schemes"]) == {"Theirs", "Both"})
        backup.write_plan(plan)
        check("written", set(AppSettings.get("group_styles")) == {"Old", "Both", "New"})
        d, _ = backup.build_backup(("preferences",))
        check("exported again in full",
              set(d["preferences"]["color_schemes"]) == {"Mine", "Theirs", "Both"})
    with inventory_sandbox() as sb:
        AppSettings.update(group_styles={"Old": {"color": "#112233", "scheme": ""}})
        bk = backup.Backup("prefs", preferences={"group_styles": {"New": {"color": "#445566",
                                                                           "scheme": ""}}})
        backup.write_plan(backup.plan_import(bk, ["preferences"], "merge"))
        data = json.loads(sb.json.read_text(encoding="utf-8"))
        check("with the inventory active they land in the JSON preferences",
              set(data["preferences"]["group_styles"]) == {"Old", "New"})


# ----------------------------------------------------------------------
# GUI

def test_dialog_groups_backup_import():
    print("\n[7] Settings dialog: Gruppi, host rename, Sessioni, Backup (opens windows briefly)")
    from ssh_connection.gui.search_dialog import SearchPopup
    from ssh_connection.gui.settings_dialog import PAGES, SettingsDialog
    check("new pages in the sidebar, groups after favorites",
          [k for k, _, _ in PAGES].index("groups") == [k for k, _, _ in PAGES].index("favorites") + 1
          and {"groups", "backup"} <= {k for k, _, _ in PAGES}
          and not {"sessions", "notifications"} & {k for k, _, _ in PAGES})
    hosts = [("TEST", ["login_test", "app-server-tf01"]), ("PROD", ["login_prod", "db-pe01"])]
    with sandbox() as sb:
        AppSettings.update(favorites=["db-pe01", "app-server-tf01"],
                           recents=["app-server-tf01", "login_test"],
                           host_groups={"Settlement": ["app-server-tf01"], "Finance": []})
        popup = SearchPopup(host_provider=lambda: hosts, on_select=lambda h: None)
        popup.start()
        done, out, saved = threading.Event(), {}, {}

        def on_ui(fn):
            def wrapped():
                try:
                    fn()
                except Exception as e:             # surfaced to the test thread
                    out["exc"] = repr(e)
                finally:
                    done.set()
            done.clear()
            popup.run_on_ui(wrapped)
            return done.wait(10)

        dlg = SettingsDialog(ui_host=popup, host_provider=lambda: hosts,
                             on_save=lambda v: saved.update(v) or None, version="9.9.9",
                             ssh_config_path=sb.config)
        dlg.prewarm()
        dlg.show("groups")
        time.sleep(0.8)

        def groups_ops():
            out["loaded"] = {g: list(h) for g, h in dlg._groups.items()}
            out["selected"] = dlg._selected_group()
            out["created"] = dlg._create_group("Archivio")
            out["dup"] = dlg._create_group("settlement")          # case-insensitive
            out["dup_err"] = dlg._var_error.get()
            out["empty"] = dlg._create_group("   ")
            dlg._add_hosts_to_group("Archivio", ["db-pe01", "app-server-tf01", "db-pe01"])
            out["archivio"] = list(dlg._groups["Archivio"])
            dlg._remove_hosts_from_group("Archivio", ["db-pe01"])
            out["archivio2"] = list(dlg._groups["Archivio"])
            out["renamed"] = dlg._rename_group_to("Finance", "Fin")
            out["rename_clash"] = dlg._rename_group_to("Fin", "Settlement")
            dlg._group_list.selection_clear(0, "end")
            dlg._group_list.selection_set(list(dlg._groups).index("Archivio"))
            dlg._move_group(-1)
            out["order"] = list(dlg._groups)
            dlg._remove_group("Fin")
            out["after_delete"] = list(dlg._groups)
            out["shown_hosts"] = dlg._group_hosts.size()
        on_ui(groups_ops)
        check("groups loaded in order", out["loaded"] == {"Settlement": ["app-server-tf01"],
                                                          "Finance": []}, str(out.get("loaded")))
        check("first group selected", out["selected"] == "Settlement")
        check("group created", out["created"] is True)
        check("duplicate name refused, case-insensitive",
              out["dup"] is False and "già" in out["dup_err"], str(out))
        check("empty name refused", out["empty"] is False)
        check("hosts added once", out["archivio"] == ["db-pe01", "app-server-tf01"],
              str(out.get("archivio")))
        check("host removed from the group", out["archivio2"] == ["app-server-tf01"])
        check("rename ok, rename onto an existing name refused",
              out["renamed"] is True and out["rename_clash"] is False)
        check("Su moves the group", out["order"] == ["Settlement", "Archivio", "Fin"],
              str(out.get("order")))
        check("group deleted", out["after_delete"] == ["Settlement", "Archivio"])
        check("no exception in the dialog thread", "exc" not in out, str(out.get("exc")))

        # host renamed / deleted in Host: favorites, groups, recents follow, on Salva only
        def host_changes():
            dlg._host_renamed("app-server-tf01", "app-server-tf02")
            dlg._host_forgotten("db-pe01")
            out["favs"] = list(dlg._favorites)
            out["groups"] = {g: list(h) for g, h in dlg._groups.items()}
            out["disk_groups"] = AppSettings.groups()
            values, error = dlg.collect()
            out["values"], out["error"] = values, error
        on_ui(host_changes)
        check("favorites follow rename and delete", out["favs"] == ["app-server-tf02"],
              str(out.get("favs")))
        check("groups follow rename and delete", out["groups"] == {
            "Settlement": ["app-server-tf02"], "Archivio": ["app-server-tf02"]}, str(out.get("groups")))
        check("nothing written before Salva", out["disk_groups"] == {
            "Settlement": ["app-server-tf01"], "Finance": []}, str(out.get("disk_groups")))
        v = out["values"]
        check("collect carries groups, terminal mode, reconnection",
              out["error"] is None and v["host_groups"] == out["groups"] and
              v["terminal_mode"] == "separate" and v["auto_reconnect"] == {"TEST": True, "PROD": False},
              str(v))
        check("collect adjusts recents for rename", v.get("recents") == ["app-server-tf02", "login_test"],
              str(v.get("recents")))

        # Sessioni
        def sessions():
            dlg._var_terminal.set("Per ambiente")
            dlg._reconnect_vars["PROD"].set(True)
            dlg._reconnect_vars["TEST"].set(False)
            out["values"], out["error"] = dlg.collect()
        on_ui(sessions)
        check("terminal mode and reconnection collected",
              out["values"]["terminal_mode"] == "tabs_env" and
              out["values"]["auto_reconnect"] == {"TEST": False, "PROD": True}, str(out["values"]))

        # Backup page: export validation and a real export
        out_file = sb.dir / "from_dialog.json"
        check("export needs something to export", "almeno" in (dlg._export_error([], "", "") or ""))
        check("credentials need matching passphrases",
              dlg._export_error(["credentials"], "", "") and
              dlg._export_error(["credentials"], "a", "b") and
              dlg._export_error(["credentials"], "a", "a") is None)

        def export():
            dlg._var_pass1.set("pp"), dlg._var_pass2.set("pp")
            out["exported"] = dlg._do_export(out_file, list(backup.SECTIONS), "pp")
            out["info"] = dlg._var_backup_info.get()
            out["pass_cleared"] = dlg._var_pass1.get() == "" and dlg._var_pass2.get() == ""
        on_ui(export)
        check("export from the dialog", out["exported"] and out_file.exists() and
              "Esportato" in out["info"] and out["pass_cleared"], str(out.get("info")))
        check("exported file is a backup with the saved state",
              backup.read_backup(out_file).preferences["host_groups"] ==
              {"Settlement": ["app-server-tf01"], "Finance": []})
        check("export is not blocked when the file path is bad", on_ui(lambda: out.update(
            bad=dlg._do_export(sb.dir / "no" / "dir" / "x" / ("a" * 400) / "b.json",
                               ["preferences"], ""))) and out["bad"] is False)

        # Import staged in the dialog, written by Salva only
        new_config = EXAMPLE_CONFIG.read_text(encoding="utf-8") + "\n# extra\nHost zzz-extra\n    HostName 10.9.9.9\n"
        imp = sb.dir / "imp.json"
        imp.write_text(json.dumps({
            "format": backup.FORMAT, "format_version": 1,
            "preferences": {"favorites": ["db-pe01"], "host_groups": {"Imported": ["db-pe01"]},
                            "terminal_mode": "tabs_all", "keepalive_interval": 333,
                            "auto_reconnect": {"TEST": True, "PROD": True},
                            "recents": ["login_prod"], "dark_theme": False},
            "ssh_config": new_config}), encoding="utf-8")
        plan = backup.plan_import(backup.read_backup(imp), ["preferences", "ssh_config"])
        before_disk = sb.prefs.read_text(encoding="utf-8")
        before_config = sb.config.read_text(encoding="utf-8")
        dlg.show()
        time.sleep(0.4)

        def stage():
            out["staged"] = dlg._stage_import(plan)
            out["fav"], out["grp"] = list(dlg._favorites), dict(dlg._groups)
            out["term"], out["ka"] = dlg._var_terminal.get(), dlg._var_keepalive.get()
            out["dirty"] = dlg._doc.dirty
            out["table"] = len(dlg._host_tree.get_children())
            out["disk_same"] = sb.prefs.read_text(encoding="utf-8") == before_disk
            out["config_same"] = sb.config.read_text(encoding="utf-8") == before_config
        on_ui(stage)
        check("import staged: preferences and config", out["staged"] == ["config SSH", "preferenze"],
              str(out.get("staged")))
        check("staged values are in the widgets", out["fav"] == ["db-pe01"] and
              out["grp"] == {"Imported": ["db-pe01"]} and out["term"] == "Finestra unica" and
              out["ka"] == "333", str(out))
        check("staged config is a pending edit of the working copy", out["dirty"] is True)
        check("nothing written by the import itself", out["disk_same"] and out["config_same"])
        check("no exception while staging", "exc" not in out, str(out.get("exc")))

        saved.clear()
        on_ui(dlg._save)
        check("Salva passes the imported preferences to on_save",
              saved.get("favorites") == ["db-pe01"] and saved.get("terminal_mode") == "tabs_all"
              and saved.get("host_groups") == {"Imported": ["db-pe01"]}
              and saved.get("keepalive_interval") == 333 and saved.get("recents") == ["login_prod"]
              and saved.get("auto_reconnect") == {"TEST": True, "PROD": True}, str(saved))
        check("Salva writes the imported config (with a backup)",
              sb.config.read_text(encoding="utf-8") == new_config and
              (sb.config.parent / "config.bak").read_text(encoding="utf-8") == before_config)

        # Annulla drops a staged import
        dlg.show()
        time.sleep(0.4)
        cfg_now = sb.config.read_text(encoding="utf-8")
        plan2 = backup.plan_import(backup.read_backup(imp), ["preferences"])
        plan2.preferences["host_groups"] = {"Scartato": []}

        def stage_then_cancel():
            dlg._stage_import(plan2)
            dlg._hide()
        on_ui(stage_then_cancel)
        dlg.show()
        time.sleep(0.4)
        on_ui(lambda: out.update(groups_after=dict(dlg._groups)))
        check("Annulla drops a staged import", "Scartato" not in out["groups_after"],
              str(out["groups_after"]))
        check("config untouched by a cancelled import", sb.config.read_text(encoding="utf-8") == cfg_now)
        on_ui(dlg._hide)
        popup.stop()


def main():
    import _gui as gui
    try:
        test_roundtrip_and_encryption()
        test_credentials_tampering()
        test_old_formats()
        test_versions()
        test_no_partial_import()
        test_merge_and_sanitizing()
        test_inventory_backup()
        test_inventory_merge_and_rollback()
        test_merge_styles_and_schemes()
        gui.run(test_dialog_groups_backup_import)
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
