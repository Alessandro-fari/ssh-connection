#!/usr/bin/env python3
"""
Tests for editing the configuration from the settings dialog:
- SshConfigDocument (~/.ssh/config): hosts model, add / edit / delete a
  host behind the jump host, jump host address, validation, untouched
  lines, CRLF / tabs / BOM kept, backup and "changed on disk" refusal;
- the extra forwarded ports of a host (LocalForward in its own block):
  list, add / edit / remove, conflicts (error) and shared ports (warning);
- ConfigLoader.save_maven_credentials (settings.xml): only the text of the
  first <server>'s username / password changes;
- the settings dialog: host edits and credentials are written on Salva
  only, Annulla discards them.

Everything works on temporary files: the real ~/.ssh/config and
~/.m2/settings.xml are never touched.

Run:  py tests/test_config_editor.py
"""

import difflib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config.app_settings import AppSettings
from ssh_connection.config.config_loader import _MAVEN_TEMPLATE, ConfigLoader
from ssh_connection.ssh.ssh_config_editor import ConfigError, PortForward, SshConfigDocument
from ssh_connection.ssh.ssh_config_parser import SshConfigParser

TMP = Path(tempfile.mkdtemp(prefix="sshcm-edit-"))
WIN_SSH = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")

# Shaped like the real config: wildcard DB tunnels, tabs, comments, notes
# inside blocks, blank lines with a tab, a duplicated host.
SAMPLE = """# common
Host *
    ServerAliveInterval 60
\t
# DB - Test - Finance
Host *it1tf*
LocalForward 1524 fdb02x:1524

############################################
#                TEST                      #
############################################

Host login_test
    HostName 10.180.22.2
    LocalForward 2222 stlit1tf01:22
\tLocalForward 2223 gwit1te01:22



# Settlement - Finance - Test
Host stlit1tf01
    HostName localhost
    Port 2222
\tLocalForward 3050 localhost:3050
\t# HSM
\tLocalForward 9868 hsmgwloc:9868

# GW 01 - Ent - Test
Host gwit1te01
    HostName localhost
    Port 2223
\t# note at the end of the block

Host direct1
    HostName 10.1.2.3

############################################
#                PROD                      #
############################################

Host login_prod
    HostName 10.101.22.12
    LocalForward 3222 stlit1pf01:22
    LocalForward 3223 dup1pe01:22
    LocalForward 3224 dup1pe01:22

Host stlit1pf01
    HostName localhost
    Port 3222

Host dup1pe01
    HostName localhost
    Port 3223

Host dup1pe01
    HostName localhost
    Port 3224
"""

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    print(f"  {'OK' if condition else 'FAIL'}  {name}  {'' if condition else detail}")


def raises(fn, needle=""):
    try:
        fn()
    except ConfigError as e:
        return needle.lower() in str(e).lower()
    return False


def is_subsequence(small, big):
    it = iter(big)
    return all(line in it for line in small)


def ssh_g(config: Path, host: str) -> dict:
    out = subprocess.run([str(WIN_SSH), "-G", "-F", str(config), host],
                         capture_output=True, text=True).stdout
    values = {}
    for line in out.splitlines():
        k, _, v = line.partition(" ")
        values.setdefault(k, []).append(v)
    return values


def test_model():
    print("\n[1] Hosts model")
    doc = SshConfigDocument(SAMPLE)
    check("unchanged text round-trips", doc.text() == SAMPLE)
    hosts = {h.name: h for h in doc.hosts()}
    check("wildcards and the global block are not hosts",
          not any("*" in n for n in hosts), str(list(hosts)))
    check("jump hosts", doc.jump_host("TEST") == "login_test" and doc.jump_host("PROD") == "login_prod")
    h = hosts["stlit1tf01"]
    check("tunnel host: destination, ports, description",
          (h.kind, h.env, h.dest, h.dest_port, h.port, h.description)
          == ("tunnel", "TEST", "stlit1tf01", 22, 2222, "Settlement - Finance - Test"), str(h))
    check("direct host", hosts["direct1"].kind == "direct" and hosts["direct1"].hostname == "10.1.2.3")
    check("jump host kind", hosts["login_prod"].kind == "jump" and hosts["login_prod"].env == "PROD")
    check("duplicated host flagged, not editable",
          hosts["dup1pe01"].duplicate and not hosts["dup1pe01"].editable)
    check("next free port after the jump host's tunnels (skips ports used anywhere)",
          doc.next_free_port("TEST") == 2224 and doc.next_free_port("PROD") == 3225,
          f"{doc.next_free_port('TEST')} {doc.next_free_port('PROD')}")


def test_add_edit_delete():
    print("\n[2] Add / edit / delete")
    doc = SshConfigDocument(SAMPLE)
    original = SAMPLE.splitlines()
    doc.add_host("TEST", "newit1te01", description="Nuovo - Ent - Test")
    lines = doc.lines
    check("add keeps every original line, in order", is_subsequence(original, lines))
    check("tunnel appended to the jump host with its indentation",
          "\tLocalForward 2224 newit1te01:22" in lines, "\n".join(lines[12:18]))
    i = lines.index("Host newit1te01")
    check("host block at the end of the TEST section, before the PROD header",
          lines[i - 1] == "# Nuovo - Ent - Test" and lines[i + 1:i + 3] ==
          ["    HostName localhost", "    Port 2224"] and lines[i + 3] == ""
          and lines[i + 4].startswith("####"), "\n".join(lines[i - 2:i + 6]))
    check("new host is in TEST for the parser",
          "newit1te01" in SshConfigParser.parse_ssh_config(_write(doc, "added"))["TEST"])
    check("added host reads back as a tunnel host",
          doc.host("newit1te01").kind == "tunnel" and doc.host("newit1te01").port == 2224)

    check("duplicate name refused", raises(lambda: doc.add_host("TEST", "STLIT1TF01"), "esiste già"))
    check("name with spaces refused", raises(lambda: doc.add_host("TEST", "a b"), "non valido"))
    check("wildcard refused", raises(lambda: doc.add_host("TEST", "a*"), "non valido"))
    check("used local port refused (also the wildcard DB tunnel)",
          raises(lambda: doc.add_host("TEST", "x1", local_port=1524), "*it1tf*"))
    check("description naming the other environment refused (would switch section)",
          raises(lambda: doc.add_host("TEST", "x2", description="copia di prod"), "PROD"))

    doc.update_host("gwit1te01", new_name="gwit1te09", dest_port=2022, local_port=2230,
                    description="GW 09")
    lines = doc.lines
    check("edit rewrites the jump host tunnel", "\tLocalForward 2230 gwit1te01:2022" in lines,
          str([l for l in lines if "2230" in l]))
    check("edit renames, moves the port and the description",
          "Host gwit1te09" in lines and "    Port 2230" in lines and "# GW 09" in lines
          and "# GW 01 - Ent - Test" not in lines)
    check("note inside the block kept", "\t# note at the end of the block" in lines)
    doc.update_host("direct1", hostname="10.9.9.9", port=2200)
    check("direct host: HostName changed, Port added",
          doc.host("direct1").hostname == "10.9.9.9" and doc.host("direct1").port == 2200)
    check("jump host cannot be renamed",
          raises(lambda: doc.update_host("login_test", new_name="login_x"), "jump host"))
    check("duplicated host cannot be edited",
          raises(lambda: doc.update_host("dup1pe01", dest="x"), "più volte"))

    before = list(doc.lines)
    doc.delete_host("stlit1tf01")
    lines = doc.lines
    check("delete removes the block, its description and its tunnel",
          "Host stlit1tf01" not in lines and "# Settlement - Finance - Test" not in lines
          and "    LocalForward 2222 stlit1tf01:22" not in lines
          and "\tLocalForward 9868 hsmgwloc:9868" not in lines)
    diff = list(difflib.ndiff(before, lines))
    removed = [d[2:] for d in diff if d.startswith("- ")]
    added = [d for d in diff if d.startswith("+ ")]
    check("delete leaves the rest alone (only the block, its tunnel and one blank line)",
          not added and sorted(removed) == sorted([
              "# Settlement - Finance - Test", "Host stlit1tf01", "    HostName localhost",
              "    Port 2222", "	LocalForward 3050 localhost:3050", "	# HSM",
              "	LocalForward 9868 hsmgwloc:9868", "    LocalForward 2222 stlit1tf01:22", ""]),
          str(removed))
    check("jump host cannot be deleted", raises(lambda: doc.delete_host("login_test"), "jump"))

    doc.set_jump_hostname("PROD", "10.0.0.9")
    check("jump host address", doc.host("login_prod").hostname == "10.0.0.9")

    if WIN_SSH.exists():
        cfg = _write(doc, "edited")
        g = ssh_g(cfg, "newit1te01")
        check("ssh -G: new host goes through the tunnel port",
              g.get("hostname") == ["localhost"] and g.get("port") == ["2224"], str(g.get("port")))
        g = ssh_g(cfg, "login_test")
        check("ssh -G: jump host has the new tunnels",
              "2224 [newit1te01]:22" in g.get("localforward", [])
              and "2230 [gwit1te01]:2022" in g.get("localforward", []),
              str(g.get("localforward")))
    else:
        print("  (skipped ssh -G checks: Windows OpenSSH not found)")


def test_forwards():
    print("\n[2b] Forwarded ports of a host")
    doc = SshConfigDocument(SAMPLE)
    fw = doc.forwards("stlit1tf01")
    check("forwards listed with the comment above as description",
          [(f.local_port, f.dest, f.dest_port, f.description) for f in fw]
          == [(3050, "localhost", 3050, ""), (9868, "hsmgwloc", 9868, "HSM")], str(fw))
    check("no forwards for a host without LocalForward", doc.forwards("gwit1te01") == [])
    doc.set_forwards("stlit1tf01", fw)
    check("same list: nothing changes", doc.text() == SAMPLE and not doc.dirty)

    def err(name, forwards, needle, current=None):
        return raises(lambda: doc.check_forwards(name, "TEST", forwards, current=current), needle)
    check("jump host tunnel port refused", err("gwit1te01", [PortForward(2222)], "login_test"))
    check("port of a wildcard block applying to the host refused",
          err("stlit1tf01", fw + [PortForward(1524)], "*it1tf*", "stlit1tf01"))
    check("same port twice in the host refused",
          err("gwit1te01", [PortForward(4000), PortForward(4000)], "due volte"))
    check("bad destination refused", err("gwit1te01", [PortForward(4000, "a b")], "destinazione"))
    check("port out of range refused", err("gwit1te01", [PortForward(70000)], "65535"))
    check("description naming the other environment refused",
          err("gwit1te01", [PortForward(4000, description="db prod")], "PROD"))
    _, warn = doc.check_forwards("gwit1te01", "TEST", [PortForward(3050)], current="gwit1te01")
    check("port shared with another host: only a warning",
          len(warn) == 1 and "stlit1tf01" in warn[0], str(warn))
    check("wildcard block of another host is not a conflict",
          doc.check_forwards("gwit1te01", "TEST", [PortForward(1524)], current="gwit1te01")
          == ([PortForward(1524, "localhost", 1524)], []))

    doc.set_forwards("stlit1tf01", [replace(fw[0], dest_port=3051),
                                    PortForward(3152, description="mbean di GWEPS")])
    lines = doc.lines
    i = lines.index("Host stlit1tf01")
    check("edit in place, removed one goes with its comment, new one appended with comment",
          lines[i + 3:i + 6] == ["\tLocalForward 3050 localhost:3051", "\t# mbean di GWEPS",
                                 "\tLocalForward 3152 localhost:3152"]
          and "\t# HSM" not in lines and lines[i + 6] == "", "\n".join(lines[i:i + 8]))
    check("rest of the file untouched",
          is_subsequence([l for l in SAMPLE.splitlines()
                          if l not in ("\tLocalForward 3050 localhost:3050", "\t# HSM",
                                       "\tLocalForward 9868 hsmgwloc:9868")], lines))
    doc.set_forwards("gwit1te01", [PortForward(5000, "db9", 1521, "DB 9")])
    lines = doc.lines
    i = lines.index("Host gwit1te01")
    check("first forward of a host: indentation of its lines, after its directives",
          lines[i + 3:i + 6] == ["    # DB 9", "    LocalForward 5000 db9:1521",
                                 "\t# note at the end of the block"], "\n".join(lines[i:i + 7]))
    doc.set_forwards("gwit1te01", [replace(doc.forwards("gwit1te01")[0], description="DB nove")])
    check("description changed in place", "    # DB nove" in doc.lines and "    # DB 9" not in doc.lines)
    doc.set_forwards("gwit1te01", [])
    check("removing all forwards", doc.forwards("gwit1te01") == [] and
          not any("5000" in l or "DB nove" in l for l in doc.lines))
    check("jump host forwards not editable here",
          raises(lambda: doc.set_forwards("login_test", []), "jump"))
    if WIN_SSH.exists():
        g = ssh_g(_write(doc, "forwards"), "stlit1tf01")
        check("ssh -G: the host opens its forwards",
              {"3050 [localhost]:3051", "3152 [localhost]:3152"} <= set(g.get("localforward", [])),
              str(g.get("localforward")))


def _write(doc, name) -> Path:
    path = TMP / name
    path.write_bytes(doc.text().encode("utf-8"))
    return path


def test_file_format_and_save():
    print("\n[3] File format, backup, concurrent edit")
    path = TMP / "config_crlf"
    text = "\ufeff" + SAMPLE.replace("\n", "\r\n")
    path.write_bytes(text.encode("utf-8"))
    doc = SshConfigDocument.load(path)
    check("CRLF + BOM round-trip", doc.text() == text)
    doc.add_host("PROD", "newit1pe01")
    backup = doc.save()
    raw = path.read_bytes().decode("utf-8")
    check("saved file keeps BOM and CRLF only",
          raw.startswith("\ufeff") and "\n" not in raw.replace("\r\n", ""))
    check("backup holds the previous content", backup.read_bytes().decode("utf-8") == text)
    check("document clean after save", not doc.dirty)

    doc.add_host("PROD", "newit1pe02")
    path.write_bytes(path.read_bytes() + b"# edited by hand\r\n")
    check("refuses to overwrite a file changed on disk", raises(doc.save, "modificato"))
    check("the hand edit survives", path.read_bytes().endswith(b"# edited by hand\r\n"))

    missing = SshConfigDocument.load(TMP / "nope")
    check("missing file = empty document", missing.hosts() == [])
    check("adding without a jump host explains why",
          raises(lambda: missing.add_host("TEST", "a1"), "jump host"))


def test_credentials():
    print("\n[4] Credentials in settings.xml")
    p = TMP / "m2" / "settings.xml"
    check("missing file is created from the template",
          ConfigLoader.save_maven_credentials("DOM\\u.ser", "p&ss<>", p))
    c = ConfigLoader._load_maven_credentials(p)
    check("values escaped and read back",
          c is not None and (c.username, c.password) == ("DOM\\u.ser", "p&ss<>"), str(c))
    check("raw read keeps the domain", ConfigLoader.read_maven_credentials_raw(p) == ("DOM\\u.ser", "p&ss<>"))

    maven = TMP / "maven.xml"
    original = ("<?xml version=\"1.0\"?>\n<settings xmlns=\"http://maven.apache.org/SETTINGS/1.1.0\">\n"
                "  <!-- <server><username>no</username></server> -->\n"
                "  <mirrors><mirror><id>m</id></mirror></mirrors>\n"
                "  <servers>\n    <server>\n      <id>nexus</id>\n      <password>old</password>\n"
                "    </server>\n    <server><id>two</id><username>x</username><password>y</password>"
                "</server>\n  </servers>\n</settings>\n")
    maven.write_text(original, encoding="utf-8")
    ConfigLoader.save_maven_credentials("new.user", "nuova", maven)
    out = maven.read_text(encoding="utf-8")
    check("first server updated, missing <username> added after <id>",
          "<id>nexus</id>\n      <username>new.user</username>\n      <password>nuova</password>"
          in out, out)
    check("comment, mirrors and second server untouched",
          "<!-- <server><username>no</username></server> -->" in out and "<mirrors>" in out
          and "<username>x</username><password>y</password>" in out)
    template = TMP / "tpl.xml"
    template.write_text(_MAVEN_TEMPLATE, encoding="utf-8")
    check("template placeholders read as empty",
          ConfigLoader.read_maven_credentials_raw(template) == ("", ""))


def test_save_keeps_dialog_open():
    print("\n[4b] Settings dialog: Salva leaves the window open (built hidden, nothing shown)")
    from ssh_connection.gui import theme
    from ssh_connection.gui.search_dialog import SearchPopup
    from ssh_connection.gui.settings_dialog import SettingsDialog
    cfg = TMP / "keep_config"
    cfg.write_text(SAMPLE, encoding="utf-8")
    creds = TMP / "keep_settings.xml"
    ConfigLoader.save_maven_credentials("u1", "p1", creds)
    real_path = ConfigLoader.maven_settings_path
    ConfigLoader.maven_settings_path = staticmethod(lambda: creds)
    popup = SearchPopup(host_provider=lambda: list(SshConfigParser.parse_ssh_config(cfg).items()),
                        on_select=lambda h: None)
    popup.start()
    done = threading.Event()
    out = {}

    def on_ui(fn):
        def wrapped():
            try:
                fn()
            finally:
                done.set()
        done.clear()
        popup.run_on_ui(wrapped)
        return done.wait(10)

    saved = {}
    dlg = SettingsDialog(ui_host=popup, host_provider=lambda: list(SshConfigParser.parse_ssh_config(cfg).items()),
                         version="9", on_save=lambda v: saved.update(v) or None, ssh_config_path=cfg)
    try:
        dlg.prewarm()                       # built withdrawn: no window, no focus change
        on_ui(dlg._load_values)

        # The two rows of buttons of the Gruppi page must fit (equal halves cut "Giu'" off)
        def measure():
            top = dlg._top
            top.update_idletasks()
            body = dlg._pages["groups"].winfo_children()[-1]
            out["need"] = {c.grid_info()["column"]: c.winfo_reqwidth() for c in body.winfo_children()
                           if c.winfo_manager() == "grid" and c.grid_info()["row"] == 2}
            out["min_cols"] = [int(body.grid_columnconfigure(i)["minsize"]) for i in (0, 1)]
            out["content"] = (top.wm_minsize()[0] - dlg._sidebar.winfo_reqwidth()
                              - 2 * int(dlg._content.cget("padx")))
        on_ui(measure)
        check("Gruppi page: the left row of buttons (Aggiungi ... Giu') has the width it needs",
              out["min_cols"][0] >= out["need"][0], str(out))
        check("Gruppi page: the right row of buttons has the width it needs",
              out["min_cols"][1] >= out["need"][1], str(out))
        check("Gruppi page: at the smallest window both columns fit side by side",
              sum(out["min_cols"]) <= out["content"], str(out))
        def nav_state(key):
            dlg._top.update_idletasks()
            out[key] = (int(dlg._nav.place_info()["width"]), dlg._nav_title.winfo_manager())
        for key in ("compact", "expanded"):
            on_ui(dlg._toggle_nav)
            time.sleep(dlg.NAV_SECONDS + 0.4)           # the slide ends
            on_ui(lambda: nav_state(key))
        check("menu button: the sidebar shrinks to the icons and comes back",
              out["compact"][0] < out["expanded"][0] / 3 and out["compact"][1] == ""
              and out["expanded"][1] == "pack", str((out["compact"], out["expanded"])))
        def general_page():
            from ssh_connection.gui import widgets as ww
            page = dlg._pages["general"]
            scrolls = [c for c in page.winfo_children() if isinstance(c, ww.ScrollFrame)]
            out["has_scroll"] = len(scrolls) == 1
            texts = []

            def walk(widget):
                for c in widget.winfo_children():
                    try:
                        texts.append(str(c.cget("text")))
                    except Exception:
                        pass
                    walk(c)
            if scrolls:
                walk(scrolls[0].inner)
            out["texts"] = texts
            out["terminal_in_scroll"] = bool(scrolls) and str(dlg._terminal_combo).startswith(str(scrolls[0]))
        on_ui(general_page)
        check("Generale scrolls and holds the notifications and the sessions as sections",
              out["has_scroll"] and out["terminal_in_scroll"]
              and all(t in out["texts"] for t in ("Notifiche", "Terminali", "Riconnessione automatica",
                                                  "Connessioni")), str(out["texts"]))
        check("the notification and reconnection switches still exist",
              bool(dlg._notif_vars) and set(dlg._reconnect_vars) == {"TEST", "PROD"})
        check("there are no separate Notifiche / Sessioni pages any more",
              not {"notifications", "sessions"} & set(dlg._pages))
        check("the default window size is not smaller than the minimum",
              SettingsDialog.DEFAULT_SIZE[0] >= SettingsDialog.MIN_SIZE[0]
              and SettingsDialog.DEFAULT_SIZE[1] >= SettingsDialog.MIN_SIZE[1])
        closed = []
        dlg.SAVED_MESSAGE_MS = 150
        role = lambda: theme._widgets[str(dlg._error_label)][1]

        def save_ok():
            dlg._hide = lambda: closed.append(1) or "break"      # spy: must not be called
            dlg._doc.add_host("TEST", "kept1")
            dlg._var_user.set("DOM\\u9")
            dlg._var_password.set("p9")
            dlg._save()
            out.update(note=dlg._var_error.get(), role=role(), dirty=dlg._doc.dirty,
                       host=dlg._doc.host("kept1") is not None, user=dlg._var_user.get(),
                       pending=dict(dlg._pending_prefs), changes=list(dlg._host_changes))
        on_ui(save_ok)
        check("Salva does not close the dialog", closed == [], str(closed))
        check("a saved note is shown, in the success colour",
              out["note"] == dlg.SAVED_MESSAGE and out["role"] == "ok", str(out))
        check("the config and the credentials were written",
              "Host kept1" in cfg.read_text(encoding="utf-8")
              and ConfigLoader.read_maven_credentials_raw(creds) == ("DOM\\u9", "p9"))
        check("working copies reloaded: the config copy is clean, fields show what is on disk",
              out["dirty"] is False and out["host"] and out["user"] == "DOM\\u9"
              and out["pending"] == {} and out["changes"] == [], str(out))
        check("the preferences went through on_save", "keepalive_interval" in saved, str(saved))

        time.sleep(0.4)
        on_ui(lambda: out.update(later=dlg._var_error.get()))
        check("the note clears itself", out["later"] == "", out["later"])

        def next_edit_then_error():
            dlg._doc.add_host("TEST", "kept2")          # edits after a save work as usual
            out["dirty2"] = dlg._doc.dirty
            dlg._var_tunnel.set("5")                     # out of range
            dlg._save()
            out.update(err=dlg._var_error.get(), role2=role())
        on_ui(next_edit_then_error)
        check("a later edit is tracked again (not lost, not saved twice)", out["dirty2"] is True)
        check("an error stays red and the dialog stays open",
              out["err"] and out["err"] != dlg.SAVED_MESSAGE and out["role2"] == "error"
              and closed == [], str(out))
        check("the failed save wrote nothing more", "Host kept2" not in cfg.read_text(encoding="utf-8"))
    finally:
        ConfigLoader.maven_settings_path = real_path
        popup.stop()


def test_dialog_save_and_cancel():
    print("\n[5] Settings dialog: Salva writes, Annulla discards")
    from ssh_connection.gui.search_dialog import SearchPopup
    from ssh_connection.gui.settings_dialog import SettingsDialog
    cfg = TMP / "dlg_config"
    cfg.write_text(SAMPLE, encoding="utf-8")
    creds = TMP / "dlg_settings.xml"
    ConfigLoader.save_maven_credentials("u1", "p1", creds)
    real_path = ConfigLoader.maven_settings_path
    ConfigLoader.maven_settings_path = staticmethod(lambda: creds)
    popup = SearchPopup(host_provider=lambda: list(SshConfigParser.parse_ssh_config(cfg).items()),
                        on_select=lambda h: None)
    popup.start()
    done = threading.Event()
    out = {}

    def on_ui(fn):
        def wrapped():
            try:
                fn()
            finally:
                done.set()
        done.clear()
        popup.run_on_ui(wrapped)
        return done.wait(10)

    saved = {}
    dlg = SettingsDialog(ui_host=popup, host_provider=lambda: [], version="9",
                         on_save=lambda v: saved.update(v) or None, ssh_config_path=cfg)
    try:
        dlg.prewarm()
        dlg.show()
        time.sleep(0.8)
        on_ui(lambda: out.update(rows=dlg._host_tree.get_children(), user=dlg._var_user.get(),
                                 jump=dlg._var_jump["TEST"].get()))
        check("hosts table filled (jump hosts excluded)",
              "stlit1tf01" in out["rows"] and "login_test" not in out["rows"], str(out["rows"]))
        check("credentials and jump address loaded", (out["user"], out["jump"]) == ("u1", "10.180.22.2"))

        # Annulla: nothing written
        on_ui(lambda: (dlg._doc.add_host("TEST", "cancelled1"), dlg._var_user.set("zzz"),
                       dlg._hide()))
        check("Annulla leaves the config as it was", cfg.read_text(encoding="utf-8") == SAMPLE)
        check("Annulla leaves the credentials", ConfigLoader.read_maven_credentials_raw(creds) == ("u1", "p1"))

        dlg.show()
        time.sleep(0.5)

        def edit_and_save():
            out["reloaded"] = dlg._doc.host("cancelled1") is None and not dlg._doc.dirty
            dlg._doc.add_host("TEST", "saved1")
            dlg._var_jump["PROD"].set("10.0.0.7")
            dlg._var_user.set("DOM\\u2")
            dlg._var_password.set("p2")
            dlg._save()
            out["visible"] = dlg._top.winfo_viewable()
            out["error"] = dlg._var_error.get()
            out["clean"] = (not dlg._doc.dirty and dlg._doc.host("saved1") is not None
                            and dlg._var_user.get() == "DOM\\u2")
        on_ui(edit_and_save)
        check("reopening reloads the file (cancelled edit gone)", out["reloaded"])
        text = cfg.read_text(encoding="utf-8")
        check("Salva writes the new host and the jump address",
              "Host saved1" in text and "HostName 10.0.0.7" in text, out["error"])
        check("backup written next to the config",
              (TMP / "dlg_config.bak").read_text(encoding="utf-8") == SAMPLE)
        check("Salva writes the credentials", ConfigLoader.read_maven_credentials_raw(creds) == ("DOM\\u2", "p2"))
        check("preferences still go through on_save", saved.get("dark_theme") is False, str(saved))
        check("text editor: Chiedi ogni volta by default", saved.get("text_editor") == "",
              str(saved.get("text_editor")))
        check("dialog stays open after save, with the saved note",
              out["visible"] == 1 and out["error"] == dlg.SAVED_MESSAGE, str(out["error"]))
        check("after save the working copies are reloaded from disk", out["clean"])

        dlg.show()
        time.sleep(0.5)

        def empty_password():
            dlg._var_password.set("")
            dlg._save()
            out["error"] = dlg._var_error.get()
            out["visible"] = dlg._top.winfo_viewable()
            dlg._hide()
        on_ui(empty_password)
        check("empty password refused, dialog stays open",
              "password" in out["error"].lower() and out["visible"] == 1, out["error"])

        dlg.show()
        time.sleep(0.5)

        def edit_ports():
            from ssh_connection.gui.settings_dialog import ForwardForm, HostForm
            dlg._var_password.set("p2")
            form = HostForm(dlg, dlg._doc.host("stlit1tf01"))
            form.open()
            out["listed"] = [form._fwd_tree.item(i, "text") for i in form._fwd_tree.get_children()]
            win = dlg._top
            win.update()
            popups = lambda: [c for c in win.winfo_children() if c.winfo_class() == "Toplevel"]
            out["form_fits"] = (form._foot.winfo_rooty() + form._foot.winfo_height()
                                <= win.winfo_rooty() + win.winfo_height())
            # a screen of the window, not a popup: page and "Salva" footer make room for it
            out["screen"] = (len(popups()), len(dlg._views), dlg._footer.winfo_ismapped(),
                             form._top.winfo_ismapped())
            dlg._on_escape()                            # back to the page
            win.update()
            out["escaped"] = (len(dlg._views), dlg._footer.winfo_ismapped(), win.winfo_viewable())
            form.open()
            dlg._sidebar.select("groups")               # leaving by the sidebar drops the screen
            win.update()
            out["sidebar"] = (len(dlg._views), dlg._pages["groups"].winfo_ismapped())
            dlg._sidebar.select("hosts")
            form.open()
            # the grey rows are the ports of the shared block: editable, after a warning
            from tkinter import messagebox
            real_ask = messagebox.askyesno
            asked, answer = [], [False]
            messagebox.askyesno = lambda title, msg, **kw: (asked.append(msg), answer[0])[1]
            try:
                form._fwd_tree.selection_set("r0")
                form._edit_forward()                       # "no": nothing opens
                out["inh_open"] = len(dlg._views) - 1
                out["inh_asked"] = list(asked)
                answer[0] = True
                form._edit_forward()                       # "yes": the port form opens
                out["inh_open_yes"] = len(dlg._views) - 1
                dlg._on_escape()                        # back to the host screen
                out["back_to_host"] = dlg._views == [form._top]
                form._var_error.set("")
                # Annulla on the host form: the shared block is left untouched
                form2 = HostForm(dlg, dlg._doc.host("stlit1tf01"))
                form2.open()
                f2 = ForwardForm(form2, 0, rule="*it1tf*")
                f2.open()
                f2._vars["dest"].set("zzz")
                f2._ok()
                out["buffer_edit"] = form2._fwd_tree.set("r0", "dest")
                form2._top.destroy()
                out["cancel_rule"] = [f.dest for f in dlg._doc.rule_forwards("*it1tf*")]
                # edit the shared port, add one to the shared block, delete it again
                fe = ForwardForm(form, 0, rule="*it1tf*")
                fe.open()
                fe._vars["dest"].set("fdb99x")
                fe._ok()
                ff = ForwardForm(form, None)
                ff.open()
                out["scope"] = list(ff._scope_keys.items())
                ff._var_scope.set("Tutti gli host *it1tf* (1 host)")
                ff._vars["local_port"].set("1599")
                ff._vars["dest"].set("db77x")
                ff._vars["dest_port"].set("1524")
                ff._ok()
                out["rule_buffer"] = [f.local_port for f in form._rules["*it1tf*"]]
                out["rule_doc_before_ok"] = [f.dest for f in dlg._doc.rule_forwards("*it1tf*")]
                form._fwd_tree.selection_set("r1")
                form._delete_forward()
                out["rule_after_delete"] = [f.local_port for f in form._rules["*it1tf*"]]
                # own ports
                ff = ForwardForm(form, None)
                ff.open()
                ff._vars["local_port"].set("2222")
                ff._ok()
                out["conflict"] = ff._var_error.get()
                ff._vars["local_port"].set("3152")
                ff._vars["description"].set("mbean di GWEPS")
                ff._ok()
                out["after_add"] = len(form._forwards)
                form._fwd_tree.selection_set("1")
                form._delete_forward()
                form._ok()
            finally:
                messagebox.askyesno = real_ask
            out["table"] = dlg._host_tree.set("stlit1tf01", "fwd")
            out["rule_doc"] = [(f.local_port, f.dest) for f in dlg._doc.rule_forwards("*it1tf*")]
            dlg._save()
            out["error"] = dlg._var_error.get()
        on_ui(edit_ports)

        dlg.show()
        time.sleep(0.5)

        def pick_editor():
            from ssh_connection.gui import text_editor
            out["editor_values"] = list(dlg._editor_combo["values"])
            dlg._var_editor.set("Blocco note")
            dlg._save()
            out["notepad"] = text_editor.notepad_path()
        on_ui(pick_editor)
        check("editor combo: ask first, then the editors found",
              out["editor_values"][:2] == ["Chiedi ogni volta", "Blocco note"],
              str(out["editor_values"]))
        check("Salva stores the chosen editor", saved.get("text_editor") == out["notepad"],
              str(saved.get("text_editor")))
        check("host form lists the forwarded ports (own, then inherited from a wildcard block)",
              out["listed"] == ["3050", "9868", "1524"], str(out["listed"]))
        check("host form: footer buttons stay inside the window (scrollable body)", out["form_fits"])
        check("a shared port asks for confirmation (names the block and the host count); "
              "answering no opens nothing, yes opens the port form",
              len(out["inh_asked"]) == 1 and "*it1tf*" in out["inh_asked"][0]
              and "1 host" in out["inh_asked"][0] and out["inh_open"] == 0
              and out["inh_open_yes"] >= 1, str(out["inh_asked"]))
        check("a shared port edited in the host form stays in the form until Applica",
              out["buffer_edit"] == "zzz:1524" and out["cancel_rule"] == ["fdb02x"],
              str((out["buffer_edit"], out["cancel_rule"])))
        check("a new port can go to this host or to the shared block (with the host count)",
              out["scope"] == [("Solo questo host", ""),
                               ("Tutti gli host *it1tf* (1 host)", "*it1tf*")], str(out["scope"]))
        check("port added to the shared block, then deleted from it",
              out["rule_buffer"] == [1524, 1599] and out["rule_after_delete"] == [1524]
              and out["rule_doc_before_ok"] == ["fdb02x"], str(out))
        check("Applica writes the shared block (edit applied, deleted port gone)",
              out["rule_doc"] == [(1524, "fdb99x")], str(out["rule_doc"]))
        check("the host form is a screen of the settings window (no popup), with the footer "
              "of its own", out["screen"] == (0, 1, 0, 1), str(out["screen"]))
        check("Esc goes back to the page, the window stays", out["escaped"] == (0, 1, 1),
              str(out["escaped"]))
        check("the sidebar leaves the screen", out["sidebar"] == (0, 1), str(out["sidebar"]))
        check("Esc on the port screen goes back to the host screen", out["back_to_host"])
        check("port form refuses a jump host tunnel port", "login_test" in out["conflict"],
              out["conflict"])
        check("port added in the form", out["after_add"] == 3)
        check("hosts table shows the forwarded ports", out["table"] == "3050, 3152", out["table"])
        text = cfg.read_text(encoding="utf-8")
        check("Salva writes the ports of the host",
              "\t# mbean di GWEPS\n\tLocalForward 3152 localhost:3152" in text
              and "9868" not in text and "\t# HSM\n" not in text, out["error"])

        # --- favorite and groups from the host form -------------------------
        dlg.show()
        time.sleep(0.5)

        def membership():
            from ssh_connection.gui.settings_dialog import HostForm
            dlg._favorites = []
            dlg._groups = {"Settle": ["stlit1pf01"], "Web": []}
            form = HostForm(dlg, dlg._doc.host("stlit1tf01"))
            form.open()
            out["fav0"] = form._var_fav.get()
            out["boxes0"] = {g: v.get() for g, v in form._group_vars.items()}
            form._var_fav.set(True)
            form._group_vars["Settle"].set(True)
            form._ok()
            out["favs1"], out["groups1"] = list(dlg._favorites), {g: list(h) for g, h in dlg._groups.items()}

            # a duplicate name (any case) is refused and nothing is changed
            form = HostForm(dlg, dlg._doc.host("stlit1tf01"))
            form.open()
            out["fav_on"] = form._var_fav.get()
            out["box_on"] = form._group_vars["Settle"].get()
            form._var_new_group.set("settle")
            dirty = dlg._doc.dirty
            form._ok()
            out["dup_err"] = form._var_error.get()
            out["dup_open"] = bool(form._top.winfo_exists())
            out["dup_untouched"] = (list(dlg._favorites) == ["stlit1tf01"] and dlg._doc.dirty == dirty
                                    and set(dlg._groups) == {"Settle", "Web"})

            # a new group is created with the host, which leaves Settle and the favorites
            form._var_new_group.set("Nuovo")
            form._var_fav.set(False)
            form._group_vars["Settle"].set(False)
            form._ok()
            out["favs2"], out["groups2"] = list(dlg._favorites), {g: list(h) for g, h in dlg._groups.items()}

            # renaming keeps the membership under the new name
            form = HostForm(dlg, dlg._doc.host("stlit1tf01"))
            form.open()
            form._var_fav.set(True)
            form._vars["name"].set("stlit1tf99")
            form._ok()
            out["favs3"], out["groups3"] = list(dlg._favorites), {g: list(h) for g, h in dlg._groups.items()}
            dlg._hide()
        on_ui(membership)
        check("host form starts from the current favorite/group state",
              out["fav0"] is False and out["boxes0"] == {"Settle": False, "Web": False}, str(out))
        check("Applica adds the host to the favorites and the ticked group",
              out["favs1"] == ["stlit1tf01"]
              and out["groups1"] == {"Settle": ["stlit1pf01", "stlit1tf01"], "Web": []}, str(out))
        check("reopening the form shows what was set", out["fav_on"] and out["box_on"], str(out))
        check("a duplicate group name is refused, the form stays open, nothing changes",
              "settle" in out["dup_err"].lower() and out["dup_open"] and out["dup_untouched"], str(out))
        check("a new group is created with the host; unticked group and favorite are cleared",
              out["favs2"] == []
              and out["groups2"] == {"Settle": ["stlit1pf01"], "Web": [], "Nuovo": ["stlit1tf01"]},
              str(out))
        check("renaming the host keeps favorite and groups under the new name",
              out["favs3"] == ["stlit1tf99"]
              and out["groups3"]["Nuovo"] == ["stlit1tf99"] and "stlit1tf01" not in str(out["groups3"]),
              str(out))
    finally:
        ConfigLoader.maven_settings_path = real_path
        popup.stop()


def main():
    import _gui as gui
    AppSettings.path = TMP / "prefs.json"
    try:
        test_model()
        test_add_edit_delete()
        test_forwards()
        test_file_format_and_save()
        test_credentials()
        test_save_keeps_dialog_open()
        gui.run(test_dialog_save_and_cancel)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
