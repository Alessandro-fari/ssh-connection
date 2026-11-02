"""
Terminals as tabs of Windows Terminal (preference `terminal_mode`).

'separate' (default) keeps one console window per host, as always. The tab
modes use `wt.exe -w <window> new-tab`, and a window name that is stable, so
every later tab of the same name lands in the same window:

  tabs_env  one window for TEST and one for PROD (`sshcm-test`, `sshcm-prod`)
  tabs_all  a single window for everything (`sshcm-all`)

Why this is more than a command line. The password injection and the tracking
(console_injector, connection_tracker, session_monitor) work on the PID of the
PowerShell that owns the console. `wt.exe` hands the request to the running
WindowsTerminal.exe and exits at once, so `Popen` returns the PID of a process
that is already gone and the PowerShell is a child of WindowsTerminal.exe, not
ours. We therefore put a unique marker (`$env:SSHCM_TAG='sshcm-...'`) at the
head of the PowerShell command and look for the process whose command line
carries it. AttachConsole / WriteConsoleInputW / ReadConsoleOutputCharacterW
work on a PowerShell hosted in a tab (ConPTY): verified on Windows 11 with a
Read-Host answered by the injector.

Pitfalls:
- `;` separates wt subcommands: inside an argument it must be written `\\;`
  (see escape_wt), otherwise the command is cut at the first `;`.
- The tab title is `[TEST] host` / `[PROD] host`, like the windows of the
  separate mode: it carries the host name (as in Tabby) and, in a single
  window with TEST and PROD tabs together, says at a glance where a tab points.
  `--suppressApplicationTitle` stops the remote prompt from renaming it.
- The tab colour (`--tabColor`) is red for PROD, always; for the other hosts it is
  the colour of their group, if it has one (`tab_color`, see AppSettings.resolved_style).
- Closing a tab kills the PowerShell: for the monitor it is a console that
  vanished, i.e. "closed by the user", exactly as a closed window.
- When wt cannot be used (missing, or the PowerShell never shows up) the caller
  falls back to a normal window: launch_tab() returns None.
"""

import logging
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from .console_themes import normalize_color

MARKER_VAR = "SSHCM_TAG"
SHELL_NAMES = ("powershell.exe", "pwsh.exe")
# Cold start of Windows Terminal can take several seconds; a tab of a running
# window shows up in about half a second.
FIND_TIMEOUT = 30.0
POLL_SECONDS = 0.1
PROD_TAB_COLOR = "#b00020"

MODES = ("separate", "tabs_env", "tabs_all")


def wt_executable() -> Optional[str]:
    """Full path of wt.exe (an App Execution Alias in WindowsApps), or None."""
    found = shutil.which("wt.exe")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        alias = Path(local) / "Microsoft" / "WindowsApps" / "wt.exe"
        if alias.exists():
            return str(alias)
    return None


def window_name(mode: str, env: Optional[str]) -> Optional[str]:
    """wt window the tab goes to, or None when the mode opens plain windows."""
    if mode == "tabs_all":
        return "sshcm-all"
    if mode == "tabs_env":
        return f"sshcm-{env.lower()}" if env in ("TEST", "PROD") else "sshcm-other"
    return None


def tab_title(name: str, env: Optional[str]) -> str:
    return f"[{env}] {name}" if env else name


def escape_wt(arg: str) -> str:
    """`;` is wt's subcommand separator: `\\;` passes a literal one."""
    return arg.replace(";", "\\;")


def new_marker() -> str:
    return "sshcm-" + uuid.uuid4().hex[:12]


def with_marker(command: str, marker: str) -> str:
    """PowerShell command with the marker as the first statement."""
    return f"$env:{MARKER_VAR}='{marker}'; {command}"


def build_wt_command(wt_exe: str, window: str, title: str, env: Optional[str],
                     shell_args: List[str], tab_color: Optional[str] = None) -> List[str]:
    """argv of `wt -w window new-tab ... shell_args` (shell_args = the shell and
    its own arguments, e.g. ['powershell', '-NoExit', '-Command', cmd]).
    `tab_color` (a valid #RGB / #RRGGBB, else ignored) colours the tab of a
    non-PROD host; PROD tabs are always red, whatever the group says."""
    argv = [wt_exe, "-w", window, "new-tab", "--title", escape_wt(title),
            "--suppressApplicationTitle"]
    if env == "PROD":
        argv += ["--tabColor", PROD_TAB_COLOR]
    elif normalize_color(tab_color):
        argv += ["--tabColor", normalize_color(tab_color, upper=False)]
    return argv + [escape_wt(a) for a in shell_args]


def running_shells() -> Iterable[Tuple[int, str]]:
    """(pid, command line) of every PowerShell now running."""
    import psutil
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info["name"] or "").lower() in SHELL_NAMES:
                yield proc.pid, " ".join(proc.cmdline())
        except psutil.Error:
            continue


def find_shell_pid(marker: str, timeout: float = FIND_TIMEOUT,
                   shells: Callable[[], Iterable[Tuple[int, str]]] = running_shells,
                   clock: Callable[[], float] = time.monotonic,
                   sleep: Callable[[float], None] = time.sleep) -> Optional[int]:
    """PID of the PowerShell whose command line carries `marker`, waiting for
    it to appear; None on timeout."""
    deadline = clock() + timeout
    while True:
        for pid, cmdline in shells():
            if marker in cmdline:
                return pid
        if clock() >= deadline:
            return None
        sleep(POLL_SECONDS)


def launch_tab(name: str, env: Optional[str], mode: str, command: str,
               popen: Callable = subprocess.Popen,
               find: Callable[..., Optional[int]] = find_shell_pid,
               wt_exe: Optional[str] = None,
               tab_color: Optional[str] = None) -> Optional[int]:
    """Open `command` (a PowerShell command) in a tab. Returns the PID of the
    PowerShell that owns the tab's console, or None when tabs cannot be used
    (the caller then opens a normal window)."""
    window = window_name(mode, env)
    exe = wt_exe or wt_executable()
    if window is None or exe is None:
        if window is not None:
            logging.warning("wt.exe not found: opening a normal window instead of a tab")
        return None
    marker = new_marker()
    argv = build_wt_command(exe, window, tab_title(name, env), env,
                            ["powershell", "-NoExit", "-Command",
                             with_marker(command, marker)], tab_color)
    try:
        popen(argv)
    except OSError as e:
        logging.warning(f"wt.exe failed to start ({e}): opening a normal window")
        return None
    pid = find(marker)
    if pid is None:
        logging.warning(f"Tab of {name} opened by wt but its PowerShell was not found")
        return None
    logging.info(f"Tab of {name} in window {window}: PowerShell PID {pid}")
    return pid
