"""
Background watchdog of the open SSH sessions, raising tray notifications for:

- connection_lost — an ssh process died on its own. Every terminal is
  `powershell -NoExit`, so the console outlives ssh: the monitor keeps a
  Win32 handle on each ssh.exe to read its exit code afterwards.
    * visible console: notify only on exit code 255 (ssh's own error code:
      network drop, ServerAlive timeout, connection reset). 0 / other codes
      are a normal logout; a vanished console means the user closed it.
    * hidden Init console: any exit is unexpected (the user cannot close
      it). The orphan console is killed, so the next Init starts clean.
    * exits we caused (kill_console / discard / shutdown) are skipped via
      connection_tracker.exit_was_expected().
- tunnel_lost — a LocalForward local port of a live session is not
  listening (any ssh.exe). Ports come from `ssh -G <host>`, which resolves
  wildcard Host blocks exactly like ssh does. Checked from the TCP table
  (psutil.net_connections) plus a bind probe on 127.0.0.1 for ports the
  table does not list (it can be incomplete), so no traffic ever reaches the
  remote DB/sshd.
  Reported when a port that was listening stops, or when a new session has
  not bound it within TUNNEL_GRACE seconds (typically "port already in use").
  A port is reported once until it recovers.

Automatic reconnection (preference `auto_reconnect`, per environment: TEST on,
PROD off). A visible session of a non-jump host that dropped with exit 255 and
whose window is still open is reopened by itself, with backoff (see
reconnect_policy). A jump host is never reopened by itself — its login needs a
2FA token — so the notice says to run Init again, and the targets that dropped
with it do not retry without it. `SessionMonitor.reconnect(host)` is the manual
version (a menu action can call it).

keepalive_failed is event-driven and lives in SshLauncher (it knows when
the keepalive command was sent).
"""

import ctypes
import ctypes.wintypes as wt
import logging
import socket
import subprocess
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

import psutil

from .. import notifications
from ..config.app_settings import AppSettings
from .reconnect_policy import ReconnectState, reconnect_decision
from .connection_tracker import exit_was_expected, is_ssh_process, kill_console, tracker
from .ssh_config_parser import SshConfigParser

kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.restype = wt.HANDLE

_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_OBJECT_0 = 0

SSH_ERROR_EXIT = 255


class _Session:
    """One ssh.exe running inside a tracked console."""

    def __init__(self, host: str, hidden: bool, console_pid: int, ssh_pid: int):
        self.host = host
        self.hidden = hidden
        self.console_pid = console_pid
        self.ssh_pid = ssh_pid
        self.started = time.monotonic()
        # Holding the handle keeps the exit code readable after ssh exits.
        self.handle = kernel32.OpenProcess(
            _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, ssh_pid)

    def exited(self) -> bool:
        if not self.handle:
            return not psutil.pid_exists(self.ssh_pid)
        return kernel32.WaitForSingleObject(self.handle, 0) == _WAIT_OBJECT_0

    def exit_code(self) -> Optional[int]:
        if not self.handle:
            return None
        code = wt.DWORD(0)
        if kernel32.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            return code.value
        return None

    def close(self) -> None:
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


class SessionMonitor:
    TICK_SECONDS = 3.0
    TUNNEL_CHECK_SECONDS = 10.0
    TUNNEL_GRACE = 30.0

    def __init__(self):
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sessions: Dict[int, _Session] = {}      # console pid -> session
        self._tunnels: Dict[int, dict] = {}            # local port -> state
        self._last_tunnel_check = 0.0
        self._forward_cache: Dict[str, Tuple[Optional[float], List[int]]] = {}
        # Automatic reconnection. `reconnector(host) -> bool` and
        # `jump_check(host) -> bool` default to SshLauncher; tests replace them.
        self.auto_reconnect = True
        self.reconnect_state = ReconnectState()
        self.reconnector = None
        self.jump_check = None

    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="SessionMonitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for s in self._sessions.values():
            s.close()
        self._sessions.clear()

    def _run(self) -> None:
        while not self._stop.wait(self.TICK_SECONDS):
            try:
                self.tick()
            except Exception as e:
                logging.error(f"Session monitor tick failed: {e}", exc_info=True)

    # ------------------------------------------------------------------

    @staticmethod
    def _entries() -> Dict[int, Tuple[str, bool]]:
        """console pid -> (host, hidden) for every console we launched."""
        out = {pid: (host, False) for host, pid in tracker.entries()}
        try:
            from .init_orchestrator import InitOrchestrator
            for host, pid in InitOrchestrator.hidden_entries():
                out[pid] = (host, True)
        except Exception as e:
            logging.debug(f"Init entries unavailable: {e}")
        return out

    @staticmethod
    def _ssh_child(console_pid: int) -> Optional[int]:
        try:
            for c in psutil.Process(console_pid).children(recursive=True):
                if is_ssh_process(c):
                    return c.pid
        except psutil.Error:
            pass
        return None

    def tick(self) -> None:
        entries = self._entries()

        # Consoles dropped from the registries (discarded, unregistered).
        for cpid in [c for c in self._sessions if c not in entries]:
            self._sessions.pop(cpid).close()

        exited: List[_Session] = []
        for cpid, (host, hidden) in entries.items():
            sess = self._sessions.get(cpid)
            if sess is None:
                ssh_pid = self._ssh_child(cpid)
                if ssh_pid:
                    self._sessions[cpid] = _Session(host, hidden, cpid, ssh_pid)
                continue
            sess.hidden = hidden
            if sess.exited():
                exited.append(self._sessions.pop(cpid))

        if exited:
            # When the user closes a window, ssh dies a moment before the
            # console: give the console time to go too before judging.
            time.sleep(1.0)
            for sess in exited:
                try:
                    self._on_ssh_exit(sess)
                finally:
                    sess.close()

        self._check_tunnels()

    # ------------------------------------------------------------------
    # connection_lost

    @staticmethod
    def _env_of(host: str) -> Optional[str]:
        for env, hosts in SshConfigParser.parse_ssh_config().items():
            if host in hosts:
                return env
        try:
            from .init_orchestrator import INIT_ENVS
            for env, cfg in INIT_ENVS.items():
                if host in cfg["targets"]:
                    return env
        except Exception:
            pass
        return None

    def _on_ssh_exit(self, sess: _Session) -> None:
        code = sess.exit_code()
        expected = exit_was_expected(sess.ssh_pid) | exit_was_expected(sess.console_pid)
        console_alive = psutil.pid_exists(sess.console_pid)
        logging.info(f"ssh of {sess.host} exited (code={code}, hidden={sess.hidden}, "
                     f"expected={expected}, console_alive={console_alive})")
        if expected:
            return
        try:
            from .init_orchestrator import InitOrchestrator
            if sess.host in InitOrchestrator.busy_hosts():
                return  # an Init in progress reports its own failures
        except Exception:
            pass
        env = self._env_of(sess.host)
        if sess.hidden:
            # Nobody can see or close it: clean up, so a new Init relaunches.
            kill_console(sess.console_pid)
            hint = f" Rilancia Init {env}." if env else ""
            notifications.notify(
                "connection_lost", "Connessione chiusa inaspettatamente",
                f"{sess.host} (Init, in background) si è disconnesso.{hint}")
            return
        if not console_alive:
            return  # window closed by the user
        if code != SSH_ERROR_EXIT:
            return  # normal logout
        enabled = (self.auto_reconnect and env is not None
                   and AppSettings.auto_reconnect_enabled(env))
        go, why = reconnect_decision(
            host=sess.host, env=env, code=code, hidden=False, console_alive=True,
            expected=False, init_busy=False, enabled=enabled)
        if go:
            if self.reconnect_state.begin(sess.host, time.monotonic() - sess.started):
                notifications.notify(
                    "connection_lost", "Connessione chiusa inaspettatamente",
                    f"{sess.host}: la sessione SSH è caduta. Riconnessione automatica "
                    f"in corso (fino a {self.reconnect_state.max_attempts} tentativi).")
                threading.Thread(target=self._auto_reconnect, args=(sess.host, env),
                                 daemon=True, name=f"Reconnect-{sess.host}").start()
            return
        logging.info(f"No automatic reconnection for {sess.host}: {why}")
        hint = (f" Rilancia Init {env}." if env and sess.host.lower().startswith("login")
                else "")
        notifications.notify(
            "connection_lost", "Connessione chiusa inaspettatamente",
            f"{sess.host}: la sessione SSH è caduta (rete, VPN o timeout del server).{hint}")

    # ------------------------------------------------------------------
    # Reconnection

    def _reconnect_once(self, host: str, auto: bool) -> bool:
        if self.reconnector is not None:
            return self.reconnector(host)
        from .ssh_launcher import SshLauncher
        return SshLauncher.reconnect(host, auto=auto)

    def _jump_ok(self, host: str) -> bool:
        if self.jump_check is not None:
            return self.jump_check(host)
        from .ssh_launcher import SshLauncher
        return SshLauncher.jump_available(host)

    def _auto_reconnect(self, host: str, env: str) -> None:
        """One reconnection cycle for `host` (worker thread): attempts paced by
        the backoff until it works or the attempts run out."""
        state = self.reconnect_state
        try:
            while not self._stop.is_set():
                delay = state.next_delay(host)
                if delay is None:
                    notifications.notify(
                        "connection_lost", "Riconnessione non riuscita",
                        f"{host}: rinuncio dopo {state.max_attempts} tentativi. "
                        f"Riconnetti a mano.")
                    return
                if self._stop.wait(delay):
                    return
                if tracker.session_alive(host):
                    return  # reopened by someone else in the meantime
                if not AppSettings.auto_reconnect_enabled(env):
                    return  # switched off while waiting
                try:
                    from .init_orchestrator import InitOrchestrator
                    if host in InitOrchestrator.busy_hosts():
                        return
                except Exception:
                    pass
                if not self._jump_ok(host):
                    if state.notice_due(f"jump:{env}"):
                        notifications.notify(
                            "connection_lost", "Riconnessione non possibile",
                            f"{env}: il jump host non è attivo (serve il token 2FA). "
                            f"Rilancia Init {env}.")
                    return
                n = state.attempts(host)
                logging.info(f"Reconnecting {host}: attempt {n}/{state.max_attempts}")
                try:
                    ok = self._reconnect_once(host, auto=True)
                except Exception as e:
                    logging.error(f"Reconnect {host} failed: {e}", exc_info=True)
                    ok = False
                if ok:
                    notifications.notify(
                        "connection_lost", "Sessione ripristinata",
                        f"{host}: riconnesso (tentativo {n}).")
                    return
        finally:
            state.end(host)

    def reconnect(self, host: str) -> bool:
        """Reopen `host` now, on request (e.g. a menu action). Runs on its own
        thread and answers with a notice; False when a reconnection of that host
        is already running. Unlike the automatic one it may open the jump host."""
        if not self.reconnect_state.begin(host, ReconnectState.STABLE_SECONDS):
            return False

        def work():
            try:
                ok = self._reconnect_once(host, auto=False)
            except Exception as e:
                logging.error(f"Manual reconnect of {host} failed: {e}", exc_info=True)
                ok = False
            finally:
                self.reconnect_state.end(host)
            notifications.notify(
                "connection_lost",
                "Sessione ripristinata" if ok else "Riconnessione non riuscita",
                f"{host}: riconnesso." if ok else f"{host}: non è stato possibile riconnettersi.")

        threading.Thread(target=work, daemon=True, name=f"Reconnect-{host}").start()
        return True

    # ------------------------------------------------------------------
    # tunnel_lost

    def _forward_ports(self, host: str) -> List[int]:
        """Local ports of the LocalForwards `ssh -G host` resolves for `host`."""
        try:
            mtime = SshConfigParser.get_config_path().stat().st_mtime
        except OSError:
            mtime = None
        cached = self._forward_cache.get(host)
        if cached and cached[0] == mtime:
            return cached[1]
        ports = self.resolve_forward_ports(host)
        self._forward_cache[host] = (mtime, ports)
        return ports

    @classmethod
    def resolve_forward_ports(cls, host: str) -> List[int]:
        """Uncached: local ports of the LocalForwards `ssh -G host` resolves now."""
        try:
            from .ssh_launcher import SshLauncher
            out = subprocess.run(
                SshLauncher.ssh_base_args() + ["-G", host],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW).stdout
            return sorted({p for p in (cls.parse_forward_port(l) for l in out.splitlines())
                           if p is not None})
        except Exception as e:
            logging.debug(f"ssh -G {host} failed: {e}")
            return []

    @classmethod
    def resolve_forward_specs(cls, host: str) -> Dict[int, str]:
        """Uncached: {local port: 'port:desthost:destport'} of `ssh -G host`,
        the form ssh's `-L` takes."""
        try:
            from .ssh_launcher import SshLauncher
            out = subprocess.run(
                SshLauncher.ssh_base_args() + ["-G", host],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        except Exception as e:
            logging.debug(f"ssh -G {host} failed: {e}")
            return {}
        specs: Dict[int, str] = {}
        for line in out.splitlines():
            port = cls.parse_forward_port(line)
            if port is not None:
                dest = line.split()[2].replace("[", "").replace("]", "")
                specs[port] = f"{port}:{dest}"
        return specs

    @classmethod
    def missing_forward_ports(cls, host: str) -> List[int]:
        """Ports `host` should forward according to the config as it is now but
        that no ssh is listening on: the live session predates a config edit."""
        listening = cls._listening_ports()
        if listening is None:
            return []
        return [p for p in cls.resolve_forward_ports(host)
                if not cls._port_up(p, *listening)]

    @staticmethod
    def parse_forward_port(line: str) -> Optional[int]:
        """'localforward [127.0.0.1]:1524 [db]:1524' -> 1524 (None otherwise)."""
        parts = line.split()
        if len(parts) < 3 or parts[0].lower() != "localforward":
            return None
        listen = parts[1].rsplit(":", 1)[-1].strip("[]")
        return int(listen) if listen.isdigit() else None

    @staticmethod
    def _listening_ports() -> Optional[Tuple[Set[int], Set[int]]]:
        """(ports in LISTEN held by an ssh.exe, ports held by other programs)
        from the TCP table; None if unreadable. The table can be incomplete
        (on some Windows builds it exposes only a rotating handful of the real
        listeners), so a port missing from both sets proves nothing: see
        _port_up."""
        try:
            conns = psutil.net_connections(kind="tcp")
        except (psutil.Error, OSError) as e:
            logging.debug(f"TCP table unavailable: {e}")
            return None
        ssh_ports: Set[int] = set()
        other_ports: Set[int] = set()
        names: Dict[int, bool] = {}
        for c in conns:
            if c.status != psutil.CONN_LISTEN or not c.pid:
                continue
            if c.pid not in names:
                try:
                    names[c.pid] = is_ssh_process(psutil.Process(c.pid))
                except psutil.Error:
                    names[c.pid] = False
            (ssh_ports if names[c.pid] else other_ports).add(c.laddr.port)
        return ssh_ports, other_ports

    @staticmethod
    def _port_in_use(port: int) -> bool:
        """Whether something already listens on 127.0.0.1:`port`, probed by
        trying to bind it (no connection, so no traffic reaches the tunnel's
        far end). Unlike the TCP table this never misses a listener."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True
        finally:
            s.close()

    @classmethod
    def _port_up(cls, port: int, ssh_ports: Set[int], other_ports: Set[int]) -> bool:
        """Whether the tunnel on local `port` is alive. The TCP table is
        authoritative when it lists the port (ssh holds it / another program
        does); when it does not, it may just be incomplete, so ask the OS by
        binding: a port in use that the table does not attribute is assumed
        to be our ssh."""
        if port in ssh_ports:
            return True
        if port in other_ports:
            return False
        return cls._port_in_use(port)

    def _check_tunnels(self) -> None:
        now = time.monotonic()
        if now - self._last_tunnel_check < self.TUNNEL_CHECK_SECONDS:
            return
        self._last_tunnel_check = now

        wanted: Dict[int, _Session] = {}
        for sess in self._sessions.values():
            for port in self._forward_ports(sess.host):
                wanted.setdefault(port, sess)
        for port in [p for p in self._tunnels if p not in wanted]:
            del self._tunnels[port]
        if not wanted:
            return
        listening = self._listening_ports()
        if listening is None:
            return

        for port, sess in wanted.items():
            st = self._tunnels.setdefault(port, {"ok": False, "alerted": False})
            if self._port_up(port, *listening):
                st["ok"], st["alerted"] = True, False
                continue
            if st["alerted"]:
                continue
            if st["ok"]:
                msg = f"La porta locale {port} ({sess.host}) non è più in ascolto."
            elif now - sess.started > self.TUNNEL_GRACE:
                msg = (f"La porta locale {port} ({sess.host}) non è attiva: "
                       f"probabilmente già occupata da un altro programma.")
            else:
                continue  # new session, still binding its forwards
            st["ok"], st["alerted"] = False, True
            notifications.notify("tunnel_lost", "Tunnel perso", msg)
