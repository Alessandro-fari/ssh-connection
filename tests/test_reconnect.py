#!/usr/bin/env python3
"""
Tests for the automatic reconnection: the pure decision and backoff
(ssh/reconnect_policy.py) and its wiring in the session monitor. Reopening is
replaced by a fake, so no ssh is ever started and no window opens.

Run:  py tests/test_reconnect.py
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection import notifications
from ssh_connection.config.app_settings import AppSettings
from ssh_connection.ssh.reconnect_policy import ReconnectState, reconnect_decision
from ssh_connection.ssh.session_monitor import SessionMonitor

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    print(f"  {'OK' if condition else 'FAIL'}  {name}  {'' if condition else detail}")


def wait_until(pred, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def decide(**over):
    args = dict(host="app01", env="TEST", code=255, hidden=False, console_alive=True,
                expected=False, init_busy=False, enabled=True)
    args.update(over)
    return reconnect_decision(**args)[0]


def test_decision():
    print("\n[1] Which drops qualify")
    check("network drop of a TEST host", decide())
    check("not when exit was ours", not decide(expected=True))
    check("not while an Init runs", not decide(init_busy=True))
    check("not for hidden Init sessions", not decide(hidden=True))
    check("not if the user closed the window", not decide(console_alive=False))
    check("not for a normal logout (0)", not decide(code=0))
    check("not for other exit codes", not decide(code=1))
    check("never for a jump host (2FA)", not decide(host="login_test")
          and not decide(host="LOGIN_PROD", env="PROD"))
    check("not for an unknown environment", not decide(env=None))
    check("not when the option is off", not decide(enabled=False))


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_state():
    print("\n[2] Backoff and pacing")
    clk = _Clock()
    st = ReconnectState(clk)
    check("one cycle at a time per host", st.begin("a", 0) and not st.begin("a", 0))
    check("another host is independent", st.begin("b", 0))
    delays = [st.next_delay("a") for _ in range(st.max_attempts)]
    check("exponential backoff", delays == list(ReconnectState.BACKOFF), str(delays))
    check("increasing", all(x < y for x, y in zip(delays, delays[1:])))
    check("gives up after the ceiling", st.next_delay("a") is None)
    check("attempts counted", st.attempts("a") == st.max_attempts)
    st.end("a")
    check("a new cycle after end() still refuses (used up)",
          st.begin("a", 5) and st.next_delay("a") is None)
    st.end("a")
    check("a stable session resets the count", st.begin("a", ReconnectState.STABLE_SECONDS)
          and st.next_delay("a") == ReconnectState.BACKOFF[0])
    st.end("a")
    for _ in range(st.max_attempts):
        st.next_delay("a")
    check("exhausted again", st.next_delay("a") is None)
    clk.t += ReconnectState.GIVEUP_COOLDOWN + 1
    check("the cool-down resets it", st.next_delay("a") == ReconnectState.BACKOFF[0])
    check("a notice is due once per window", st.notice_due("k") and not st.notice_due("k"))
    clk.t += ReconnectState.NOTICE_WINDOW + 1
    check("and again after the window", st.notice_due("k"))


class _Sess:
    """What _on_ssh_exit reads of a session."""

    def __init__(self, host, code=255, hidden=False, age=0.0, console_pid=None):
        self.host = host
        self.hidden = hidden
        # a live process: the console "is open" (never the test itself: a hidden
        # session's console is killed by the monitor)
        self.console_pid = console_pid or os.getpid()
        self.ssh_pid = 0
        self.started = time.monotonic() - age
        self._code = code

    def exit_code(self):
        return self._code


class _FastState(ReconnectState):
    BACKOFF = (0.02, 0.02, 0.02)


def make_monitor(env="TEST", results=(True,)):
    mon = SessionMonitor()
    mon.reconnect_state = _FastState()
    mon._env_of = lambda host: env
    mon.jump_check = lambda host: True
    calls = []
    outcomes = list(results)

    def reconnector(host):
        calls.append(host)
        return outcomes.pop(0) if outcomes else False

    mon.reconnector = reconnector
    return mon, calls


def test_monitor():
    print("\n[3] Wiring in the session monitor")
    AppSettings.path = Path(tempfile.mkdtemp(prefix="sshcm-reco-")) / "prefs.json"
    got = []
    notifications.set_sink(lambda t, m: got.append((t, m)))

    mon, calls = make_monitor(results=(False, True))
    mon._on_ssh_exit(_Sess("app01"))
    check("TEST drop announces the automatic reconnection",
          got and "Riconnessione automatica" in got[0][1], str(got))
    check("retried until it worked", wait_until(lambda: calls == ["app01", "app01"]), str(calls))
    check("success notified", wait_until(lambda: any("riconnesso" in m for _, m in got)), str(got))
    check("cycle closed", wait_until(lambda: not mon.reconnect_state.busy("app01")))

    got.clear()
    mon, calls = make_monitor(results=())
    mon._on_ssh_exit(_Sess("app02"))
    check("gives up after the attempts",
          wait_until(lambda: any("rinuncio" in m for _, m in got)), str(got))
    check("no more attempts than the ceiling", len(calls) == mon.reconnect_state.max_attempts,
          str(calls))

    got.clear()
    mon, calls = make_monitor(env="PROD")
    mon._on_ssh_exit(_Sess("db01"))
    time.sleep(0.2)
    check("PROD is off by default: classic notice only",
          calls == [] and len(got) == 1 and "Riconnessione automatica" not in got[0][1], str(got))
    AppSettings.update(auto_reconnect={"PROD": True})
    got.clear()
    mon._on_ssh_exit(_Sess("db01"))
    check("PROD reconnects when the user turns it on", wait_until(lambda: calls == ["db01"]), str(calls))
    AppSettings.update(auto_reconnect={"PROD": False})

    got.clear()
    mon, calls = make_monitor()
    mon._on_ssh_exit(_Sess("login_test"))
    time.sleep(0.2)
    check("jump host: no automatic reopening, says to run Init",
          calls == [] and len(got) == 1 and "Rilancia Init TEST" in got[0][1], str(got))

    got.clear()
    mon, calls = make_monitor()
    mon._on_ssh_exit(_Sess("app03", code=0))
    victim = subprocess.Popen(["ping", "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    mon._on_ssh_exit(_Sess("app03", hidden=True, console_pid=victim.pid))
    time.sleep(0.2)
    check("normal logout and hidden sessions: nothing", calls == [], str(calls))
    victim.kill()

    got.clear()
    mon, calls = make_monitor()
    mon.auto_reconnect = False
    mon._on_ssh_exit(_Sess("app04"))
    time.sleep(0.2)
    check("monitor switch off", calls == [])

    got.clear()
    mon, calls = make_monitor(results=(True,))
    mon._on_ssh_exit(_Sess("app05"))
    mon._on_ssh_exit(_Sess("app05"))
    check("the same drop starts one cycle only", wait_until(lambda: len(calls) >= 1)
          and (time.sleep(0.2) or len(calls) == 1), str(calls))

    got.clear()
    mon, calls = make_monitor()
    mon.jump_check = lambda host: False
    mon._on_ssh_exit(_Sess("app06"))
    mon._on_ssh_exit(_Sess("app07"))
    time.sleep(0.4)
    notes = [m for _, m in got if "jump host non è attivo" in m]
    check("jump host down: no attempt, one notice for the environment",
          calls == [] and len(notes) == 1 and "Init TEST" in notes[0], str(got))

    got.clear()
    mon, calls = make_monitor(results=(True,))
    check("manual reconnect starts", mon.reconnect("app08"))
    check("manual reconnect ran", wait_until(lambda: calls == ["app08"]), str(calls))
    check("and said so", wait_until(lambda: any("riconnesso" in m for _, m in got)), str(got))
    mon.reconnect_state.begin("app09", 0)
    check("manual reconnect refused while one is running", not mon.reconnect("app09"))
    notifications.set_sink(None)


def main():
    test_decision()
    test_state()
    test_monitor()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
