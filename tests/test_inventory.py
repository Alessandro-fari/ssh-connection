#!/usr/bin/env python3
"""
Tests for the JSON host inventory (config/inventory.py, inventory_migrate.py)
and the indirection of SshConfigParser.

No windows (no Tk). Everything is written to a temporary folder; the user's
~/.ssh/config is never touched (with --real it is only READ, to prove the
migration of the real file is equivalent).

The equivalence tests run the real `ssh -G` (no network) on the old config and
on the one generated from the JSON.

Run:  py tests/test_inventory.py [--real]
"""

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config import inventory as inv
from ssh_connection.config import inventory_migrate as mig
from ssh_connection.config.inventory import (Inventory, InventoryDocument, InventoryError,
                                             validate_data)
from ssh_connection.ssh.ssh_config_editor import ConfigError, PortForward, SshConfigDocument
from ssh_connection.ssh.ssh_config_parser import SshConfigParser

EXAMPLE = project_root / "example_config" / "config"
TMP = Path(tempfile.mkdtemp(prefix="sshcm-inv-"))
PASSED, FAILED = [], []
SSH = mig._ssh_exe()


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


def example_inventory() -> Inventory:
    return mig.from_ssh_config(EXAMPLE.read_text(encoding="utf-8"))


def raises(fn, *needles):
    """The ConfigError fn raises (None if it does not) and whether its
    message holds every needle."""
    try:
        fn()
    except ConfigError as e:
        return e, all(n.lower() in str(e).lower() for n in needles)
    return None, False


def secure_file(path: Path) -> None:
    """ssh refuses an Include whose ACL is inherited from %TEMP% (CREATOR OWNER):
    give the file to the current user alone, like ~/.ssh files are."""
    import subprocess
    try:
        who = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{who}:F"],
                       capture_output=True, check=True)
    except Exception as e:
        print("   (could not tighten permissions:", e, ")")


def line_of(text: str, needle: str, nth: int = 1) -> int:
    n = 0
    for i, line in enumerate(text.splitlines(), 1):
        if needle in line:
            n += 1
            if n == nth:
                return i
    return -1


# ----------------------------------------------------------------------

def test_schema_and_validation():
    print("\n[1] Schema validation, messages with line and column")
    base = example_inventory()
    data = base.data
    check("the migrated example is a valid inventory", validate_data(data) is None)

    def broken(mutate):
        d = json.loads(json.dumps(data))
        mutate(d)
        return json.dumps(d, indent=2, ensure_ascii=False)

    cases = [
        ("not JSON", '{"format": ', ("json non valido",), None),
        ("empty file", "   \n", ("vuoto",), None),
        ("not an object", "[1, 2]", ("oggetto json",), None),
        ("other JSON", '{"a": 1}', ("format",), None),
        ("newer format", broken(lambda d: d.update(format_version=2)), ("più recente",),
         ('"format_version"', 1, 0)),
        ("unknown environment",
         broken(lambda d: d["environments"].update(STAGE={"hosts": []})), ("ambiente sconosciuto",),
         ('"STAGE"', 1, 0)),
        ("duplicate host name (any case)",
         broken(lambda d: d["environments"]["PROD"]["hosts"][0].update(name="APP-server-tf01")),
         ("già usato",), ('"APP-server-tf01"', 1, 0)),
        ("port out of range",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0].update(local_port=70000)),
         ("1 e 65535",), ("70000", 1, 0)),
        ("port as text",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0].update(local_port="2222")),
         ("numero intero",), ('"2222"', 1, 0)),
        ("same tunnel port twice on one jump",
         broken(lambda d: d["environments"]["TEST"]["hosts"][1].update(local_port=2222)),
         ("già il tunnel",), ("2222", 2, 0)),
        ("tunnel port taken by a jump forward",
         broken(lambda d: d["environments"]["TEST"]["jump"].update(forwards=[{"local_port": 2222}])),
         ("già inoltrata dal jump",), ("2222", 2, 0)),
        ("tunnel host without a jump host",
         broken(lambda d: d["environments"]["TEST"].pop("jump")), ("manca \"jump\"",), ('"TEST"', 1, 1)),
        ("jump host not called login",
         broken(lambda d: d["environments"]["TEST"]["jump"].update(name="bastion")),
         ("login",), ('"bastion"', 1, 0)),
        ("direct host without hostname",
         broken(lambda d: d["environments"]["TEST"]["hosts"].append({"name": "d1"})),
         ("hostname",), ('"d1"', 1, 1)),
        ("tunnel and hostname together",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0].update(hostname="h")),
         ("local_port", "hostname"), ('"app-server-tf01"', 1, 1)),
        ("HostName inside options",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0].update(options={"HostName": "x"})),
         ("hostname", "options"), ('"HostName"', 1, 0)),
        ("empty option list",
         broken(lambda d: d["ssh_options"].update(Foo=[])), ("lista è vuota",), ('"Foo"', 1, 0)),
        ("forward without local_port",
         broken(lambda d: d["rules"][0]["forwards"].append({"destination": "x"})),
         ("local_port",), ('"destination": "x"', 1, 1)),
        ("forward port twice in a host",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0]["forwards"].append(
             {"local_port": 8080})), ("due volte",), ('"local_port": 8080', 2, 0)),
        ("rule without match", broken(lambda d: d["rules"][0].pop("match")), ("match",), None),
        ("groups of the wrong type", broken(lambda d: d.update(groups=[1])), ("oggetto",),
         ('"groups"', 1, 0)),
        ("host name with a space",
         broken(lambda d: d["environments"]["TEST"]["hosts"][0].update(name="a b")),
         ("non valido",), ('"a b"', 1, 0)),
    ]
    for label, text, needles, anchor in cases:
        try:
            Inventory.from_text(text, Path("x.json"))
            err = None
        except InventoryError as e:
            err = e
        has_pos = label == "empty file" or bool(err and err.line)
        ok = err is not None and all(n in str(err).lower() for n in needles) and has_pos
        check(f"{label}: refused with a message{'' if label == 'empty file' else ' and a position'}",
              bool(ok), str(err) if err else "no error")
        if anchor and err and err.line:
            needle, nth, tol = anchor
            want = line_of(text, needle, nth)
            check(f"{label}: the line is the one of the problem", abs(err.line - want) <= tol,
                  f"line {err.line}, expected {want}: {err}")
    e = None
    try:
        Inventory.from_text('{\n  "format": "ssh-connection-manager",\n  "x": ,\n}', Path("f.json"))
    except InventoryError as ex:
        e = ex
    check("JSON syntax errors carry the parser's line and column",
          e is not None and e.line == 3 and e.column and "f.json" in str(e), str(e))


def test_roundtrip_and_extras():
    print("\n[2] Unknown keys survive, stable order, round trip")
    d = example_inventory().data
    d["x_note"] = {"owner": "team-a"}
    d["environments"]["TEST"]["x_env"] = 7
    d["environments"]["TEST"]["jump"]["x_jump"] = "j"
    h = d["environments"]["TEST"]["hosts"][0]
    h["owner"] = "mario"
    h["forwards"][0]["tag"] = "web"
    d["rules"][0]["x_rule"] = True
    d["environments"]["TEST"]["hosts"][1]["description"] = "àèì ✓ perché"
    shuffled = json.loads(json.dumps(d))
    shuffled["environments"]["TEST"]["hosts"][0] = dict(reversed(list(h.items())))
    path = TMP / "rt.json"
    path.write_text(json.dumps(shuffled), encoding="utf-8")
    doc = InventoryDocument.load(path)
    doc.dirty = True
    doc.save()
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    again = Inventory.from_text(text).data
    check("unknown keys are kept at every level",
          again["x_note"] == {"owner": "team-a"} and again["environments"]["TEST"]["x_env"] == 7
          and again["environments"]["TEST"]["jump"]["x_jump"] == "j"
          and again["environments"]["TEST"]["hosts"][0]["owner"] == "mario"
          and again["environments"]["TEST"]["hosts"][0]["forwards"][0]["tag"] == "web"
          and again["rules"][0]["x_rule"] is True)
    first = json.loads(text)
    check("the keys come out in the canonical order",
          list(first)[:3] == ["format", "format_version", "ssh_options"]
          and list(first["environments"]["TEST"]["hosts"][0])[:2] == ["name", "description"]
          and list(first["environments"]["TEST"]) == ["jump", "hosts", "x_env"])
    check("known keys of a host come before the unknown ones",
          list(first["environments"]["TEST"]["hosts"][0]).index("local_port")
          < list(first["environments"]["TEST"]["hosts"][0]).index("owner"))
    check("UTF-8 without BOM, LF, indent 2, newline at the end, characters kept",
          not raw.startswith(b"\xef\xbb\xbf") and b"\r" not in raw and text.endswith("}\n")
          and '\n  "format"' in text and "àèì ✓ perché" in text)
    check("writing what was read gives the same text (idempotent)",
          InventoryDocument.from_text(text).text() == text)
    check("the file is valid for the app after a round trip", Inventory.load(path) is not None)


def test_save_safety():
    print("\n[3] Saving: atomic, backup, never over a changed or unread file")
    path = TMP / "save" / "inv.json"
    doc = InventoryDocument(example_inventory().data, path)
    backup = doc.save()
    check("a new file is created (folders too), no backup yet", path.exists() and backup is None)
    first = path.read_bytes()
    doc = InventoryDocument.load(path)
    doc.add_host("TEST", "saved-01")
    backup = doc.save()
    check("the previous version is kept in .bak",
          backup == path.with_name("inv.json.bak") and backup.read_bytes() == first)
    check("the new file has the edit and no .tmp is left",
          b"saved-01" in path.read_bytes() and not list(path.parent.glob("*.tmp")))
    check("saving clears dirty", doc.dirty is False)

    doc = InventoryDocument.load(path)
    doc.add_host("TEST", "mine-01")
    other = path.read_bytes().replace(b"saved-01", b"theirs-01")
    path.write_bytes(other)
    err, ok = raises(doc.save, "modificato da un altro programma")
    check("refused when the file changed on disk after loading", ok and path.read_bytes() == other,
          str(err))

    fresh = InventoryDocument(example_inventory().data, path)
    err, ok = raises(fresh.save, "non lo sovrascrivo")
    check("a document that never read the existing file does not overwrite it",
          ok and path.read_bytes() == other, str(err))

    doc = InventoryDocument.load(path)
    path.unlink()
    err, ok = raises(doc.save, "sparito")
    check("a file that vanished after loading is not recreated silently", ok and not path.exists(),
          str(err))

    doc = InventoryDocument(example_inventory().data, TMP / "save" / "bad.json")
    doc.data["environments"]["TEST"]["hosts"][0]["local_port"] = 0
    err, ok = raises(doc.save, "1 e 65535")
    check("an invalid inventory is never written", ok and not (TMP / "save" / "bad.json").exists(),
          str(err))

    # BOM + CRLF + UTF-16 on input
    body = example_inventory().text()
    bom = TMP / "save" / "bom.json"
    bom.write_bytes(b"\xef\xbb\xbf" + body.replace("\n", "\r\n").encode("utf-8"))
    d = InventoryDocument.load(bom)
    check("a BOM and CRLF are tolerated on read", d.host("app-server-tf01") is not None)
    d.dirty = True
    d.save()
    raw = bom.read_bytes()
    check("...and written back as UTF-8 without BOM, LF",
          not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw)
    u16 = TMP / "save" / "u16.json"
    u16.write_bytes(body.encode("utf-16"))
    check("a UTF-16 file (Notepad 'Unicode') is read too",
          InventoryDocument.load(u16).host("web-server-te01") is not None)
    bad = TMP / "save" / "latin.json"
    bad.write_bytes(b'{"format": "\xe9"}')
    err, ok = raises(lambda: Inventory.load(bad), "utf-8")
    check("a file that is not UTF-8 is refused with a clear message", ok, str(err))
    err, ok = raises(lambda: Inventory.load(TMP / "nope.json"), "non esiste")
    check("a missing file is reported, not created", ok and not (TMP / "nope.json").exists(),
          str(err))


def test_activation_and_broken_json():
    print("\n[4] Active inventory: generated ssh config, broken JSON keeps the last good one")
    check("nothing is active on import", not inv.is_active())
    path, ssh = TMP / "act" / "inv.json", TMP / "act" / "gen" / "ssh_config"
    path.parent.mkdir(parents=True)
    path.write_text(example_inventory().text(), encoding="utf-8")
    try:
        inv.activate(path, ssh)
        check("activate() reads the JSON and generates the ssh config",
              inv.is_active() and inv.inventory_path() == path and ssh.exists()
              and "Host app-server-tf01" in ssh.read_text(encoding="utf-8")
              and inv.last_error() is None)
        check("ssh_config_path() is the generated file", inv.ssh_config_path() == ssh)
        good = ssh.read_bytes()
        mtime = ssh.stat().st_mtime_ns

        time.sleep(0.05)
        os.utime(path, None)                                  # touched, not changed
        check("a touched but identical JSON does not regenerate", inv.refresh() is False
              and ssh.stat().st_mtime_ns == mtime)

        doc = InventoryDocument.load(path)
        doc.add_host("TEST", "live-01")
        doc.save()
        check("a changed JSON regenerates the ssh config", inv.refresh() in (True, False)
              and "Host live-01" in ssh.read_text(encoding="utf-8"))
        good = ssh.read_bytes()

        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('"local_port": 2222', '"local_port": 2222,\n  "oops": ,'),
                        encoding="utf-8")
        check("a broken JSON never raises", inv.ssh_config_path() == ssh)
        err = inv.last_error()
        check("the error is remembered with line and column",
              err is not None and err.line and err.column and "riga" in str(err), str(err))
        check("the last good ssh config is kept", ssh.read_bytes() == good)
        check("the last good inventory is still served",
              inv.current() is not None and inv.current().host_lists()["TEST"][-1] == "live-01")
        check("parse_ssh_config still lists the hosts meanwhile",
              "live-01" in SshConfigParser.parse_ssh_config()["TEST"])

        path.write_text(text, encoding="utf-8")
        inv.refresh()
        check("fixing the file clears the error", inv.last_error() is None)

        semantic = text.replace('"local_port": 2222', '"local_port": 99999', 1)
        path.write_text(semantic, encoding="utf-8")
        inv.refresh()
        err = inv.last_error()
        check("a semantic error is located too and the config stays", err is not None
              and err.line == line_of(semantic, "99999") and ssh.read_bytes() == good, str(err))

        path.unlink()
        inv.refresh()
        check("a missing file is an error, not an exception, and the config stays",
              inv.last_error() is not None and "non esiste" in str(inv.last_error())
              and ssh.read_bytes() == good)
    finally:
        inv.deactivate()
    check("deactivate() turns it off", not inv.is_active())

    inv.set_configured_path(TMP / "cfg.json")
    check("configured_path(): the in-memory override", inv.configured_path() == TMP / "cfg.json")
    inv.set_configured_path(None)
    os.environ[inv.ENV_VAR] = str(TMP / "env.json")
    check("configured_path(): $SSHCM_INVENTORY", inv.configured_path() == TMP / "env.json")
    del os.environ[inv.ENV_VAR]
    check("configured_path(): default ~/.ssh_connection/ssh-connection.json",
          inv.configured_path() == Path.home() / ".ssh_connection" / "ssh-connection.json"
          and inv.default_ssh_config_path() == Path.home() / ".ssh_connection" / "ssh_config")


# ----------------------------------------------------------------------

def migrate_text(name, text, **kw):
    src = TMP / "cfg" / f"{name}.conf"
    src.parent.mkdir(exist_ok=True)
    src.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return mig.migrate(source=src, target=TMP / "cfg" / f"{name}.json", write=False, **kw)


HDR = {"TEST": "############\n#  TEST  #\n############\n", "PROD": "############\n#  PROD  #\n############\n"}


def test_equivalence():
    print("\n[5] Migration: the generated config resolves like the old one (real ssh -G)")
    if not Path(SSH).exists() and not shutil.which("ssh"):
        print("  --  ssh.exe not found: equivalence tests skipped")
        return
    r = mig.migrate(source=EXAMPLE, target=TMP / "ex.json", write=False)
    check("example_config/config: equivalent on every host", r.ok and not r.differences
          and r.hosts_checked >= 11 and not r.warnings, f"{r.message} {r.differences}")
    d = r.inventory.data
    check("tunnels are written once, on the host (no LocalForward duplicated on the jump)",
          d["environments"]["TEST"]["hosts"][0]["local_port"] == 2222
          and "forwards" not in d["environments"]["TEST"]["jump"])

    cases = {}
    cases["wildcards_before_hosts"] = (
        "Host *te*\n  LocalForward 1523 db:1523\n\n" + HDR["TEST"]
        + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 a-te01:22\n"
        + "Host a-te01\n  HostName localhost\n  Port 2222\n\nHost *\n  Ciphers aes128-ctr\n")
    cases["match_block"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 pm:22\n"
        + "Host pm\n  HostName localhost\n  Port 2222\n\n"
        "Match originalhost pm\n  User matchuser\n\nHost *\n  ServerAliveInterval 30\n")
    inc = TMP / "cfg" / "inc.conf"
    inc.parent.mkdir(exist_ok=True)
    inc.write_text("Host *\n  ServerAliveCountMax 9\n", encoding="utf-8")
    secure_file(inc)
    cases["include_and_preamble"] = (
        f"Include {inc.as_posix()}\nLogLevel ERROR\n\n" + HDR["TEST"]
        + "Host login_test\n  HostName 10.0.0.1\nHost h1\n  HostName 10.0.0.2\n  Port 22\n\n"
        "Host *\n  ServerAliveCountMax 3\n  LogLevel INFO\n")
    cases["per_host_options"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n  User jumper\n"
        "  LocalForward 2222 w1:22\n"
        "Host w1\n  HostName localhost\n  Port 2222\n  User deploy\n"
        "  IdentityFile ~/.ssh/k1\n  IdentityFile ~/.ssh/k2\n  ServerAliveInterval 5\n")
    cases["duplicate_same_section"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 d1:22\n"
        "Host d1\n  HostName localhost\n  Port 2222\n  LocalForward 8080 localhost:8080\n"
        "Host d1\n  HostName ignored\n  Port 9\n  LocalForward 9090 localhost:9090\n  User later\n")
    cases["duplicate_across_sections"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\nHost dx\n  HostName 1.1.1.1\n"
        + HDR["PROD"] + "Host login_prod\n  HostName 10.9.0.1\nHost dx\n  User other\n")
    cases["multi_name_line"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 m:22\n"
        "Host m1 m2\n  HostName localhost\n  Port 2222\n  User shared\n")
    cases["host_outside_sections"] = (
        "Host early\n  HostName 5.5.5.5\n  User early\n\n" + HDR["TEST"]
        + "Host login_test\n  HostName 10.0.0.1\nHost late\n  HostName 6.6.6.6\n")
    cases["bind_and_negation"] = (
        "Host *te* !web-*\n  LocalForward 1523 db:1523\n\n" + HDR["TEST"]
        + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 app-te:22\n"
        "  LocalForward 127.0.0.1:7000 other:7000\n"
        "Host app-te\n  HostName localhost\n  Port 2222\n  LocalForward 127.0.0.1:5000 dbhost:5000\n"
        "Host web-te\n  HostName 7.7.7.7\n")
    cases["no_hostname_and_two_star_blocks"] = (
        "Host *\n  Ciphers aes128-ctr\n\n" + HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n"
        "Host bare\n  User onlyuser\n\nHost *\n  MACs hmac-sha2-256\n")
    cases["crlf_and_bom"] = (
        b"\xef\xbb\xbf" + ("# TEST\r\nHost login_test\r\n  HostName 10.0.0.1\r\n"
                           "  LocalForward 2222 c1:22\r\nHost c1\r\n  HostName localhost\r\n"
                           "  Port 2222\r\n").encode("utf-8"))
    cases["two_jump_candidates"] = (
        HDR["TEST"] + "Host login_a\n  HostName 10.0.0.1\n  LocalForward 2222 x:22\n"
        "Host login_b\n  HostName 10.0.0.2\nHost x\n  HostName localhost\n  Port 2222\n")
    cases["localhost_host_without_tunnel"] = (
        HDR["TEST"] + "Host login_test\n  HostName 10.0.0.1\n  LocalForward 2222 t:22\n"
        "  LocalForward 2300 orphan:22\nHost t\n  HostName localhost\n  Port 2222\n"
        "Host lone\n  HostName localhost\n  Port 4444\n")
    for name, text in cases.items():
        r = migrate_text(name, text)
        check(f"{name}: equivalent", r.ok and not r.differences,
              f"{r.message} {r.differences[:4]} {r.warnings}")
        cases[name] = r

    r = cases["match_block"]
    check("Match goes to raw_ssh_config, verbatim, with a warning",
          "Match originalhost pm" in r.inventory.data["raw_ssh_config"]
          and any("Match" in w for w in r.warnings))
    r = cases["include_and_preamble"]
    check("directives before the first block stay first (raw_ssh_config_head)",
          "Include" in r.inventory.data["raw_ssh_config_head"]
          and r.inventory.to_ssh_config().index("Include") < r.inventory.to_ssh_config().index("Host "))
    r = cases["per_host_options"]
    w1 = r.inventory.data["environments"]["TEST"]["hosts"][0]
    check("per-host directives become options (repeated ones as a list)",
          w1["options"] == {"User": "deploy", "IdentityFile": ["~/.ssh/k1", "~/.ssh/k2"],
                            "ServerAliveInterval": 5}
          and r.inventory.data["environments"]["TEST"]["jump"]["options"] == {"User": "jumper"},
          str(w1))
    r = cases["duplicate_same_section"]
    d1 = r.inventory.data["environments"]["TEST"]["hosts"]
    check("a host named twice in a section is merged (first value wins, forwards add up)",
          len(d1) == 1 and d1[0]["local_port"] == 2222
          and [f["local_port"] for f in d1[0]["forwards"]] == [8080, 9090]
          and d1[0]["options"] == {"User": "later"} and any("più volte" in w for w in r.warnings),
          str(d1))
    r = cases["duplicate_across_sections"]
    check("the same host in two sections: the second block goes to raw, with a warning",
          "Host dx" in r.inventory.data["raw_ssh_config"]
          and r.inventory.host_lists()["PROD"] == ["login_prod"]
          and any("due sezioni" in w for w in r.warnings))
    r = cases["multi_name_line"]
    names = [h["name"] for h in r.inventory.data["environments"]["TEST"]["hosts"]]
    check("a 'Host a b' line becomes one host per name; only the first owns the tunnel "
          "(the other stays direct on localhost:port, which is what ssh did)",
          names == ["m1", "m2"] and r.inventory.data["environments"]["TEST"]["hosts"][0]["options"]
          == r.inventory.data["environments"]["TEST"]["hosts"][1]["options"]
          and r.inventory.data["environments"]["TEST"]["hosts"][0]["local_port"] == 2222
          and r.inventory.data["environments"]["TEST"]["hosts"][1]["hostname"] == "localhost"
          and r.inventory.data["environments"]["TEST"]["hosts"][1]["port"] == 2222
          and any("più nomi" in w for w in r.warnings), str(names))
    r = cases["host_outside_sections"]
    check("a host before the first section is kept verbatim and is not in the menu",
          "Host early" in r.inventory.data["raw_ssh_config"]
          and "early" not in r.inventory.host_lists()["TEST"])
    r = cases["bind_and_negation"]
    app = r.inventory.data["environments"]["TEST"]["hosts"][0]
    check("a bind address is kept, a '!negation' rule is a rule",
          app["forwards"][0].get("bind") == "127.0.0.1"
          and r.inventory.data["rules"][0]["match"] == "*te* !web-*"
          and r.inventory.data["environments"]["TEST"]["jump"]["forwards"][0]["bind"] == "127.0.0.1")
    r = cases["no_hostname_and_two_star_blocks"]
    check("no HostName: the name is used; two 'Host *' blocks are merged",
          r.inventory.data["environments"]["TEST"]["hosts"][0]["hostname"] == "bare"
          and r.inventory.data["ssh_options"] == {"Ciphers": "aes128-ctr", "MACs": "hmac-sha2-256"})
    r = cases["two_jump_candidates"]
    check("only the first login* of a section is the jump host (the other is a host)",
          r.inventory.jump_host("TEST") == "login_a"
          and [h["name"] for h in r.inventory.data["environments"]["TEST"]["hosts"]]
          == ["login_b", "x"])
    r = cases["localhost_host_without_tunnel"]
    th = {h["name"]: h for h in r.inventory.data["environments"]["TEST"]["hosts"]}
    check("localhost without a matching jump forward stays a direct host; unmatched jump "
          "forwards stay on the jump host",
          th["lone"]["hostname"] == "localhost" and th["lone"]["port"] == 4444
          and th["t"]["local_port"] == 2222
          and r.inventory.data["environments"]["TEST"]["jump"]["forwards"][0]["local_port"] == 2300)

    # the check itself detects a difference
    gen = TMP / "cfg" / "wrong.conf"
    gen.write_text(example_inventory().to_ssh_config().replace("Port 2222", "Port 2299"),
                   encoding="utf-8")
    diffs = mig.verify_equivalence(EXAMPLE, gen, ["app-server-tf01", "login_test"])
    check("verify_equivalence reports a difference", any("port" in d and "2299" in d for d in diffs),
          str(diffs))
    broken = TMP / "cfg" / "broken.conf"
    broken.write_text("Host x\n  Bogus 1\n  Port notanumber\n", encoding="utf-8")
    diffs = mig.verify_equivalence(broken, gen, ["x"])
    check("an original ssh cannot read is reported, not 'proved'",
          diffs and "originale" in diffs[0], str(diffs))

    # migrate: refuses and writes
    r = mig.migrate(source=TMP / "cfg" / "missing.conf", target=TMP / "m.json")
    check("migrate: missing source -> not ok, nothing written", not r.ok and not (TMP / "m.json").exists())
    out = TMP / "mig" / "ssh-connection.json"
    r = mig.migrate(source=EXAMPLE, target=out, preferences={"dark_theme": True},
                    groups={"Settlement": ["app-server-tf01"]})
    check("migrate writes the JSON only after the proof", r.ok and out.exists()
          and r.json_path == out and r.hosts_checked >= 11)
    saved = Inventory.load(out).data
    check("preferences and groups go into the file as given",
          saved["preferences"] == {"dark_theme": True}
          and saved["groups"] == {"Settlement": ["app-server-tf01"]})
    before = out.read_bytes()
    r = mig.migrate(source=EXAMPLE, target=out)
    check("migrate never overwrites an existing JSON", not r.ok and out.read_bytes() == before)
    real_verify = mig.verify_equivalence
    mig.verify_equivalence = lambda *a, **k: ["h: port: 1 → 2"]
    try:
        out2 = TMP / "mig" / "refused.json"
        r = mig.migrate(source=EXAMPLE, target=out2)
    finally:
        mig.verify_equivalence = real_verify
    check("migrate refuses when the proof finds differences", not r.ok and r.differences
          and not out2.exists())
    check("migration is reachable from config.inventory",
          inv.migrate is mig.migrate and inv.from_ssh_config is mig.from_ssh_config
          and inv.verify_equivalence is mig.verify_equivalence)


def test_generated_text_is_unambiguous():
    print("\n[5b] The generated ssh config cannot be misread by the text parsers")
    d = example_inventory().data
    d["environments"]["PROD"]["hosts"][0]["description"] = "Latest build, not TEST, see Test cluster"
    d["environments"]["TEST"]["hosts"][1]["description"] = "Production mirror (PROD copy)"
    text = Inventory(d).to_ssh_config(label=r"C:\prod\test\ssh-connection.json")
    doc = SshConfigDocument(text)
    sections = {h.name: h.env for h in doc.hosts()}
    check("a description naming the other environment does not move a host to it",
          sections["app-server-pf01"] == "PROD" and sections["web-server-pe01"] == "PROD"
          and sections["web-server-te01"] == "TEST" and sections["app-server-tf01"] == "TEST",
          str(sections))
    path = TMP / "amb.conf"
    path.write_text(text, encoding="utf-8")
    parsed = SshConfigParser.parse_ssh_config(path)
    check("SshConfigParser reads the same sections from the generated file",
          set(parsed["TEST"]) == {"login_test", "app-server-tf01", "web-server-te01"}
          and set(parsed["PROD"]) == {"login_prod", "app-server-pf01", "web-server-pe01"},
          str(parsed))
    check("the header names the source and says not to edit", text.startswith("# GENERATO da")
          and "non modificare" in text.splitlines()[0])
    check("the words are defanged, not removed", "Latest build" in text.replace("\u200b", "")
          and "Latest" not in text)


def test_document_parity():
    print("\n[6] InventoryDocument does what SshConfigDocument does (same operations)")
    src = TMP / "parity.conf"
    src.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    old = SshConfigDocument.load(src)
    new = InventoryDocument(mig.from_ssh_config(old.text()).data)

    def view(doc):
        return [(h.name, h.env, h.description, h.is_jump, h.via_jump, h.hostname, h.port,
                 h.dest, h.dest_port, h.kind) for h in doc.hosts()]

    def fwd(doc, name):
        return [(f.local_port, f.dest, f.dest_port, f.description, f.bind, f.origin)
                for f in doc.forwards(name)]

    def both(label, fn):
        """Run fn(doc) on both: same result / same error message."""
        res = []
        for doc in (old, new):
            try:
                res.append(("ok", fn(doc)))
            except ConfigError as e:
                res.append(("err", str(e)))
        same = res[0][0] == res[1][0] and (res[0][0] == "err" and res[0][1] == res[1][1]
                                           or res[0][0] == "ok")
        check(f"{label}: same outcome", same, f"{res[0]} | {res[1]}")
        return res

    check("hosts() agree at the start", view(old) == view(new), f"{view(old)}\n{view(new)}")
    mismatch = [h.name for h in old.hosts() if not h.is_jump and fwd(old, h.name) != fwd(new, h.name)]
    check("forwards() agree for every host (a jump host's tunnels live on the hosts here)",
          not mismatch, str([(n, fwd(old, n), fwd(new, n)) for n in mismatch]))
    check("forwards() of a jump host: only the extra ones, none here",
          fwd(new, "login_test") == [] and len(fwd(old, "login_test")) == 2)
    check("next_free_port agrees", all(old.next_free_port(e) == new.next_free_port(e)
                                       for e in ("TEST", "PROD")))
    check("jump_host agrees", all(old.jump_host(e) == new.jump_host(e) for e in ("TEST", "PROD")))
    both("add a tunnel host", lambda d: d.add_host("TEST", "new-01", dest="new-server",
                                                    dest_port=2200, description="Nuovo host"))
    check("... hosts() agree", view(old) == view(new), f"{view(old)}\n{view(new)}")
    both("add a PROD host with defaults", lambda d: d.add_host("PROD", "new-pf02"))
    both("add a host on a chosen port", lambda d: d.add_host("TEST", "chosen", local_port=2300))
    check("... hosts() agree again", view(old) == view(new))
    both("duplicate name", lambda d: d.add_host("TEST", "NEW-01"))
    both("invalid name", lambda d: d.add_host("TEST", "bad name"))
    both("invalid environment", lambda d: d.add_host("STAGE", "x1"))
    both("port out of range", lambda d: d.add_host("TEST", "x2", local_port=70000))
    both("local port taken", lambda d: d.add_host("TEST", "x3", local_port=2222))
    both("invalid destination", lambda d: d.add_host("TEST", "x4", dest="bad dest!"))
    both("rename + retarget a tunnel host", lambda d: d.update_host(
        "new-01", new_name="new-01b", dest="other", dest_port=22, local_port=2400,
        description="Altro"))
    both("edit a description only", lambda d: d.update_host("app-server-tf01",
                                                            description="Descrizione nuova"))
    both("rename the jump host (refused)", lambda d: d.update_host("login_test", new_name="login_x"))
    both("unknown host", lambda d: d.update_host("nope", description="x"))
    both("change the jump address", lambda d: d.set_jump_hostname("TEST", "10.1.1.1"))
    both("set_jump_hostname without a jump host", lambda d: d.set_jump_hostname("STAGE", "10.1.1.1"))
    check("... hosts() agree after the edits", view(old) == view(new), f"{view(old)}\n{view(new)}")
    check("... next_free_port agrees", all(old.next_free_port(e) == new.next_free_port(e)
                                          for e in ("TEST", "PROD")))

    def edit_forwards(doc):
        cur = doc.forwards("app-server-tf01")
        cur[0].description = "Applicazione"
        cur[1].dest_port = 9091
        cur.append(PortForward(5000, "localhost", None, "nuova"))
        doc.set_forwards("app-server-tf01", cur)
        return fwd(doc, "app-server-tf01")
    res = both("set_forwards: edit, change, add", edit_forwards)
    check("... same forwards afterwards", res[0][1] == res[1][1], f"{res[0][1]} | {res[1][1]}")
    both("set_forwards: remove all", lambda d: d.set_forwards("web-server-te01", []))
    check("... forwards agree", fwd(old, "web-server-te01") == fwd(new, "web-server-te01") == [])

    def checked(doc, name, env, port, cur=None, desc=""):
        out, warns = doc.check_forwards(name, env, [PortForward(port, "localhost", None, desc)],
                                        current=cur)
        return [(f.local_port, f.dest, f.dest_port) for f in out], warns
    both("forward on a jump tunnel port", lambda d: checked(d, "app-server-tf01", "TEST", 2222,
                                                            "app-server-tf01"))
    both("forward on a port a matching wildcard rule already forwards",
         lambda d: checked(d, "app-server-tf01", "TEST", 1524, "app-server-tf01"))
    res = both("forward on a port another host uses (warning)",
               lambda d: checked(d, "web-server-te01", "TEST", 8080, "web-server-te01"))
    check("... it is a warning, the same on both", res[0][1][1] == res[1][1][1] and res[0][1][1],
          str(res))
    both("same port twice", lambda d: d.check_forwards(
        "web-server-te01", "TEST", [PortForward(7001), PortForward(7001)], current="web-server-te01"))
    both("set_forwards on the jump host (refused)",
         lambda d: d.set_forwards("login_test", [PortForward(7002)]))
    both("delete a host", lambda d: d.delete_host("new-pf02"))
    both("delete the jump host (refused)", lambda d: d.delete_host("login_prod"))
    both("delete an unknown host", lambda d: d.delete_host("ghost"))
    check("... hosts() agree at the end", view(old) == view(new), f"{view(old)}\n{view(new)}")

    # The strongest check: after the same edits, ssh resolves every host alike.
    if Path(SSH).exists() or shutil.which("ssh"):
        edited = TMP / "parity_edited.conf"
        edited.write_text(old.text(), encoding="utf-8")
        generated = TMP / "parity_generated.conf"
        generated.write_text(new.to_ssh_config("parity.json"), encoding="utf-8")
        hosts = list(dict.fromkeys(mig.probe_hosts(new) + [h.name for h in old.hosts()]))
        diffs = mig.verify_equivalence(edited, generated, hosts)
        check("after the same edits ssh -G resolves every host identically on both",
              not diffs, str(diffs[:5]))

    # snapshot / restore, lines, dirty
    doc = InventoryDocument(example_inventory().data)
    snap = doc.snapshot()
    doc.add_host("TEST", "tmp-01")
    doc.set_forwards("tmp-01", [PortForward(6000)])
    doc.restore(snap)
    check("snapshot()/restore() undo everything (host and ports: all or nothing)",
          doc.host("tmp-01") is None and doc.dirty is False and not doc.forwards("tmp-01"))
    try:
        doc.lines
        raised = False
    except AttributeError as e:
        raised = "snapshot" in str(e)
    check("`lines` raises on purpose, pointing to snapshot()/restore()", raised)
    check("dirty is set by an edit", (doc.add_host("TEST", "dirty-01"), doc.dirty)[1] is True)

    # groups follow renames and deletions
    doc = InventoryDocument(example_inventory().data)
    doc.data["groups"] = {"G": ["app-server-tf01", "web-server-te01"], "H": ["web-server-te01"]}
    doc.update_host("web-server-te01", new_name="web-renamed")
    doc.delete_host("app-server-tf01")
    check("renaming / deleting a host also updates the groups",
          doc.data["groups"] == {"G": ["web-renamed"], "H": ["web-renamed"]}, str(doc.data["groups"]))

    # a description may name TEST/PROD (the generator defangs comments)
    doc = InventoryDocument(example_inventory().data)
    check("a PROD description may mention TEST here",
          doc.update_host("app-server-pf01", description="vedi TEST").description == "vedi TEST")

    # direct hosts and the jump host through the same API
    doc = InventoryDocument(example_inventory().data)
    doc.data["environments"]["TEST"]["hosts"].append({"name": "direct1", "hostname": "10.2.2.2",
                                                      "port": 2200})
    entry = doc.host("direct1")
    check("a direct host: kind, hostname, port", entry.kind == "direct" and entry.hostname == "10.2.2.2"
          and entry.port == 2200 and entry.dest == "10.2.2.2" and entry.dest_port == 2200)
    doc.update_host("direct1", hostname="10.3.3.3", port=2201, description="Diretto")
    entry = doc.host("direct1")
    check("a direct host can be edited", (entry.hostname, entry.port, entry.description)
          == ("10.3.3.3", 2201, "Diretto"))
    check("the jump entry", doc.host("login_test").kind == "jump"
          and doc.host("login_test").hostname == "10.180.22.100")


def test_indirection_and_queries():
    print("\n[7] SshConfigParser indirection, endpoints and queries")
    real_path = Path.home() / ".ssh" / "config"
    check("not active: get_config_path is ~/.ssh/config, as before",
          SshConfigParser.get_config_path() == real_path)
    check("not active: an explicit path parses that text",
          "app-server-tf01" in SshConfigParser.parse_ssh_config(EXAMPLE)["TEST"])

    path, ssh = TMP / "ind" / "inv.json", TMP / "ind" / "ssh_config"
    path.parent.mkdir()
    path.write_text(example_inventory().text(), encoding="utf-8")
    try:
        inv.activate(path, ssh)
        check("active: get_config_path is the generated file", SshConfigParser.get_config_path() == ssh)
        sections = SshConfigParser.parse_ssh_config()
        check("active: parse_ssh_config() builds the sections from the inventory, jump host first",
              sections == {"TEST": ["login_test", "app-server-tf01", "web-server-te01"],
                           "PROD": ["login_prod", "app-server-pf01", "web-server-pe01"]},
              str(sections))
        check("active: an explicit path still parses that text",
              SshConfigParser.parse_ssh_config(EXAMPLE) == sections)
        doc = InventoryDocument.load(path)
        doc.add_host("TEST", "aaa-first")
        doc.save()
        check("active: a new host in the JSON shows up (alphabetical after the jump host)",
              SshConfigParser.parse_ssh_config()["TEST"][:3] == ["login_test", "aaa-first",
                                                                 "app-server-tf01"])
        names = [h.name for h in SshConfigDocument.load(ssh).hosts()]
        check("the generated file is itself readable by the old model", "aaa-first" in names)
    finally:
        inv.deactivate()
    check("deactivated again: back to ~/.ssh/config", SshConfigParser.get_config_path() == real_path)

    # endpoint / jump_of / env_of / forwards_of vs what the app computes today
    from ssh_connection.ssh.ssh_launcher import SshLauncher
    i = example_inventory()
    real = (SshConfigParser.get_config_path, SshConfigParser.parse_ssh_config)
    real_parse = SshConfigParser.parse_ssh_config
    SshConfigParser.get_config_path = staticmethod(lambda: EXAMPLE)
    SshConfigParser.parse_ssh_config = staticmethod(
        lambda config_path=None: real_parse(config_path or EXAMPLE))
    try:
        names = [n for hosts in i.host_lists().values() for n in hosts] + ["unknown-host"]
        check("endpoint(): same as SshLauncher._host_endpoint for every host",
              all(i.endpoint(n) == SshLauncher._host_endpoint(n) for n in names),
              str([(n, i.endpoint(n), SshLauncher._host_endpoint(n)) for n in names
                   if i.endpoint(n) != SshLauncher._host_endpoint(n)]))
        check("jump_of(): same as SshLauncher._required_jump_host for every host",
              all(i.jump_of(n) == SshLauncher._required_jump_host(n) for n in names),
              str([(n, i.jump_of(n), SshLauncher._required_jump_host(n)) for n in names
                   if i.jump_of(n) != SshLauncher._required_jump_host(n)]))
        check("env_of(): same as SshLauncher.environment_of for every host",
              all(i.env_of(n) == SshLauncher.environment_of(n) for n in names))
    finally:
        SshConfigParser.get_config_path, SshConfigParser.parse_ssh_config = real
    direct = Inventory({**i.data, "environments": {"TEST": {
        "jump": i.data["environments"]["TEST"]["jump"],
        "hosts": [{"name": "d1", "hostname": "10.1.1.1", "port": 22},
                  {"name": "d2", "hostname": "10.1.1.2"}]}}})
    check("endpoint() of a direct host: the pair when both exist, None without Port",
          direct.endpoint("d1") == ("10.1.1.1", 22) and direct.endpoint("d2") is None
          and direct.endpoint("login_test") is None)

    if Path(SSH).exists() or shutil.which("ssh"):
        ok, detail = True, []
        for n in [n for hosts in i.host_lists().values() for n in hosts]:
            resolved, _ = mig._ssh_g(SSH, EXAMPLE, n)
            truth = sorted(v.split(" ", 1)[0].rpartition(":")[2] + " "
                           + v.split(" ", 1)[1].replace("[", "").replace("]", "")
                           for v in resolved.get("localforward", []))
            model = sorted(f"{f.local_port} {f.dest}:{f.dest_port}" for f in i.forwards_of(n))
            if truth != model:
                ok = False
                detail.append((n, truth, model))
        check("forwards_of() lists the LocalForwards ssh -G resolves, host by host", ok, str(detail))

    # the ports a host gets from a wildcard rule (e.g. DB 1523) are listed apart
    # from its own, with the rule they come from: the host form / table show them
    d2 = InventoryDocument(i.data)
    for n in [n for hosts in d2.host_lists().values() for n in hosts]:
        own = {f.local_port for f in d2.forwards(n)}
        inh = d2.inherited_forwards(n)
        want = {f["local_port"] for r in d2._rules_for(n) for f in r.get("forwards", [])}
        if not (own.isdisjoint({x.forward.local_port for x in inh})
                and {x.forward.local_port for x in inh} == want
                and all(x.source for x in inh)):
            check("inherited_forwards() = ports of the matching rules, not the host's own", False, n)
            break
    else:
        check("inherited_forwards() = ports of the matching rules, not the host's own", True)

    # rules are editable on their own (JSON-only users have no config to edit by hand)
    from ssh_connection.ssh.ssh_config_editor import PortForward
    d3 = InventoryDocument(json.loads(json.dumps(i.data)))
    m = d3.data["rules"][0]["match"]
    before = d3.rule_forwards(m)
    d3.set_rule_forwards(m, "TEST", before + [PortForward(1599, "dbx", 1523, "extra")])
    check("rule: a port is added with its description and the document is dirty",
          [f.local_port for f in d3.rule_forwards(m)][-1] == 1599 and d3.dirty
          and d3.rule_forwards(m)[-1].description == "extra")
    d3.set_rule_forwards(m, "TEST", before)
    check("rule: removing it restores the rule", d3.data == i.data)
    try:
        d3.set_rule_forwards(m, "TEST", before + [PortForward(before[0].local_port, "x", 1)])
        check("rule: a port twice is refused", False)
    except ConfigError:
        check("rule: a port twice is refused", True)
    d3.set_rule_forwards("*zz*", "TEST", [PortForward(1700, "dbx", 1700)], "nuova")
    check("rule: an unknown pattern creates the rule (JSON only)",
          d3.data["rules"][-1] == {"match": "*zz*", "description": "nuova", "forwards": [
              {"local_port": 1700, "destination": "dbx", "destination_port": 1700}]})
    d3.validate()


def test_real_config():
    print("\n[8] The real ~/.ssh/config (read only)")
    real = Path.home() / ".ssh" / "config"
    if not real.exists():
        print("  --  no ~/.ssh/config: skipped")
        return
    before = real.read_bytes()
    r = mig.migrate(source=real, target=TMP / "real.json", write=False)
    check(f"real config: equivalent on {r.hosts_checked} hosts "
          f"({len(r.warnings)} warnings)", r.ok and not r.differences, f"{r.message} {r.differences[:5]}")
    check("the real config was not touched", real.read_bytes() == before)


def main():
    real_cfg = "--real" in sys.argv
    try:
        test_schema_and_validation()
        test_roundtrip_and_extras()
        test_save_safety()
        test_activation_and_broken_json()
        test_equivalence()
        test_generated_text_is_unambiguous()
        test_document_parity()
        test_indirection_and_queries()
        if real_cfg:
            test_real_config()
        else:
            print("\n[8] real ~/.ssh/config: skipped (py tests/test_inventory.py --real)")
    finally:
        inv.deactivate()
        inv.set_configured_path(None)
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
