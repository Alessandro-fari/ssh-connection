"""
Crash diagnostics: make an unexplained death of the process explainable.

The tray app can vanish without a Python traceback (a native fault in a ctypes
call, or Windows ending the process because a console it was attached to for a
password injection was closed). Nothing here changes behaviour; it only leaves
evidence:

- faulthandler writes the Python stacks of a native crash (access violation,
  abort) to ~/ssh_connection_crash.log;
- unhandled exceptions, in the main thread and in worker threads, go to the
  log instead of vanishing with the thread;
- every console control event Windows sends us (CTRL_CLOSE_EVENT when a console
  we are attached to is closed, CTRL_C, logoff, shutdown) is logged, then left
  to the default handler (the handler returns False);
- a normal exit logs a line: a log that ends WITHOUT it means the process was
  killed from outside or died natively.
"""

import atexit
import ctypes
import faulthandler
import logging
import sys
import threading
from ctypes import wintypes
from pathlib import Path

CRASH_LOG = Path.home() / "ssh_connection_crash.log"

CTRL_EVENTS = {
    0: "CTRL_C_EVENT",
    1: "CTRL_BREAK_EVENT",
    2: "CTRL_CLOSE_EVENT (a console we were attached to was closed)",
    5: "CTRL_LOGOFF_EVENT",
    6: "CTRL_SHUTDOWN_EVENT",
}

_installed = False
_keep = []     # the faulthandler file and the ctypes callback must stay alive


def describe_ctrl_event(event: int) -> str:
    return CTRL_EVENTS.get(event, f"console event {event}")


def _on_ctrl_event(event: int) -> bool:
    logging.warning("Console control event received: %s", describe_ctrl_event(event))
    return False        # not handled: the default behaviour is unchanged


def _log_exception(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        return
    logging.critical("Unhandled exception in the main thread", exc_info=(exc_type, exc, tb))


def _log_thread_exception(args) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread else "?"
    logging.critical("Unhandled exception in thread %s", name,
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def install(crash_log: Path = CRASH_LOG) -> None:
    """Idempotent. Never raises: diagnostics must not stop the app starting."""
    global _installed
    if _installed:
        return
    _installed = True
    try:
        fh = open(crash_log, "a", encoding="utf-8")
        fh.write(f"\n--- {Path(sys.argv[0]).name} started, PID {__import__('os').getpid()} ---\n")
        fh.flush()
        faulthandler.enable(file=fh, all_threads=True)
        _keep.append(fh)
    except Exception as e:
        logging.warning("faulthandler not enabled: %s", e)

    sys.excepthook = _log_exception
    threading.excepthook = _log_thread_exception
    atexit.register(lambda: logging.info("Process exiting normally (atexit)"))

    try:
        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        callback = handler_type(_on_ctrl_event)
        if ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True):
            _keep.append(callback)
        else:
            logging.warning("SetConsoleCtrlHandler failed: %s", ctypes.GetLastError())
    except Exception as e:
        logging.warning("console control handler not installed: %s", e)
    logging.info("Crash diagnostics on (native crashes -> %s)", crash_log)
