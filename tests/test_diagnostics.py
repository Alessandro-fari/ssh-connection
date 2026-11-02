#!/usr/bin/env python3
"""
Tests for the crash diagnostics: the evidence the app leaves when it dies.

The real hooks are never left installed in the test process: sys.excepthook,
threading.excepthook and faulthandler are restored at the end.

Run:  py tests/test_diagnostics.py
"""

import faulthandler
import logging
import shutil
import sys
import tempfile
import threading
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection import diagnostics

TMP = Path(tempfile.mkdtemp(prefix="sshcm-diag-"))
PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def messages(self, level=None):
        return [r.getMessage() for r in self.records if level is None or r.levelno == level]


def main():
    cap = Capture()
    root = logging.getLogger()
    root.addHandler(cap)
    root.setLevel(logging.DEBUG)
    real = (sys.excepthook, threading.excepthook)
    crash_log = TMP / "crash.log"
    try:
        print("\n[1] Console control events")
        check("CTRL_CLOSE_EVENT is named for what it means",
              "closed" in diagnostics.describe_ctrl_event(2))
        check("unknown events are still reported",
              diagnostics.describe_ctrl_event(99) == "console event 99")
        check("the handler logs the event and leaves it to the default handling",
              diagnostics._on_ctrl_event(2) is False
              and any("CTRL_CLOSE_EVENT" in m for m in cap.messages(logging.WARNING)))

        print("\n[2] Unhandled exceptions end up in the log")
        try:
            raise ValueError("boom")
        except ValueError:
            diagnostics._log_exception(*sys.exc_info())
        check("main-thread exception logged as critical with its traceback",
              any(r.levelno == logging.CRITICAL and r.exc_info for r in cap.records))
        before = len(cap.records)
        diagnostics._log_exception(KeyboardInterrupt, KeyboardInterrupt(), None)
        check("Ctrl+C is not reported as a crash", len(cap.records) == before)

        class Args:
            exc_type, exc_value, exc_traceback = RuntimeError, RuntimeError("t"), None
            thread = threading.current_thread()
        diagnostics._log_thread_exception(Args)
        check("worker-thread exception logged with the thread name",
              any("in thread" in m and threading.current_thread().name in m
                  for m in cap.messages(logging.CRITICAL)))

        print("\n[3] install()")
        diagnostics.install(crash_log)
        check("native crashes go to the crash log", faulthandler.is_enabled())
        check("the crash log records the start of this run",
              "started, PID" in crash_log.read_text(encoding="utf-8"))
        check("the hooks are installed",
              sys.excepthook is diagnostics._log_exception
              and threading.excepthook is diagnostics._log_thread_exception)
        check("the console handler stays alive (kept referenced)",
              len(diagnostics._keep) >= 2)
        n = len(diagnostics._keep)
        diagnostics.install(crash_log)
        check("install() is idempotent", len(diagnostics._keep) == n)
        check("install() says it is on",
              any("Crash diagnostics on" in m for m in cap.messages(logging.INFO)))

        bad = TMP / "no" / "such" / "dir" / "crash.log"
        diagnostics._installed = False
        try:
            diagnostics.install(bad)
            ok = True
        except Exception as e:
            ok = False
            print("   raised:", e)
        check("an unwritable crash log never stops the app from starting", ok)
    finally:
        sys.excepthook, threading.excepthook = real
        faulthandler.disable()
        root.removeHandler(cap)
        for fh in diagnostics._keep:
            try:
                fh.close()
            except Exception:
                pass
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
