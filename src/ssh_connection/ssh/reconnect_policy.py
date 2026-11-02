"""
When and how often a dropped ssh session is reopened by itself (pure logic,
no I/O: the clock is injectable, so it is testable without waiting).

`reconnect_decision` says whether a given exit qualifies at all;
`ReconnectState` paces the attempts of every host: exponential backoff, one
cycle at a time per host, a ceiling on the attempts and no endless loop.

The attempt counter is kept across cycles on purpose: a host that connects
and drops again a minute later must not be reopened forever. It starts over
only when the dropped session had been stable (STABLE_SECONDS) or after a
GIVEUP_COOLDOWN of silence.
"""

import threading
import time
from typing import Callable, Dict, Optional, Tuple

SSH_ERROR_EXIT = 255


def reconnect_decision(*, host: str, env: Optional[str], code: Optional[int],
                       hidden: bool, console_alive: bool, expected: bool,
                       init_busy: bool, enabled: bool) -> Tuple[bool, str]:
    """(reconnect?, reason). Only an unexpected network drop (ssh exit 255) of a
    visible, still open, non-jump session in an environment that has the option
    on. A jump host (login*) is never reopened by itself: its login needs a 2FA
    token typed by someone."""
    if expected:
        return False, "chiusura voluta dall'applicazione"
    if init_busy:
        return False, "Init in corso"
    if hidden:
        return False, "sessione nascosta di Init: si rilancia Init"
    if not console_alive:
        return False, "finestra chiusa dall'utente"
    if code != SSH_ERROR_EXIT:
        return False, "uscita normale"
    if host.lower().startswith("login"):
        return False, "il jump host richiede il token 2FA"
    if env is None:
        return False, "ambiente sconosciuto"
    if not enabled:
        return False, f"riconnessione automatica spenta per {env}"
    return True, ""


class ReconnectState:
    """Per-host pacing of the automatic reconnections."""

    BACKOFF = (5.0, 15.0, 45.0, 120.0)      # wait before attempt 1, 2, 3, 4
    STABLE_SECONDS = 600.0                  # a session this old drops "fresh"
    GIVEUP_COOLDOWN = 900.0                 # silence after which the count resets
    NOTICE_WINDOW = 120.0                   # same notice at most once per window

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: Dict[str, int] = {}
        self._last: Dict[str, float] = {}
        self._busy: set = set()
        self._notices: Dict[str, float] = {}

    @property
    def max_attempts(self) -> int:
        return len(self.BACKOFF)

    def attempts(self, host: str) -> int:
        with self._lock:
            return self._attempts.get(host, 0)

    def begin(self, host: str, session_age: float) -> bool:
        """Start a reconnection cycle for `host`. False when one is already
        running (the same drop must not start two)."""
        with self._lock:
            if host in self._busy:
                return False
            if session_age >= self.STABLE_SECONDS:
                self._attempts[host] = 0
            self._busy.add(host)
            return True

    def next_delay(self, host: str) -> Optional[float]:
        """Consume one attempt: seconds to wait before it, or None when the
        attempts are used up (the cycle should give up)."""
        with self._lock:
            now = self._clock()
            if now - self._last.get(host, now) > self.GIVEUP_COOLDOWN:
                self._attempts[host] = 0
            n = self._attempts.get(host, 0)
            if n >= self.max_attempts:
                return None
            self._attempts[host] = n + 1
            self._last[host] = now
            return self.BACKOFF[n]

    def end(self, host: str) -> None:
        with self._lock:
            self._busy.discard(host)
            self._last[host] = self._clock()

    def busy(self, host: str) -> bool:
        with self._lock:
            return host in self._busy

    def notice_due(self, key: str) -> bool:
        """True the first time per NOTICE_WINDOW for `key` (e.g. several hosts
        of one environment all losing their jump host together)."""
        with self._lock:
            now = self._clock()
            if now - self._notices.get(key, -1e9) < self.NOTICE_WINDOW:
                return False
            self._notices[key] = now
            return True
