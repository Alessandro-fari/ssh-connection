import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional, Sequence

from ..config.config_loader import ConfigLoader
from .. import notifications
from . import console_themes, terminal_tabs
from ..config.app_settings import AppSettings
from .connection_tracker import kill_console, ssh_child_alive, tracker
from .console_injector import ConsoleInjector, _console_lock
from .ssh_config_parser import SshConfigParser


class SshLauncher:
    """SSH connection launcher with automated, terminal-targeted credential input"""

    # How long to wait for the jump host's LocalForward tunnel port
    # (settings: tunnel_timeout, default 120 s — generous because the login
    # may involve a manual 2FA token entry) and the keepalive typed at the
    # shell prompt so the session and its tunnels stay alive (settings:
    # keepalive_interval). Both are read at use time, so changes from the
    # settings dialog apply to the next connection without a restart.

    @staticmethod
    def tunnel_wait_seconds() -> float:
        return float(AppSettings.get("tunnel_timeout"))

    @staticmethod
    def keepalive_command() -> str:
        return f"watch -n {AppSettings.get('keepalive_interval')} date"

    @staticmethod
    def connect(name: str) -> None:
        """
        Connect to an SSH host by name (as defined in ~/.ssh/config).

        Runs in a background thread so the tray menu stays responsive.
        If the host's jump server (login_test / login_prod) is not connected
        yet, it is launched first and the target connection follows once its
        tunnels are up.
        """
        thread = threading.Thread(target=SshLauncher._connect_sync, args=(name,), daemon=True)
        thread.start()

    # Group the current thread is opening hosts from: its colour/scheme win.
    _style_ctx = threading.local()

    @staticmethod
    def _connect_sync(name: str, group: str = "") -> None:
        SshLauncher._style_ctx.group = group
        try:
            SshLauncher.ensure_route(name)
            SshLauncher._launch(name)
        except Exception as e:
            logging.error(f"Error launching SSH connection to {name}: {e}", exc_info=True)
        finally:
            SshLauncher._style_ctx.group = ""

    @staticmethod
    def _style(name: str) -> dict:
        return AppSettings.resolved_style(name, getattr(SshLauncher._style_ctx, "group", ""))

    @staticmethod
    def ensure_route(name: str) -> None:
        """Make `name` reachable: if its jump host (login_*) is not connected
        yet, launch it, then wait for the LocalForward tunnel `name` goes
        through. Blocking (up to the tunnel timeout). Shared by the terminal
        connections and the file search (RemoteSession)."""
        jump = SshLauncher._required_jump_host(name)
        if jump and not tracker.is_active(jump):
            endpoint = SshLauncher._host_endpoint(name)
            if endpoint and SshLauncher._port_open(*endpoint):
                # Tunnel already up: the jump host was opened outside
                # this app instance — no need to launch it again.
                logging.info(f"Tunnel for {name} already up, skipping {jump} launch")
            else:
                logging.info(f"Jump host {jump} not connected — launching it before {name}")
                SshLauncher._launch(jump)
        elif jump:
            endpoint = SshLauncher._host_endpoint(name)
            if endpoint and not SshLauncher._port_open(*endpoint):
                SshLauncher.add_missing_forwards(jump)
        if jump:
            # The target connects through a LocalForward tunnel of the
            # jump host: wait until that port actually accepts
            # connections (the login may include a manual 2FA token).
            SshLauncher._wait_for_tunnel(name)

    @staticmethod
    def add_missing_forwards(jump: str) -> bool:
        """Attach to the live `jump` session the LocalForwards added to the
        config after it started, so a new host works without a new login.
        Types ssh's `~C -L` into the jump console (sessions started by this
        app have EnableEscapeCommandline). Returns True when every missing
        port ended up listening."""
        from .session_monitor import SessionMonitor
        pid = tracker.get_pid(jump)
        missing = SessionMonitor.missing_forward_ports(jump)
        if not pid or not missing:
            return not missing
        specs = SessionMonitor.resolve_forward_specs(jump)
        for port in missing:
            if port in specs:
                logging.info(f"Adding forward {specs[port]} to live {jump} (PID {pid})")
                ConsoleInjector.add_local_forward(pid, specs[port])
                time.sleep(0.5)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not SessionMonitor.missing_forward_ports(jump):
                return True
            time.sleep(0.5)
        logging.warning(f"Forwards {missing} not added to {jump}: session without "
                        f"escape command line? A new Init is needed")
        notifications.notify(
            "init", "Porte non aggiunte",
            f"{jump}: la sessione non accetta nuove porte. Rilancia Init per riaprirla.")
        return False

    @staticmethod
    def _required_jump_host(name: str) -> Optional[str]:
        """
        Return the jump host (login_*) for the environment `name` belongs to,
        or None if `name` is itself a jump host or no jump host is defined.
        """
        host_map = SshConfigParser.parse_ssh_config()
        for hosts in host_map.values():
            if name in hosts:
                for host in hosts:
                    if host.lower().startswith("login") and host != name:
                        return host
                return None
        return None

    @staticmethod
    def _host_endpoint(name: str):
        """
        Return (hostname, port) for `name` from ~/.ssh/config, or None if
        the host has no explicit HostName/Port (e.g. jump hosts).
        """
        from ..config import inventory
        if inventory.is_active():
            return inventory.endpoint(name)      # same answer, without reading text
        hostname = None
        port = None
        in_block = False
        try:
            with open(SshConfigParser.get_config_path(), 'r', encoding='utf-8') as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith('#'):
                        continue
                    key, _, value = line.partition(' ')
                    key = key.lower()
                    if key == 'host':
                        in_block = name in value.split()
                    elif in_block:
                        if key == 'hostname':
                            hostname = value.strip()
                        elif key == 'port':
                            port = int(value.strip())
        except (OSError, ValueError):
            return None
        if hostname and port:
            return hostname, port
        return None

    @staticmethod
    def _port_open(host: str, port: int) -> bool:
        import socket
        try:
            with socket.create_connection((host, port), timeout=0.7):
                return True
        except OSError:
            return False

    @classmethod
    def _wait_for_tunnel(cls, name: str) -> None:
        """
        If `name` connects via a local tunnel port, poll that port until it
        accepts connections (i.e. the jump host login has completed and its
        LocalForwards are bound) or the timeout expires.
        """
        import socket

        endpoint = cls._host_endpoint(name)
        if endpoint is None:
            time.sleep(2.0)
            return

        host, port = endpoint
        logging.info(f"Waiting for tunnel {host}:{port} for {name}...")
        wait = cls.tunnel_wait_seconds()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=1.5):
                    logging.info(f"Tunnel {host}:{port} is up")
                    return
            except OSError:
                time.sleep(1.0)
        logging.warning(f"Tunnel {host}:{port} not available after {wait:.0f}s, trying anyway")

    @staticmethod
    def _ssh_executable() -> str:
        """
        Prefer Windows OpenSSH: it resolves ~/.ssh/config via %USERPROFILE%.
        Git's ssh (which may shadow it on PATH) uses HOME instead, which on
        this setup points elsewhere and would miss the config entirely.
        """
        system_ssh = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'OpenSSH' / 'ssh.exe'
        if system_ssh.exists():
            return str(system_ssh)
        return shutil.which('ssh') or 'ssh'

    @staticmethod
    def ssh_base_args() -> List[str]:
        """The ssh executable and, when the JSON inventory is active, `-F
        <generated config>`: ssh then reads the config the app derives from the
        JSON and never the user's ~/.ssh/config. Without the inventory it is
        just the executable, exactly as before. EVERY ssh the app runs (the
        terminals, `ssh -G`) starts from this."""
        from ..config import inventory
        args = [SshLauncher._ssh_executable()]
        if inventory.is_active():
            args += ["-F", str(inventory.ssh_config_path())]
        return args

    @staticmethod
    def ps_quote(text) -> str:
        """`text` as a PowerShell single-quoted string (apostrophes doubled)."""
        return "'" + str(text).replace("'", "''") + "'"

    @staticmethod
    def ps_ssh() -> str:
        """The start of an ssh command line typed into a PowerShell console:
        `& 'ssh.exe'` plus ` -F '<config>'` when the inventory is active."""
        args = SshLauncher.ssh_base_args()
        text = "& " + SshLauncher.ps_quote(args[0])
        if len(args) > 1:
            text += " " + " ".join([args[1]] + [SshLauncher.ps_quote(a) for a in args[2:]])
        return text

    @staticmethod
    def environment_of(name: str) -> Optional[str]:
        """'TEST' / 'PROD' section of `name` in ~/.ssh/config, or None."""
        for section, hosts in SshConfigParser.parse_ssh_config().items():
            if name in hosts:
                return section
        return None

    @classmethod
    def _console_preamble(cls, name: str) -> str:
        """PowerShell run before ssh so the terminal shows where it points.

        Every console gets the title '[TEST] host' / '[PROD] host'. PROD
        consoles also get the colour scheme chosen in the settings
        (`prod_console_theme`, default Ubuntu-ColorScheme — see
        console_themes) and a banner line. The scheme sets the *default*
        colours, so SGR 0 and `clear` from the remote shell keep it, in both
        Windows Terminal and conhost. A remote shell whose PS1 sets the
        title can still replace the title, but not the colours.
        """
        env = cls.environment_of(name)
        label = f"[{env}] {name}" if env else name
        ps = ["$Host.UI.RawUI.WindowTitle='{}'".format(label.replace("'", "''"))]
        if env == "PROD":
            # PROD always keeps its own scheme and banner: a group's look never
            # applies here, so a PROD console cannot be mistaken for a TEST one.
            seq = console_themes.osc_sequences(AppSettings.get("prod_console_theme"))
            if seq:
                ps.append(console_themes.powershell_apply(seq))
            ps.append("Write-Host '  PRODUZIONE - {}  ' -BackgroundColor DarkRed "
                      "-ForegroundColor White".format(name.replace("'", "''")))
        else:
            scheme = SshLauncher._style(name)["scheme"]
            seq = console_themes.osc_sequences(scheme) if scheme else None
            if seq:
                ps.append(console_themes.powershell_apply(seq))
        return "; ".join(ps) + "; "

    @staticmethod
    def _launch(name: str, *, hidden: bool = False,
                secrets: Optional[Sequence[str]] = None,
                register: bool = True,
                keepalive: Optional[bool] = None,
                inject_timeout: float = 30.0) -> Optional[int]:
        """
        Open a new terminal running ssh to `name`, optionally register it in
        the connection tracker and inject credentials into that terminal only.

        - hidden: create the console with its window hidden (SW_HIDE) so it
          stays out of the taskbar/Alt-Tab while remaining a real console
          (injection via AttachConsole keeps working).
        - secrets: the sequence of secrets to answer prompts with; defaults
          to [password]. Pass e.g. [password, token] for a login needing 2FA.
        - register: whether to record the connection in the tracker (skip it
          for hidden helper connections that must not show up in the menu).
        - keepalive: force sending the keepalive command; defaults to the
          historical rule (only for login* hosts).

        Returns the console-owning PID on success (credentials injected or
        none needed), or None on failure.
        """
        config = ConfigLoader.load()
        username = config.get_username()
        password = config.get_password()

        target = f"{username}@{name}" if username else name
        logging.info(f"Launching SSH terminal for {target}{' (hidden)' if hidden else ''}")

        # Spawn PowerShell directly (no `cmd /c start`) so we own the PID of
        # the process that owns the new console — required both for targeted
        # password injection and for tracking the connection status.
        startupinfo = None
        if hidden:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE

        # Login hosts accept `~C -L` so forwards added to the config later can
        # be attached to the live session (see add_missing_forwards).
        options = " -o EnableEscapeCommandline=yes" if name.lower().startswith("login") else ""
        command = f"{SshLauncher.ps_ssh()}{options} {target}"
        if not hidden:
            command = SshLauncher._console_preamble(name) + command
        pid = None
        mode = AppSettings.get("terminal_mode")
        if not hidden and mode != "separate":
            # A tab of Windows Terminal: the PID is that of the PowerShell
            # that owns the tab's console (see terminal_tabs).
            pid = terminal_tabs.launch_tab(
                name, SshLauncher.environment_of(name), mode, command,
                tab_color=SshLauncher._style(name)["color"] or None)
            if pid is None:
                SshLauncher._tabs_unavailable()
        if pid is None:
            process = subprocess.Popen(
                ['powershell', '-NoExit', '-Command', command],
                creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP,
                startupinfo=startupinfo,
                close_fds=True,
            )
            pid = process.pid
        if register:
            tracker.register(name, pid)

        if hidden:
            # Belt-and-braces: Windows Terminal (when default) ignores
            # wShowWindow, so hide the console window explicitly too.
            ConsoleInjector.hide_console_window(pid)

        if secrets is None:
            secrets = [password] if password else []

        if not secrets:
            logging.info("No credentials to inject - skipping credential input")
        else:
            # Blocks until the prompt(s) appear in THAT console and the
            # secrets are written into its input buffer (focus-independent).
            if not ConsoleInjector.inject_secrets(pid, secrets, timeout=inject_timeout):
                if hidden:
                    # Nobody can see or close a hidden console: kill it and
                    # forget it, otherwise the failed login keeps looking
                    # "active" and blocks any retry.
                    SshLauncher.discard(name, pid)
                return None

        want_keepalive = keepalive if keepalive is not None else name.lower().startswith("login")
        if want_keepalive:
            # Once the login completes (after any manual/injected 2FA token),
            # run the keepalive so the session and its tunnels don't expire.
            # Runs in background: the shell prompt may take a while to appear.
            threading.Thread(
                target=SshLauncher._run_keepalive,
                args=(pid, name),
                daemon=True,
            ).start()

        return pid

    _tabs_notified = False

    @staticmethod
    def _tabs_unavailable() -> None:
        """Tabs were asked for but could not be used: a normal window opened
        instead. Said once per run, not at every connection."""
        if SshLauncher._tabs_notified:
            return
        SshLauncher._tabs_notified = True
        notifications.notify(
            "init", "Schede non disponibili",
            "Windows Terminal non ha aperto la scheda: uso finestre separate. "
            "Controlla Impostazioni → Terminale.")

    # ------------------------------------------------------------------
    # Reconnection

    ESTABLISH_SECONDS = 8.0
    PROMPT_WAIT_SECONDS = 15.0

    @staticmethod
    def jump_available(name: str) -> bool:
        """Whether `name` can be reached through a jump host that is *already*
        up (its session alive, or its tunnel port open). True for hosts that
        need no jump host. An automatic reconnection never opens a jump host:
        that login needs a 2FA token."""
        jump = SshLauncher._required_jump_host(name)
        if not jump or tracker.session_alive(jump):
            return True
        endpoint = SshLauncher._host_endpoint(name)
        return bool(endpoint and SshLauncher._port_open(*endpoint))

    @classmethod
    def reconnect(cls, name: str, auto: bool = False) -> bool:
        """Reopen the session of `name` (blocking). True once ssh is up.

        If the old console is still open (`powershell -NoExit` outlives ssh)
        the new ssh is typed into it: same window or tab, same scrollback, no
        dead tab left behind. Otherwise a new terminal is launched.
        `auto=True` (the automatic reconnection) never opens a jump host and
        does not wait for a tunnel: when the jump host or the tunnel is not up
        it just fails, and the caller tries again later. `auto=False` (the
        user asked) goes through ensure_route like a normal click."""
        if tracker.session_alive(name):
            return True
        if auto:
            endpoint = cls._host_endpoint(name)
            if not cls.jump_available(name) or (
                    endpoint and not cls._port_open(*endpoint)):
                logging.info(f"Reconnect {name}: jump host or tunnel not up")
                return False
        else:
            cls.ensure_route(name)
        pid = tracker.get_pid(name)
        if pid is not None and cls._reuse_console(pid, name):
            return cls._established(pid)
        if pid is not None:
            cls.discard(name, pid)
        pid = cls._launch(name)
        return pid is not None and cls._established(pid)

    @classmethod
    def _reuse_console(cls, pid: int, name: str) -> bool:
        """Type the ssh command at the PowerShell prompt of the console `pid`
        (left at its prompt by the dead ssh) and answer the password prompt."""
        config = ConfigLoader.load()
        username, password = config.get_username(), config.get_password()
        target = f"{username}@{name}" if username else name
        # Clear-Host first: the old session's last lines ("Connection reset")
        # would otherwise be read as a failure of the new login.
        command = f"Clear-Host; {cls.ps_ssh()} {target}"
        deadline = time.monotonic() + cls.PROMPT_WAIT_SECONDS
        while time.monotonic() < deadline:
            if not ConsoleInjector._pid_alive(pid) or ssh_child_alive(pid):
                return False
            tail = ConsoleInjector.peek_tail(pid)
            last = next((l.strip() for l in reversed((tail or "").splitlines())
                         if l.strip()), "")
            if last.endswith(">"):
                with _console_lock:
                    if not ConsoleInjector._type_into(pid, command):
                        return False
                logging.info(f"Reconnecting {name} in console {pid}")
                return (not password
                        or ConsoleInjector.inject_secrets(pid, [password], timeout=30.0))
            time.sleep(0.5)
        logging.info(f"Console {pid} of {name} never showed a PowerShell prompt")
        return False

    @classmethod
    def _established(cls, pid: int) -> bool:
        """After the secrets are in: ssh must stay up for ESTABLISH_SECONDS
        without printing a failure."""
        deadline = time.monotonic() + cls.ESTABLISH_SECONDS
        while time.monotonic() < deadline:
            if not ssh_child_alive(pid):
                return False
            if ConsoleInjector.failure_in(ConsoleInjector.peek_tail(pid) or ""):
                return False
            time.sleep(1.0)
        return ssh_child_alive(pid)

    # Seconds after typing the keepalive to check it actually took over.
    KEEPALIVE_VERIFY_SECONDS = 5.0

    @staticmethod
    def _run_keepalive(pid: int, name: str) -> None:
        """Send the keepalive command, verify it started, notify if not.

        Failures because the session itself went away (console closed, ssh
        exited) are not reported here: the session monitor reports those.
        """
        command = SshLauncher.keepalive_command()
        ok = ConsoleInjector.run_command_at_shell_prompt(pid, command)
        reason = "il prompt della shell non è mai comparso"
        if ok:
            time.sleep(SshLauncher.KEEPALIVE_VERIFY_SECONDS)
            tail = (ConsoleInjector.peek_tail(pid) or "")
            last = next((l.strip() for l in reversed(tail.splitlines()) if l.strip()), "")
            if "not found" in tail.lower() or "no such file" in tail.lower():
                ok, reason = False, "il comando watch non esiste sul server"
            elif last.endswith(("$", "#")):
                # Back at a prompt: `watch` exited right away.
                ok, reason = False, "il comando watch è terminato subito"
        if ok:
            return
        if not ssh_child_alive(pid):
            return  # session gone: reported by the monitor, not a keepalive issue
        notifications.notify(
            "keepalive_failed", "Keepalive non avviato",
            f"{name}: {reason}. La sessione potrebbe scadere per inattività.")

    @staticmethod
    def discard(name: str, pid: int) -> None:
        """Kill a console (and its ssh) and drop it from the tracker."""
        logging.info(f"Discarding console of {name} (PID {pid})")
        kill_console(pid)
        tracker.unregister(name, pid)

    @staticmethod
    def launch_for_init(name: str, secrets: Sequence[str], register: bool = True) -> Optional[int]:
        """
        Launch `name` for the Init flow: hidden console, given secrets
        injected, keepalive forced. Returns the PID on success, None on
        failure. Login hosts pass [password, token]; DB targets pass
        [password] and register=False so they stay invisible in the menu.
        """
        return SshLauncher._launch(
            name, hidden=True, secrets=list(secrets),
            register=register, keepalive=True,
            inject_timeout=60.0 if len(secrets) > 1 else 30.0,
        )

    @staticmethod
    def get_current_password() -> Optional[str]:
        """Get the current password from configuration"""
        config = ConfigLoader.load()
        return config.get_password()


if __name__ == "__main__":
    print("Testing SSH launcher...")
    config = ConfigLoader.load()
    host_map = SshConfigParser.parse_ssh_config()
    print(f"Hosts: {host_map}")
    # Uncomment to test an actual connection:
    # SshLauncher.connect("login_test")
