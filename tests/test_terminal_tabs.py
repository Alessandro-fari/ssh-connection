#!/usr/bin/env python3
"""
Tests for the Windows Terminal tabs (ssh/terminal_tabs.py): window names per
mode, the wt command line (the `;` escape!), finding the PowerShell PID by its
marker, and the fallbacks. All logic tests use fakes: no window is opened.

`--real` also opens ONE harmless tab of Windows Terminal (a PowerShell asking
`Password:` for a made-up value) and checks that the console injector can read
and type into it — the vital property of the tab mode. It never connects
anywhere and uses no real credential.

Run:  py tests/test_terminal_tabs.py [--real]
"""

import subprocess
import sys
import tempfile
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config.app_settings import AppSettings
from ssh_connection.ssh import terminal_tabs as tt

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    print(f"  {'OK' if condition else 'FAIL'}  {name}  {'' if condition else detail}")


def test_names():
    print("\n[1] Window names and titles")
    check("separate mode has no window", tt.window_name("separate", "TEST") is None)
    check("tabs_env: TEST window", tt.window_name("tabs_env", "TEST") == "sshcm-test")
    check("tabs_env: PROD window", tt.window_name("tabs_env", "PROD") == "sshcm-prod")
    check("tabs_env: no environment", tt.window_name("tabs_env", None) == "sshcm-other")
    check("tabs_all: one window", tt.window_name("tabs_all", "TEST") == "sshcm-all"
          and tt.window_name("tabs_all", "PROD") == "sshcm-all")
    check("title carries environment and host",
          tt.tab_title("stlit1tf01", "TEST") == "[TEST] stlit1tf01"
          and tt.tab_title("x", None) == "x")


def test_command_line():
    print("\n[2] wt command line")
    check("; is escaped for wt", tt.escape_wt("a; b;c") == "a\\; b\\;c")
    cmd = tt.with_marker("$Host.UI.RawUI.WindowTitle='x'; & ssh h", "sshcm-abc")
    check("marker is the first statement",
          cmd.startswith("$env:SSHCM_TAG='sshcm-abc'; "), cmd)
    argv = tt.build_wt_command("wt.exe", "sshcm-test", "[TEST] h", "TEST",
                               ["powershell", "-NoExit", "-Command", cmd])
    check("window and new-tab", argv[:4] == ["wt.exe", "-w", "sshcm-test", "new-tab"], str(argv))
    check("title passed", argv[argv.index("--title") + 1] == "[TEST] h")
    check("remote prompt cannot rename the tab", "--suppressApplicationTitle" in argv)
    check("TEST tab has no colour", "--tabColor" not in argv)
    prod = tt.build_wt_command("wt.exe", "sshcm-prod", "[PROD] h", "PROD", ["powershell"])
    check("PROD tab is coloured", prod[prod.index("--tabColor") + 1] == tt.PROD_TAB_COLOR)
    line = subprocess.list2cmdline(argv)
    bare = line.replace("\\;", "")
    check("no bare ; reaches wt (it would split the command)", ";" not in bare, line)
    check("escaped ; survive the Windows quoting", line.count("\\;") == 2, line)


def test_find_pid():
    print("\n[3] Finding the PowerShell of the tab")
    now = [0.0]
    polls = [0]

    def clock():
        return now[0]

    def sleep(s):
        now[0] += s

    def shells_late():
        polls[0] += 1
        out = [(10, "powershell"), (11, "powershell -Command $env:SSHCM_TAG='sshcm-other'")]
        if polls[0] >= 4:
            out.append((42, "powershell -NoExit -Command $env:SSHCM_TAG='sshcm-mine'; ssh h"))
        return out

    check("found once it appears",
          tt.find_shell_pid("sshcm-mine", 5, shells_late, clock, sleep) == 42)
    check("polled until then", polls[0] == 4, str(polls[0]))
    now[0] = 0.0
    check("other markers do not match",
          tt.find_shell_pid("sshcm-none", 1, lambda: [(1, "x sshcm-other")], clock, sleep) is None)
    check("gives up after the timeout", now[0] >= 1.0, str(now[0]))


def test_launch_tab():
    print("\n[4] launch_tab and its fallbacks")
    calls = {}

    def popen(argv):
        calls["argv"] = argv

    def find(marker):
        calls["marker"] = marker
        return 777

    pid = tt.launch_tab("h", "TEST", "tabs_env", "ssh h", popen=popen, find=find, wt_exe="wt.exe")
    check("returns the PID found", pid == 777)
    check("marker reached the shell command", calls["marker"] in calls["argv"][-1], str(calls["argv"]))
    check("window chosen from the mode", calls["argv"][2] == "sshcm-test")
    check("separate mode: no tab", tt.launch_tab("h", "TEST", "separate", "x", popen=popen,
                                                 find=find, wt_exe="wt.exe") is None)
    real_exe = tt.wt_executable
    tt.wt_executable = lambda: None
    try:
        check("no wt.exe: falls back", tt.launch_tab("h", "TEST", "tabs_all", "x",
                                                     popen=popen, find=find) is None)
    finally:
        tt.wt_executable = real_exe

    def boom(argv):
        raise OSError("no wt")

    check("wt fails to start: falls back",
          tt.launch_tab("h", "TEST", "tabs_all", "x", popen=boom, find=find, wt_exe="wt.exe") is None)
    check("shell never found: falls back",
          tt.launch_tab("h", "TEST", "tabs_all", "x", popen=popen,
                        find=lambda m: None, wt_exe="wt.exe") is None)


def test_setting():
    print("\n[5] terminal_mode preference")
    AppSettings.path = Path(tempfile.mkdtemp(prefix="sshcm-tabs-")) / "prefs.json"
    check("default is separate windows", AppSettings.get("terminal_mode") == "separate")
    AppSettings.update(terminal_mode="tabs_env")
    check("tabs_env accepted", AppSettings.get("terminal_mode") == "tabs_env")
    AppSettings.update(terminal_mode="nonsense")
    check("junk falls back to default", AppSettings.get("terminal_mode") == "separate")


def test_real():
    print("\n[6] REAL tab of Windows Terminal (harmless Password prompt)")
    import time
    import psutil
    from ssh_connection.ssh.console_injector import ConsoleInjector
    if tt.wt_executable() is None:
        check("wt.exe present", False, "wt.exe not found")
        return
    cmd = ("$r = Read-Host 'finto password'; Write-Host ('RICEVUTO=' + $r); "
           "Start-Sleep 600")
    t0 = time.time()
    pid = tt.launch_tab("prova", "TEST", "tabs_env", cmd)
    check("PowerShell of the tab found", pid is not None, "launch_tab returned None")
    if pid is None:
        return
    try:
        print(f"      found PID {pid} in {time.time() - t0:.1f}s")
        parent = psutil.Process(pid).parent()
        check("hosted by WindowsTerminal", parent is not None
              and parent.name().lower() == "windowsterminal.exe", str(parent))
        ok = ConsoleInjector.inject_secrets(pid, ["VALORE-DI-PROVA"], timeout=15)
        check("inject_secrets answered the prompt in the tab", ok)
        time.sleep(1.0)
        tail = ConsoleInjector.peek_tail(pid, 4) or ""
        check("the value arrived in that console", "RICEVUTO=VALORE-DI-PROVA" in tail, tail)
    finally:
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass


def main():
    test_names()
    test_command_line()
    test_find_pid()
    test_launch_tab()
    test_setting()
    if "--real" in sys.argv:
        test_real()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
