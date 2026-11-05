#!/usr/bin/env python3
"""
Tests for the look of the groups (tab colour, console colour scheme) and for the
catalogue of Windows Terminal colour schemes behind it:

- JSONC parsing (Windows Terminal's files have comments and trailing commas);
- the catalogue: sources, precedence, origins, caching, a broken file;
- the strict import (one scheme, a list, {"schemes": []}, a whole settings.json);
- OSC sequences of a scheme, the launcher preamble (PROD always wins; the first
  group that sets a field wins), the colour of the Windows Terminal tab;
- the two preferences (`group_styles`, `color_schemes`) and their helpers;
- the settings dialog, built hidden (no window is ever shown): the Gruppi style
  editor, rename / delete moving the style, import / remove of schemes, the
  pickers, and that the pages fit.

Nothing touches the user's preferences or Windows Terminal files: the sources are
temporary files and the preferences point at a temporary path.

Run:  py tests/test_group_styles.py
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import types
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config.app_settings import AppSettings
from ssh_connection.config.config_loader import ConfigLoader
from ssh_connection.ssh import console_themes as ct
from ssh_connection.ssh import terminal_tabs as tt
from ssh_connection.ssh.ssh_launcher import SshLauncher

TMP = Path(tempfile.mkdtemp(prefix="sshcm-gstyle-"))
PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


def good(name="Mio", **over):
    """A complete scheme object in Windows Terminal's format."""
    s = {"name": name, "background": "#102030", "foreground": "#eeeeee",
         "cursorColor": "#ffffff", "selectionBackground": "#334455"}
    for i, key in enumerate(ct._PALETTE_KEYS):
        s[key] = f"#{i * 16 + 8:02x}{i * 8:02x}{255 - i * 8:02x}"
    s.update(over)
    return s


def write(name, obj_or_text):
    p = TMP / name
    p.write_text(obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text),
                 encoding="utf-8")
    return p


def test_jsonc():
    print("\n[1] JSONC")
    text = ('﻿// header\n{\n  /* block */ "a": "x // not a comment",  // trailing\n'
            '  "b": [1, 2, ],\n  "c": "end,]", \n  "d": "say \\"hi\\" // still text",\n}\n')
    got = ct.parse_jsonc(text)
    check("comments and trailing commas are dropped, strings are left alone",
          got == {"a": "x // not a comment", "b": [1, 2], "c": "end,]",
                  "d": 'say "hi" // still text'}, str(got))
    check("a block comment can span lines",
          ct.parse_jsonc('{ /* one\n two */ "a": 1 }') == {"a": 1})
    try:
        ct.parse_jsonc('{\n "a": 1,\n "b": }')
        err = None
    except ValueError as e:
        err = e
    check("bad JSON still raises, with its line", err is not None and getattr(err, "lineno", 0) == 3,
          str(err))


def test_catalog():
    print("\n[2] Catalogue: sources, precedence, origins")
    files = [
        (ct.ORIGIN_WT, write("wt_defaults.json",
                             '// defaults\n{"schemes": [' + json.dumps(good("Campbell", background="#111111"))
                             + ',' + json.dumps(good("WTOnly", background="#111111")) + ',]}')),
        (ct.ORIGIN_WT, write("wt_settings.json",
                             '{\n // mine\n "schemes": [' + json.dumps(good("WTOnly", background="#222222"))
                             + ', {"background": "#000000"}, '
                             + json.dumps({"name": "Mio", "background": "#102030", "foreground": "bad"})
                             + ']}')),
        (ct.ORIGIN_WT, TMP / "does_not_exist.json"),
        (ct.ORIGIN_PREVIEW, write("preview.json",
                                  {"schemes": [good("PrevOnly"), good("WTOnly", background="#333333")]})),
        (ct.ORIGIN_FRAGMENT, write("frag.json",
                                   {"schemes": [good("FragOnly"), good("PrevOnly", background="#444444")]})),
        (ct.ORIGIN_FRAGMENT, write("broken.json", "{ not json")),
    ]
    ct.source_files = lambda: files
    ct._file_cache.clear()
    imported = {"FragOnly": good("FragOnly", background="#555555"), "Mine": good("Mine")}
    c = ct.catalog(imported)
    check("the 14 schemes of Windows Terminal's defaults.json and Ubuntu-ColorScheme are built in",
          len(ct.BUILTIN_SCHEMES) == 15 and {"Campbell", "One Half Dark", "Solarized Light",
                                             "Dimidium", "CGA", "IBM 5153", "Dark+",
                                             "Ubuntu-ColorScheme"} <= set(ct.BUILTIN_SCHEMES))
    check("every built-in scheme is complete (background, foreground, 16 colours)",
          all(all(ct.normalize_color(s.get(k)) for k in ct.REQUIRED_KEYS)
              for s in ct.BUILTIN_SCHEMES.values()))
    check("a built-in scheme nobody redefines keeps the origin Integrati",
          c["Dimidium"].origin == ct.ORIGIN_BUILTIN)
    check("Windows Terminal's file replaces the built-in of the same name",
          c["Campbell"].origin == ct.ORIGIN_WT and c["Campbell"].scheme["background"] == "#111111",
          str(c["Campbell"]))
    check("a later file replaces an earlier one (settings.json over defaults.json, Preview over both)",
          c["WTOnly"].origin == ct.ORIGIN_PREVIEW and c["WTOnly"].scheme["background"] == "#333333",
          str(c["WTOnly"]))
    check("a fragment replaces the Preview scheme of the same name",
          c["PrevOnly"].origin == ct.ORIGIN_FRAGMENT and c["PrevOnly"].scheme["background"] == "#444444")
    check("an imported scheme replaces everything else of the same name",
          c["FragOnly"].origin == ct.ORIGIN_IMPORTED
          and c["FragOnly"].scheme["background"] == "#555555")
    check("a nameless scheme, a missing file and a broken file are skipped",
          "Mio" in c and len([n for n in c if n not in ct.BUILTIN_SCHEMES]) == 5, str(sorted(c)))
    mio = ct.osc_sequences("Mio", imported)
    check("reading is lenient: an invalid colour is skipped, the scheme stays",
          ct.catalog(imported)["Mio"].scheme.get("foreground") is None
          and mio == "\x1b]11;rgb:10/20/30\x07", repr(mio))
    grouped = ct.grouped_scheme_names(imported)
    check("grouped by origin in precedence order, alphabetical inside",
          [o for o, _ in grouped] == [ct.ORIGIN_BUILTIN, ct.ORIGIN_WT, ct.ORIGIN_PREVIEW,
                                      ct.ORIGIN_FRAGMENT, ct.ORIGIN_IMPORTED]
          and dict(grouped)[ct.ORIGIN_IMPORTED] == ["FragOnly", "Mine"]
          and dict(grouped)[ct.ORIGIN_BUILTIN] == sorted(dict(grouped)[ct.ORIGIN_BUILTIN], key=str.lower),
          str(grouped))
    names = ct.scheme_names(imported)
    check("'Nessuno' comes first in the plain list", names[0] == "Nessuno" and "Mine" in names)

    # cached by mtime/size: a changed file is read again
    write("frag.json", {"schemes": [good("FragOnly"), good("PrevOnly", background="#444444"),
                                    good("FragNew")]})
    check("a changed file is re-read", "FragNew" in ct.catalog({}))

    AppSettings.update(color_schemes={"Stored": good("Stored")})
    check("without an argument the imported schemes are the saved ones",
          ct.catalog()["Stored"].origin == ct.ORIGIN_IMPORTED
          and ct.available_schemes()["Stored"]["background"] == "#102030")
    AppSettings.update(color_schemes={})

    print("\n[2b] This machine (informational: nothing here depends on it)")
    ct.source_files = real_source_files
    ct._file_cache.clear()
    real = ct._package_defaults("Microsoft.WindowsTerminal")
    if real is None:
        print("   INFO  Windows Terminal defaults.json not readable here: only the built-in schemes")
    else:
        data = ct.parse_jsonc(real.read_text(encoding="utf-8-sig"))
        names = [s["name"] for s in data["schemes"]]
        check("the installed defaults.json parses with the JSONC parser", len(names) >= 10, str(names))
        diff = [n for n in names if n in ct.BUILTIN_SCHEMES and any(
            ct.normalize_color(ct.BUILTIN_SCHEMES[n].get(k)) != ct.normalize_color(
                next(s for s in data["schemes"] if s["name"] == n).get(k)) for k in ct.COLOR_KEYS)]
        extra = [n for n in names if n not in ct.BUILTIN_SCHEMES]
        print(f"   INFO  {real.parent.name}: {len(names)} schemes; "
              f"differing from the built-in copy: {diff or 'none'}; not built in: {extra or 'none'}")
    by_origin = {}
    for info in ct.catalog({}).values():
        by_origin[info.origin] = by_origin.get(info.origin, 0) + 1
    print(f"   INFO  catalogue here: {by_origin}")
    ct._file_cache.clear()


def test_import():
    print("\n[3] Import: parsing and validation")
    existing = {"Campbell": ct.BUILTIN_SCHEMES["Campbell"]}
    r = ct.parse_import(json.dumps(good("Nuovo")), existing)
    check("one scheme object", list(r.schemes) == ["Nuovo"] and not r.errors, str(r))
    r = ct.parse_import(json.dumps([good("A"), good("B")]), existing)
    check("a list of schemes", list(r.schemes) == ["A", "B"])
    r = ct.parse_import(json.dumps({"schemes": [good("A")], "profiles": {}}), existing)
    check("{\"schemes\": [...]} (a fragment)", list(r.schemes) == ["A"])
    settings = ('{\n // my terminal\n "profiles": {"list": []},\n "schemes": ['
                + json.dumps(good("FromSettings")) + ',],\n "actions": []\n}')
    r = ct.parse_import(settings, existing)
    check("a whole settings.json, with comments and trailing commas",
          list(r.schemes) == ["FromSettings"] and not r.errors, str(r))
    r = ct.parse_import(json.dumps(good("Hex3", background="#abc", foreground="#DEF")), existing)
    check("#RGB is expanded and colours are normalised to #RRGGBB",
          r.schemes["Hex3"]["background"] == "#AABBCC" and r.schemes["Hex3"]["foreground"] == "#DDEEFF")
    extra = dict(good("Extra"), tabColor="#fff", whatever=1)
    check("keys that are not colours are dropped",
          set(ct.parse_import(json.dumps(extra), existing).schemes["Extra"])
          <= set(ct.COLOR_KEYS) | {"name"})
    nocursor = {k: v for k, v in good("Slim").items() if k not in ("cursorColor", "selectionBackground")}
    check("cursorColor and selectionBackground are optional",
          "Slim" in ct.parse_import(json.dumps(nocursor), existing).schemes)

    bad_cases = {
        "not JSON": ("{ nope", "JSON non valido"),
        "no schemes anywhere": ('{"foo": 1}', "non trovo schemi"),
        "empty list": ("[]", "vuoto"),
        "a scheme that is not an object": ('["x"]', "non è un oggetto"),
        "no name": (json.dumps({k: v for k, v in good().items() if k != "name"}), "nome"),
        "blank name": (json.dumps(good("   ")), "nome"),
        "name too long": (json.dumps(good("x" * 200)), "nome non valido"),
        "missing colour": (json.dumps({k: v for k, v in good("M").items() if k != "red"}), "'red'"),
        "bad colour": (json.dumps(good("M", blue="blue")), "'blue'"),
        "bad optional colour": (json.dumps(good("M", cursorColor="nope")), "'cursorColor'"),
        "colour of the wrong type": (json.dumps(good("M", green=12)), "'green'"),
    }
    for label, (text, needle) in bad_cases.items():
        r = ct.parse_import(text, existing)
        check(f"refused: {label}", not r.schemes and r.errors and needle in " ".join(r.errors),
              str((r.schemes, r.errors)))
    r = ct.parse_import("{\n \"a\": 1,\n \"b\": }", existing)
    check("a syntax error says line and column", "riga 3" in r.errors[0] and "colonna" in r.errors[0],
          r.errors[0])
    r = ct.parse_import(json.dumps([good("Ok"), good("Bad", red="x"), "junk", good("Ok2")]), existing)
    check("one bad scheme does not stop the good ones",
          list(r.schemes) == ["Ok", "Ok2"] and len(r.errors) == 2, str((r.schemes, r.errors)))

    # names: a built-in is never overwritten
    other = good("Campbell", background="#010203")
    r = ct.parse_import(json.dumps(other), existing)
    check("same name, different colours: imported with a suffix, never overwriting",
          list(r.schemes) == ["Campbell (importato)"] and r.renamed == [("Campbell", "Campbell (importato)")]
          and r.schemes["Campbell (importato)"]["name"] == "Campbell (importato)", str(r))
    r = ct.parse_import(json.dumps(dict(ct.BUILTIN_SCHEMES["Campbell"], name="campbell")), existing)
    check("same name (any case), same colours: skipped as already there",
          not r.schemes and r.skipped == ["campbell"] and not r.errors, str(r))
    existing2 = dict(existing, **{"Campbell (importato)": other})
    r = ct.parse_import(json.dumps(good("Campbell", background="#0a0b0c")), existing2)
    check("the suffix is made unique", list(r.schemes) == ["Campbell (importato 2)"], str(r))
    r = ct.parse_import(json.dumps([good("Dup"), good("Dup", background="#090909")]), existing)
    check("two schemes of one batch with the same name do not collide",
          list(r.schemes) == ["Dup", "Dup (importato)"], str(r))
    r = ct.parse_import(json.dumps([good("Dup"), good("Dup")]), existing)
    check("the same scheme twice in one batch is imported once",
          list(r.schemes) == ["Dup"] and r.skipped == ["Dup"], str(r))


def test_osc():
    print("\n[4] OSC sequences of a scheme")
    imported = {"Mio": good("Mio")}
    seq = ct.osc_sequences("Mio", imported)
    check("the 16 palette entries and the 3 defaults",
          seq.count("\x1b]4;") == 16 and all(f"\x1b]{n};" in seq for n in (10, 11, 12)), repr(seq[:80]))
    check("colours are rgb:rr/gg/bb in lower case", "\x1b]11;rgb:10/20/30\x07" in seq)
    check("no scheme / 'Nessuno' / unknown -> nothing",
          ct.osc_sequences("", imported) is None and ct.osc_sequences("Nessuno", imported) is None
          and ct.osc_sequences("Nope", imported) is None)
    ps = ct.powershell_apply(seq)
    check("the PowerShell statement carries no control character",
          not any(ord(c) < 32 for c in ps), repr(ps[:60]))
    check("it restores ESC/BEL and clears screen and scrollback",
          "[char]27" in ps and "[char]7" in ps and "|[2J|[3J|[H" in ps)


def test_settings():
    print("\n[5] Preferences: group_styles and color_schemes")
    S = AppSettings._sanitize
    check("a style keeps a valid colour (lower case, #RGB expanded) and a scheme name",
          S("group_styles", {" G ": {"color": "#ABC", "scheme": " Campbell "}})
          == {"G": {"color": "#aabbcc", "scheme": "Campbell"}})
    check("an empty or invalid style is dropped",
          S("group_styles", {"A": {"color": "zz", "scheme": ""}, "B": "no", "": {"color": "#fff"},
                             "C": {"color": "", "scheme": "  "}}) == {})
    check("the scheme 'Nessuno' means no scheme",
          S("group_styles", {"A": {"color": "#fff", "scheme": "Nessuno"}})
          == {"A": {"color": "#ffffff", "scheme": ""}})
    check("garbage in, empty out", S("group_styles", None) == {} and S("color_schemes", []) == {})
    cs = S("color_schemes", {"S": {"background": "#fff", "foreground": "bad"}, "T": {"foreground": "bad"},
                             3: {}, "  ": {"background": "#000"}, "U": "no"})
    check("a stored scheme keeps its valid colours and its name; an empty one goes",
          cs == {"S": {"name": "S", "background": "#FFFFFF"}}, str(cs))
    AppSettings.update(group_styles={"G": {"color": "#112233", "scheme": "Vintage"}},
                       color_schemes={"Mio": good("Mio")})
    check("the two keys are saved and read back",
          AppSettings.get("group_styles") == {"G": {"color": "#112233", "scheme": "Vintage"}}
          and AppSettings.get("color_schemes")["Mio"]["background"] == "#102030")
    check("defaults are empty", AppSettings.all().keys() >= {"group_styles", "color_schemes"})

    AppSettings.update(host_groups={"G1": ["h1", "h2"], "G2": ["h2", "h3"], "G3": ["h3"]},
                       group_styles={"G1": {"color": "#111111", "scheme": ""},
                                     "G2": {"color": "#222222", "scheme": "Campbell"},
                                     "G3": {"color": "", "scheme": "Vintage"}})
    r = AppSettings.resolved_style
    check("a host in one group takes its style",
          r("h1") == {"color": "#111111", "scheme": ""})
    check("a host in several groups: for each field, the first group that sets it",
          r("h2") == {"color": "#111111", "scheme": "Campbell"}, str(r("h2")))
    check("colour and scheme are resolved independently",
          r("h3") == {"color": "#222222", "scheme": "Campbell"}, str(r("h3")))
    check("a host in no group has no look", r("nobody") == {"color": "", "scheme": ""})
    check("group_style of one group", AppSettings.group_style("G2")
          == {"color": "#222222", "scheme": "Campbell"}
          and AppSettings.group_style("none") == {"color": "", "scheme": ""})
    AppSettings.update(host_groups={"G3": ["h2"], "G1": ["h2"]})
    check("the order of host_groups decides", r("h2") == {"color": "#111111", "scheme": "Vintage"},
          str(r("h2")))
    AppSettings.update(host_groups={"G1": ["h2"], "G2": ["h2"]},
                       group_styles={"G1": {"color": "#111111", "scheme": ""},
                                     "G2": {"color": "#222222", "scheme": "Campbell"}})
    check("opened from a group, the host takes that group's look first",
          r("h2", "G2") == {"color": "#222222", "scheme": "Campbell"}
          and r("h2", "G1") == {"color": "#111111", "scheme": "Campbell"}, str(r("h2", "G2")))
    check("a group the host is not in is ignored", r("h2", "nope") == r("h2"))
    AppSettings.update(host_groups={}, group_styles={}, color_schemes={})


def test_preamble_and_tabs():
    print("\n[6] Launcher preamble and tab colour")
    ct.source_files = lambda: []                  # built-in schemes only, nothing from this PC
    envs = {"t1": "TEST", "t2": "TEST", "p1": "PROD", "free": None}
    real = SshLauncher.environment_of
    SshLauncher.environment_of = staticmethod(lambda n: envs.get(n))
    CAMPBELL, VINTAGE, UBUNTU = "]11;rgb:0c/0c/0c!", "]11;rgb:00/00/00!", "]11;rgb:30/0a/24!"
    try:
        AppSettings.update(prod_console_theme="Ubuntu-ColorScheme", host_groups={}, group_styles={})
        check("no group: the TEST preamble is the title and nothing else (as before)",
              SshLauncher._console_preamble("t1") == "$Host.UI.RawUI.WindowTitle='[TEST] t1'; ")
        AppSettings.update(host_groups={"A": ["t1", "p1", "free"], "B": ["t2"]},
                           group_styles={"A": {"color": "#e74856", "scheme": "Campbell"},
                                         "B": {"color": "", "scheme": "Vintage"}})
        t1 = SshLauncher._console_preamble("t1")
        check("TEST host: the title is unchanged and the group's scheme applies",
              "WindowTitle='[TEST] t1'" in t1 and CAMPBELL in t1 and "PRODUZIONE" not in t1, t1[:90])
        check("no control character on the command line", not any(ord(c) < 32 for c in t1))
        import subprocess
        emitted = subprocess.run(["powershell", "-NoProfile", "-Command", t1], capture_output=True,
                                 text=True, timeout=60,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout
        check("PowerShell really emits the group's OSC sequences (ESC/BEL restored, screen cleared)",
              "\x1b]11;rgb:0c/0c/0c\x07" in emitted and "\x1b[2J" in emitted
              and "|]" not in emitted, repr(emitted[:100]))
        check("another group, another scheme",
              VINTAGE in SshLauncher._console_preamble("t2"))
        free = SshLauncher._console_preamble("free")
        check("a host that is in no section gets the group look too (it is not PROD)",
              CAMPBELL in free and "WindowTitle='free'" in free)
        p1 = SshLauncher._console_preamble("p1")
        check("PROD in a group with a scheme: the group's scheme wins over the PROD one",
              CAMPBELL in p1 and UBUNTU not in p1, p1[:120])
        AppSettings.update(group_styles={"A": {"color": "#e74856", "scheme": ""}})
        p1 = SshLauncher._console_preamble("p1")
        check("PROD in a group without a scheme keeps the PROD scheme",
              UBUNTU in p1 and CAMPBELL not in p1, p1[:120])
        AppSettings.update(group_styles={"A": {"color": "#e74856", "scheme": "Campbell"},
                                         "B": {"color": "", "scheme": "Vintage"}})
        p1 = SshLauncher._console_preamble("p1")
        check("PROD keeps the banner", "PRODUZIONE - p1" in p1 and "WindowTitle='[PROD] p1'" in p1)
        AppSettings.update(prod_console_theme="Nessuno")
        p1 = SshLauncher._console_preamble("p1")
        AppSettings.update(group_styles={"A": {"color": "#e74856", "scheme": ""}})
        check("PROD with 'Nessuno' and no group scheme: banner, no scheme",
              "]11;" not in SshLauncher._console_preamble("p1")
              and "PRODUZIONE" in SshLauncher._console_preamble("p1"))
        AppSettings.update(group_styles={"A": {"color": "#e74856", "scheme": "Campbell"}})
        AppSettings.update(prod_console_theme="Ubuntu-ColorScheme")
        AppSettings.update(group_styles={"A": {"color": "#e74856", "scheme": "Nope"}})
        check("an unknown scheme leaves the console as it is",
              SshLauncher._console_preamble("t1") == "$Host.UI.RawUI.WindowTitle='[TEST] t1'; ")
        AppSettings.update(host_groups={"G1": ["t1"], "G2": ["t1"]},
                           group_styles={"G1": {"color": "", "scheme": "Vintage"},
                                         "G2": {"color": "", "scheme": "Campbell"}})
        first = SshLauncher._console_preamble("t1")
        check("a host in several groups: the first one with a scheme wins",
              VINTAGE in first and CAMPBELL not in first)
    finally:
        SshLauncher.environment_of = real
    src = Path(sys.modules[SshLauncher.__module__].__file__).read_text(encoding="utf-8")
    check("hidden launches keep no preamble", "if not hidden:" in src)

    # tab colour
    base = ["powershell", "-NoExit", "-Command", "x"]
    red = tt.PROD_TAB_COLOR

    def colour(argv):
        return argv[argv.index("--tabColor") + 1] if "--tabColor" in argv else None
    check("TEST tab takes the group colour (lower case, #RGB expanded)",
          colour(tt.build_wt_command("wt.exe", "w", "[TEST] h", "TEST", base, "#E74856")) == "#e74856"
          and colour(tt.build_wt_command("wt.exe", "w", "t", "TEST", base, "#f00")) == "#ff0000")
    check("PROD tab takes the group colour, red when the group has none",
          colour(tt.build_wt_command("wt.exe", "w", "[PROD] h", "PROD", base, "#00ff00")) == "#00ff00"
          and colour(tt.build_wt_command("wt.exe", "w", "[PROD] h", "PROD", base)) == red)
    check("no colour, or an invalid one: no --tabColor",
          colour(tt.build_wt_command("wt.exe", "w", "t", "TEST", base)) is None
          and colour(tt.build_wt_command("wt.exe", "w", "t", "TEST", base, "red")) is None
          and colour(tt.build_wt_command("wt.exe", "w", "t", "TEST", base, "")) is None)
    check("an old call (no colour) behaves as before",
          tt.build_wt_command("wt.exe", "w", "[PROD] h", "PROD", base)[:7]
          == ["wt.exe", "-w", "w", "new-tab", "--title", "[PROD] h", "--suppressApplicationTitle"])
    seen = []
    tt.launch_tab("h", "TEST", "tabs_env", "ssh h", popen=lambda argv: seen.append(argv),
                  find=lambda m: 4242, wt_exe="wt.exe", tab_color="#3a96dd")
    check("launch_tab passes the colour on", seen and colour(seen[0]) == "#3a96dd", str(seen))

    # _launch hands the group colour of the host to launch_tab
    calls = []
    real_tab, real_env = tt.launch_tab, SshLauncher.environment_of
    tt.launch_tab = lambda name, env, mode, command, **kw: calls.append((name, env, mode, kw)) or 4242
    SshLauncher.environment_of = staticmethod(lambda n: envs.get(n))
    try:
        AppSettings.update(terminal_mode="tabs_env", host_groups={"A": ["t1", "p1"]},
                           group_styles={"A": {"color": "#e74856", "scheme": ""}})
        SshLauncher._launch("t1", secrets=[], keepalive=False, register=False)
        SshLauncher._launch("free", secrets=[], keepalive=False, register=False)
        check("_launch gives launch_tab the colour of the host's group",
              calls[0][3] == {"tab_color": "#e74856"} and calls[1][3] == {"tab_color": None}, str(calls))
    finally:
        tt.launch_tab, SshLauncher.environment_of = real_tab, real_env
        AppSettings.update(terminal_mode="separate", host_groups={}, group_styles={})


def test_dialog():
    print("\n[7] Settings dialog (built hidden, nothing is shown)")
    from ssh_connection.gui import scheme_widgets, theme
    from ssh_connection.gui.search_dialog import SearchPopup
    from ssh_connection.gui.settings_dialog import SettingsDialog
    from ssh_connection.gui.theme import px

    cfg = TMP / "ssh_config"
    cfg.write_text("Host a1\n  HostName x\nHost a2\n  HostName y\n", encoding="utf-8")
    creds = TMP / "settings.xml"
    ConfigLoader.save_maven_credentials("u", "p", creds)
    real_path = ConfigLoader.maven_settings_path
    ConfigLoader.maven_settings_path = staticmethod(lambda: creds)
    AppSettings.update(host_groups={"Settle": ["a1"], "Web": []},
                       group_styles={"Settle": {"color": "#e74856", "scheme": "Campbell"}},
                       color_schemes={"Mio": good("Mio")}, prod_console_theme="Mio")
    hosts = [("TEST", ["a1", "a2"])]
    popup = SearchPopup(host_provider=lambda: hosts, on_select=lambda h: None)
    popup.start()
    done = threading.Event()
    out = {}

    def on_ui(fn):
        def wrapped():
            try:
                fn()
            except Exception:
                import traceback
                traceback.print_exc()
                out["exception"] = True
            finally:
                done.set()
        done.clear()
        popup.run_on_ui(wrapped)
        return done.wait(15)

    dlg = SettingsDialog(ui_host=popup, host_provider=lambda: hosts, version="9",
                         on_save=lambda v: None, ssh_config_path=cfg)
    try:
        dlg.prewarm()

        def load():
            dlg._load_values()
            g = dlg
            out["title"] = g._var_style_title.get()
            out["color"], out["scheme"] = g._group_color.get(), g._group_scheme.get()
            out["label"] = g._group_scheme.combo.get()
            out["prod"] = (g._var_prod_theme.get(), g._prod_picker.combo.get())
            out["dot"] = [g._group_list.tree.item(i, "image") for i in ("0", "1")]
            out["info"] = g._var_schemes_info.get()
            out["preview_items"] = len(g._group_scheme.preview.find_all())
            out["enabled"] = str(g._group_scheme.combo.cget("state"))
        on_ui(load)
        check("the style editor shows the selected group", out["title"] == "Aspetto del gruppo Settle"
              and out["color"] == "#e74856" and out["scheme"] == "Campbell", str(out))
        check("the combo shows the scheme (with its origin once there are several)",
              out["label"].startswith("Campbell"), out["label"])
        check("the PROD picker holds the saved scheme, imported ones carry their origin",
              out["prod"][0] == "Mio" and "Importati" in out["prod"][1], str(out["prod"]))
        check("each group has a dot in the list (an empty one keeps the text aligned)",
              all(out["dot"]), str(out["dot"]))
        check("the preview is drawn", out["preview_items"] > 16, str(out["preview_items"]))
        check("the info line counts the schemes and the imported ones",
              "schemi" in out["info"] and "Importati da te: 1" in out["info"], out["info"])

        def pick_web_and_edit():
            g = dlg
            g._group_list.selection_set(1)
            g._refresh_group_hosts()              # what the selection event does
            out["web"] = (g._group_color.get(), g._group_scheme.get(), g._var_style_title.get())
            g._group_color.set("#3a96dd", notify=True)
            out["after_color"] = dict(g._group_styles["Web"])
            out["selected"] = g._selected_group()
            g._group_scheme.set("Vintage", notify=True)
            out["after_scheme"] = dict(g._group_styles["Web"])
            g._group_color.set("#111111")          # a programmatic set never writes back
            out["silent"] = dict(g._group_styles["Web"])
            g._group_color.var.set("#f00")         # typing a valid hex
            out["typed"] = dict(g._group_styles["Web"])
            g._group_color.var.set("#zz")          # typing nonsense changes nothing
            out["typed_bad"] = (dict(g._group_styles["Web"]), str(g._group_color.entry.cget("fg")))
            g._group_color.var.set("#ff00")        # half-typed: still nothing
            out["typed_half"] = dict(g._group_styles["Web"])
        on_ui(pick_web_and_edit)
        check("a group without style starts empty", out["web"] == ("", "", "Aspetto del gruppo Web"),
              str(out["web"]))
        check("choosing a colour writes it to the working copy and keeps the selection",
              out["after_color"] == {"color": "#3a96dd", "scheme": ""} and out["selected"] == "Web")
        check("choosing a scheme writes it too",
              out["after_scheme"] == {"color": "#3a96dd", "scheme": "Vintage"})
        check("a programmatic set does not write back", out["silent"] == out["after_scheme"])
        check("typing a valid hex applies it (#RGB expanded)", out["typed"]["color"] == "#ff0000",
              str(out["typed"]))
        check("an invalid hex changes nothing and turns the field red",
              out["typed_bad"][0]["color"] == "#ff0000"
              and out["typed_bad"][1] == theme.color("error"), str(out["typed_bad"]))
        check("a half-typed hex changes nothing", out["typed_half"]["color"] == "#ff0000")

        def clear_and_rename():
            g = dlg
            g._group_color.set("", notify=True)
            g._group_scheme.set("", notify=True)
            out["cleared"] = "Web" in g._group_styles
            g._group_color.set("#00b294", notify=True)
            g._rename_group_to("Web", "Sito")
            out["renamed"] = (list(g._group_styles), g._group_styles.get("Sito"))
            g._group_styles["Gone"] = {"color": "#fff", "scheme": ""}      # a stale entry
            values, error = g.collect()
            out["collect"] = (values["group_styles"], values["color_schemes"], values["host_groups"],
                              error)
            g._remove_group("Sito")
            out["removed"] = sorted(g._group_styles)
        on_ui(clear_and_rename)
        check("clearing both fields removes the style", out["cleared"] is False)
        check("renaming a group moves its style",
              out["renamed"][1] == {"color": "#00b294", "scheme": ""} and "Web" not in out["renamed"][0],
              str(out["renamed"]))
        check("collect() writes the styles of existing groups only, and the imported schemes",
              set(out["collect"][0]) == {"Settle", "Sito"} and "Gone" not in out["collect"][0]
              and list(out["collect"][1]) == ["Mio"] and out["collect"][3] is None, str(out["collect"]))
        check("deleting a group removes its style", out["removed"] == ["Gone", "Settle"], str(out["removed"]))

        def schemes():
            g = dlg
            g._load_values()
            text = json.dumps([good("Campbell", background="#010203"), good("Fresh"),
                               dict(good("Broken"), red="x")])
            res = g._import_from_text(text)
            out["res"] = (list(res.schemes), res.renamed, len(res.errors))
            out["stored"] = sorted(g._color_schemes)
            out["values"] = list(g._prod_picker.combo["values"])
            out["group_values"] = list(g._group_scheme.combo["values"])
            res2 = g._import_from_text("{ nope")
            out["bad_import"] = (list(res2.schemes), len(res2.errors), sorted(g._color_schemes))
            g._drop_imported(["Mio"])
            out["dropped"] = sorted(g._color_schemes)
            out["prod_value"] = g._var_prod_theme.get()
            out["prod_label"] = g._prod_picker.combo.get()
            out["prod_collect"] = g.collect()[0]["prod_console_theme"]
            out["prod_preview"] = len(g._prod_picker.preview.find_all())
        on_ui(schemes)
        check("import adds the good schemes to the working copy, renames a clash, reports the bad one",
              out["res"] == (["Campbell (importato)", "Fresh"],
                             [("Campbell", "Campbell (importato)")], 1)
              and out["stored"] == ["Campbell (importato)", "Fresh", "Mio"], str(out))
        check("the pickers offer the new schemes at once",
              any(v.startswith("Fresh") for v in out["values"])
              and any(v.startswith("Fresh") for v in out["group_values"]))
        check("a refused import leaves the working copy alone",
              out["bad_import"][0] == [] and out["bad_import"][1] == 1
              and out["bad_import"][2] == ["Campbell (importato)", "Fresh", "Mio"])
        check("removing an imported scheme takes it out of the working copy",
              out["dropped"] == ["Campbell (importato)", "Fresh"])
        check("a scheme in use that is no longer in the catalogue stays selected, flagged, and saved",
              out["prod_value"] == "Mio" and "non trovato" in out["prod_label"]
              and out["prod_collect"] == "Mio", str((out["prod_value"], out["prod_label"])))
        check("the preview explains it instead of showing colours", out["prod_preview"] == 2,
              str(out["prod_preview"]))

        def stage():
            g = dlg
            g._stage_preferences({
                "color_schemes": {"Staged": good("Staged")},
                "group_styles": {"Settle": {"color": "#0063b1", "scheme": "Staged"}},
                "host_groups": {"Settle": ["a1"]},
                "prod_console_theme": "Staged"})
            out["staged"] = (sorted(g._color_schemes), dict(g._group_styles),
                             g._var_prod_theme.get(), g._group_scheme.get(), g._group_color.get())
        on_ui(stage)
        check("importing a backup stages the schemes, the styles and the PROD scheme",
              out["staged"] == (["Staged"], {"Settle": {"color": "#0063b1", "scheme": "Staged"}},
                                "Staged", "Staged", "#0063b1"), str(out["staged"]))

        def widgets_logic():
            g = dlg
            p = g._prod_picker
            changes = []
            p.on_change = changes.append
            p.set("Staged")
            out["silent_pick"] = list(changes)
            p.combo.current(1)
            p._picked()
            out["picked"] = (list(changes), p.get())
            p.set("")
            out["to_none"] = (p.get(), p.combo.get())
            c = scheme_widgets.ColorPicker(g._top, on_change=changes.append)
            changes.clear()
            c._click(types.SimpleNamespace(x=px(4) + 2 * (c._d + c._gap) + 3))
            out["swatch"] = (c.get(), list(changes))
            c.enable(False)
            c._click(types.SimpleNamespace(x=px(4)))
            out["disabled_click"] = c.get()
            c.enable(True)
            c.set("#123456", notify=True)
            out["custom_chip"] = len(c._items()) == len(c._colors) + 1
            c.destroy()
        on_ui(widgets_logic)
        check("a programmatic set of a picker does not notify", out["silent_pick"] == [])
        check("picking in the combo notifies once with the scheme name",
              len(out["picked"][0]) == 1 and out["picked"][0][0] == out["picked"][1] != "Staged",
              str(out["picked"]))
        check("setting no scheme shows the 'none' choice",
              out["to_none"][0] == ct.NO_THEME or out["to_none"][0] == "", str(out["to_none"]))
        check("a click on a swatch picks that colour, once",
              out["swatch"] == (scheme_widgets.GROUP_COLORS[2], [scheme_widgets.GROUP_COLORS[2]]),
              str(out["swatch"]))
        check("a disabled colour picker ignores clicks", out["disabled_click"] == scheme_widgets.GROUP_COLORS[2])
        check("a custom colour gets its own chip", out["custom_chip"])

        def geometry():
            g = dlg
            g._top.update_idletasks()
            foot = g._error_label.master
            side = g._sidebar.winfo_reqwidth()
            pad_x, pad_y = 2 * int(g._content.cget("padx")), 2 * int(g._content.cget("pady"))
            out["geo"] = dict(
                height=g.DEFAULT_SIZE[1] - foot.winfo_reqheight() - pad_y,
                default_w=g.DEFAULT_SIZE[0] - side - pad_x, min_w=g.MIN_SIZE[0] - side - pad_x,
                groups=(g._pages["groups"].winfo_reqwidth(), g._pages["groups"].winfo_reqheight()),
                appearance=(g._pages["appearance"].winfo_reqwidth(),
                            g._pages["appearance"].winfo_reqheight()))
        on_ui(geometry)
        geo = out["geo"]
        check("the Gruppi page (lists, buttons and style editor) fits the default window height",
              geo["groups"][1] <= geo["height"], str(geo))
        check("the Gruppi page fits the width of the smallest window",
              geo["groups"][0] <= geo["min_w"], str(geo))
        check("the Aspetto page fits the width of the default window",
              geo["appearance"][0] <= geo["default_w"], str(geo))
        check("the Aspetto page fits the default window height",
              geo["appearance"][1] <= geo["height"], str(geo))
        check("no exception in the Tk thread", "exception" not in out)
    finally:
        ConfigLoader.maven_settings_path = real_path
        popup.stop()


def real_source_files():
    return REAL_SOURCES()


REAL_SOURCES = ct.source_files


def main():
    AppSettings.path = TMP / "prefs.json"
    try:
        test_jsonc()
        test_catalog()
        test_import()
        test_osc()
        test_settings()
        test_preamble_and_tabs()
        test_dialog()
    finally:
        ct.source_files = REAL_SOURCES
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed", flush=True)
    # Tk objects of the stopped popup thread would block a normal interpreter exit.
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
