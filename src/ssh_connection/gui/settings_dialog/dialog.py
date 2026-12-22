"""SettingsDialog: the coordinator. See the package docstring.
"""

import copy
import logging
import shutil
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from ...config import autostart, backup, inventory
from ...config.app_settings import AppSettings, DEFAULTS, LIMITS
from ...config.config_loader import ConfigLoader
from ...config.inventory import InventoryDocument
from ...ssh import console_themes
from ...ssh.ssh_config_editor import ConfigError, ENVS
from .. import text_editor, theme
from ..hotkey_manager import parse_binding
from ..search_dialog import _force_foreground
from ..theme import px
from .constants import HOTKEY_HINT, PAGES, TERMINAL_LABELS
from .dialogs import PickersMixin
from .hotkey import HotkeyMixin
from .page_account import AccountPage
from .page_appearance import AppearancePage
from .page_backup import BackupPage
from .page_favorites import FavoritesPage
from .page_general import GeneralPage
from .page_groups import GroupsPage
from .page_hosts import HostsPage
from .page_info import InfoPage
from .page_inventory import InventorySection
from .views import ViewsMixin


class SettingsDialog(HotkeyMixin,
                     GeneralPage,
                     InventorySection,
                     AppearancePage,
                     HostsPage,
                     AccountPage,
                     FavoritesPage,
                     GroupsPage,
                     BackupPage,
                     InfoPage,
                     PickersMixin,
                     ViewsMixin):
    """State, window construction, loading and saving. Each page lives in its own
    module as a mixin (page_*.py): they share this object's working copies."""

    # Window size at the first open, and the smallest it can be shrunk to: wide
    # enough for the two button rows of the Gruppi page (tests check it).
    DEFAULT_SIZE = (1040, 680)

    MIN_SIZE = (920, 600)
    NAV_WIDTH = 230
    NAV_SECONDS = 0.18          # collapse / expand animation

    def __init__(self, ui_host,
                 host_provider: Callable[[], Sequence[Tuple[str, List[str]]]],
                 on_save: Callable[[Dict], Optional[str]],
                 version: str,
                 ssh_config_path: Path,
                 hotkey_suspend: Optional[Callable[[bool], None]] = None):
        self._ui = ui_host
        self._host_provider = host_provider
        self._on_save = on_save
        self._version = version
        self._ssh_config_path = ssh_config_path
        self._hotkey_suspend = hotkey_suspend
        self._top = None
        self._envs: List[Tuple[str, List[str]]] = []
        self._env_of: Dict[str, str] = {}
        self._shown_hosts: List[str] = []   # rows of the all-hosts list
        self._favorites: List[str] = []     # working copy, saved on "Salva"
        self._groups: Dict[str, List[str]] = {}   # working copy of host_groups
        self._group_styles: Dict[str, Dict[str, str]] = {}   # working copy of group_styles
        self._color_schemes: Dict[str, Dict[str, str]] = {}  # working copy of color_schemes
        self._style_editing = False   # the editor itself is writing: don't reload it
        self._host_changes: List[Tuple[str, Optional[str]]] = []   # (old, new | None=deleted)
        self._pending_prefs: Dict[str, object] = {}   # imported prefs without a widget
        self._pressed: Set[str] = set()
        self._binding = DEFAULTS["hotkey"]
        self._capturing = False
        # working copy of ~/.ssh/config, or of the JSON inventory when it is active
        self._doc: Optional[object] = None
        self._doc_base: Optional[dict] = None   # inventory: the hosts' keys as loaded (conflict check)
        self._pending_inv_path: Optional[str] = None   # chosen file, written by "Salva"
        self._migrating = False
        self._creds_loaded: Tuple[str, str] = ("", "")
        self._saved = False
        self._pages: Dict[str, object] = {}
        self._current_page = "general"
        self._views: list = []          # sub-screens over the page (views.py)

    def prewarm(self) -> None:
        self._ui.run_on_ui(self._build)

    def show(self, page: Optional[str] = None) -> None:
        self._ui.run_on_ui(lambda: self._do_show(page))

    def _build(self) -> None:
        if self._top is not None:
            return
        import tkinter as tk

        from .. import widgets as w

        top = tk.Toplevel(self._ui.root)
        self._top = top
        top.title("SSH Connection Manager - Impostazioni")
        theme.toplevel(top)
        top.minsize(px(self.MIN_SIZE[0]), px(self.MIN_SIZE[1]))
        top.withdraw()
        top.protocol("WM_DELETE_WINDOW", self._hide)
        top.bind("<Escape>", self._on_escape)
        top.bind("<Return>", self._on_return)

        # --- navigation pane ----------------------------------------------
        # placed, not packed: collapsing slides the content without resizing it
        nav = theme.style(tk.Frame(top, pady=px(16)), "window", "nav")
        nav.place(x=0, y=0, width=px(self.NAV_WIDTH), relheight=1)
        nav.pack_propagate(False)
        self._nav = nav
        self._nav_compact = False
        self._nav_job = None
        head = theme.style(tk.Frame(nav), "window", "nav")
        head.pack(fill="x", padx=(px(10), px(6)), pady=(px(4), px(14)))
        self._nav_toggle = w.IconButton(head, "menu", self._toggle_nav, "nav",
                                        tooltip="Comprimi / espandi il menu", size=13)
        self._nav_toggle.pack(side="left")
        self._nav_title = w.label(head, "Impostazioni", "title", "nav", size=16,
                                  weight="semibold", anchor="w")
        self._nav_title.pack(side="left", fill="x", padx=(px(8), 0))
        self._sidebar = w.Sidebar(nav, PAGES, self._show_page, width=self.NAV_WIDTH)
        self._sidebar.pack(fill="both", expand=True)

        # --- content + footer ---------------------------------------------
        right = theme.style(tk.Frame(top), "window")
        right.place(x=px(self.NAV_WIDTH), y=0, relwidth=1, width=-px(self.NAV_WIDTH),
                    relheight=1)
        self._right = right
        foot = theme.style(tk.Frame(right, padx=px(24), pady=px(14)), "window")
        foot.pack(side="bottom", fill="x")
        self._footer = foot
        self._footer_line = w.Divider(right, "bg")
        self._footer_line.pack(side="bottom", fill="x")
        w.Button(foot, "Salva", self._save, "primary", width=10).pack(side="right")
        w.Button(foot, "Annulla", self._hide, width=10).pack(side="right", padx=(0, px(8)))
        self._var_error = tk.StringVar()
        self._error_label = w.label(foot, "", "error", size=9, anchor="w", justify="left",
                                    wraplength=px(420), textvariable=self._var_error)
        self._error_label.pack(side="left", fill="x", expand=True)
        self._var_error.trace_add("write", lambda *_: self._sync_footer_role())
        self._content = theme.style(tk.Frame(right, padx=px(28), pady=px(20)), "window")
        self._content.pack(fill="both", expand=True)

        for key, title, _ in PAGES:
            page = theme.style(tk.Frame(self._content), "window")
            w.page_title(page, title).pack(fill="x", pady=(0, px(14)))
            getattr(self, f"_page_{key}")(page, w, tk)
            self._pages[key] = page
        self._sidebar.select("general")
        top.update_idletasks()
        # fixed height: hiding the title must not move the entries below it
        head.configure(height=head.winfo_reqheight())
        head.pack_propagate(False)

    def _toggle_nav(self) -> None:
        """Sidebar with names <-> icons only (kept until the app is closed). The
        pane slides: the page is laid out once at its final width and then only
        moved, so no step of the animation has to redraw it."""
        self._nav_compact = not self._nav_compact
        if self._nav_job is not None:
            self._top.after_cancel(self._nav_job)
        end = px(self._sidebar.COMPACT_WIDTH if self._nav_compact else self.NAV_WIDTH)
        start = int(self._nav.place_info()["width"])
        self._right.place_configure(width=-end)
        self._top.update_idletasks()        # that one layout, before the motion
        self._slide_nav(start, end, time.perf_counter())

    def _slide_nav(self, start: int, end: int, began: float) -> None:
        t = min(1.0, (time.perf_counter() - began) / self.NAV_SECONDS)
        width = round(start + (end - start) * (1 - (1 - t) ** 3))      # ease out
        self._nav.place_configure(width=width)
        self._right.place_configure(x=width)
        # no names while there is no room for them (no half letters by the icons)
        self._show_nav_names(width > px(self._sidebar.COMPACT_WIDTH + 40))
        self._nav_job = (self._top.after(10, self._slide_nav, start, end, began)
                         if t < 1 else None)

    def _show_nav_names(self, show: bool) -> None:
        if show == bool(self._nav_title.winfo_manager()):
            return
        if show:
            self._nav_title.pack(side="left", fill="x", padx=(px(8), 0))
        else:
            self._nav_title.pack_forget()
        self._sidebar.set_compact(not show)

    def _show_page(self, key: str) -> None:
        self._close_views()
        self._current_page = key
        for k, page in self._pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

    def _load_values(self) -> None:
        self._close_views()
        cfg = AppSettings.all()
        self._saved = False
        self._set_binding(cfg["hotkey"])
        self._var_hotkey_hint.set(HOTKEY_HINT)
        self._var_keepalive.set(str(cfg["keepalive_interval"]))
        self._var_tunnel.set(str(cfg["tunnel_timeout"]))
        self._var_autostart.set(autostart.is_enabled())
        self._var_autostart_hint.set(autostart.describe())
        self._color_schemes = {n: dict(sch) for n, sch in cfg["color_schemes"].items()}
        self._group_styles = {g: dict(st) for g, st in cfg["group_styles"].items()}
        self._refresh_scheme_pickers()
        # a saved scheme the catalogue no longer has stays selectable (flagged)
        self._prod_picker.set(cfg["prod_console_theme"])
        self._var_dark.set(cfg["dark_theme"])
        self._load_editors(cfg["text_editor"])
        for kind, v in self._notif_vars.items():
            v.set(cfg["notifications"].get(kind, True))
        self._var_terminal.set(TERMINAL_LABELS.get(cfg["terminal_mode"],
                                                    TERMINAL_LABELS[DEFAULTS["terminal_mode"]]))
        self._var_terminal_hint.set(
            "Windows Terminal (wt.exe) trovato: le schede sono disponibili." if shutil.which("wt")
            else "Windows Terminal (wt.exe) non trovato: senza, i terminali si aprono in "
                 "finestre separate. Valgono dalla prossima connessione.")
        for env, v in self._reconnect_vars.items():
            v.set(cfg["auto_reconnect"].get(env, False))
        self._host_changes = []
        self._pending_prefs = {}
        for var in (self._var_pass1, self._var_pass2):
            var.set("")
        self._var_backup_info.set("")
        self._pending_inv_path = None
        self._var_inv_note.set("")
        self._refresh_inventory_widgets()

        try:
            self._envs = [(n, list(h)) for n, h in (self._host_provider() or [])]
        except Exception as e:
            logging.error(f"Host provider failed: {e}", exc_info=True)
            self._envs = []
        self._env_of = {h: env for env, hosts in self._envs for h in hosts}
        # Favorites no longer in the config are kept (and shown as such):
        # dropping them silently would lose them after a temporary config edit.
        self._favorites = list(cfg["favorites"])
        self._groups = {g: list(h) for g, h in cfg["host_groups"].items()}
        self._var_fav_filter.set("")
        self._refresh_hosts()
        self._refresh_favorites()
        self._refresh_groups()
        self._var_recents.set(f"Recenti: {len(cfg['recents'])}")
        self._var_error.set("")

        self._load_config_doc()
        creds = ConfigLoader.maven_settings_path()
        self._creds_loaded = ConfigLoader.read_maven_credentials_raw()
        self._var_user.set(self._creds_loaded[0])
        self._var_password.set(self._creds_loaded[1])
        self._password_entry.configure(show="•")
        self._var_creds_path.set(str(creds))
        self._var_info.set("" if creds.exists() else
                           f"{creds} non esiste ancora: verrà creato al salvataggio.")

    # Keys of the JSON that "Salva" does not write from the preferences: the hosts,
    # the wildcard rules, the generated options... The preferences and the groups are
    # written by `on_save` (AppSettings), from the working copies of this dialog.
    _PREF_KEYS = ("preferences", "groups")

    @classmethod
    def _hosts_keys(cls, data: dict) -> dict:
        return {k: copy.deepcopy(v) for k, v in data.items() if k not in cls._PREF_KEYS}

    def _inventory_doc(self) -> bool:
        return isinstance(self._doc, InventoryDocument)

    def _config_file(self) -> Path:
        """The file the Host page edits and the "Apri" buttons open: the JSON when
        the inventory is active, ~/.ssh/config otherwise."""
        path = inventory.inventory_path() if inventory.is_active() else None
        return Path(path) if path else Path(self._ssh_config_path)

    def _do_show(self, page: Optional[str] = None) -> None:
        self._build()
        self._load_values()
        if page in self._pages:
            self._sidebar.select(page)
        top = self._top
        if not top.winfo_viewable():
            w, h = px(self.DEFAULT_SIZE[0]), px(self.DEFAULT_SIZE[1])
            x = (top.winfo_screenwidth() - w) // 2
            y = max(40, (top.winfo_screenheight() - h) // 3)
            top.geometry(f"{w}x{h}+{x}+{y}")
        top.deiconify()
        top.lift()
        # Brought to the front once, not kept on top: other apps opened
        # afterwards go above it, like any window (same as Cerca file).
        top.attributes("-topmost", False)
        top.update_idletasks()
        try:
            _force_foreground(int(top.wm_frame(), 16))
        except Exception:
            pass
        top.focus_force()

    def _hide(self) -> str:
        self._capture_end()
        self._close_views()
        if not self._saved and theme.is_dark() != AppSettings.get("dark_theme"):
            theme.use(AppSettings.get("dark_theme"))       # drop the preview
        if self._top is not None:
            self._top.withdraw()
        return "break"

    def _open(self, path: Path) -> None:
        """Config, credentials, preferences, log: in the text editor (asked
        with "Apri con" if none is saved)."""
        try:
            text_editor.open_text(path, getattr(self, "_top", None))
        except Exception as e:
            logging.error(f"Cannot open {path}: {e}", exc_info=True)
        # "Sempre" in the chooser saved an editor: show it in Generale too
        if getattr(self, "_editor_combo", None) is not None:
            self._load_editors(AppSettings.get("text_editor"), keep_selection=True)

    def collect(self) -> Tuple[Optional[Dict], Optional[str]]:
        """Validated preference values from the widgets, or (None, error message)."""
        if parse_binding(self._binding) is None:
            return None, "Scorciatoia non valida: serve almeno un modificatore (Ctrl, Shift, Alt, Win)."
        values = {"hotkey": self._binding}
        for key, var, label in (("keepalive_interval", self._var_keepalive, "Intervallo keepalive"),
                                ("tunnel_timeout", self._var_tunnel, "Timeout tunnel")):
            lo, hi = LIMITS[key]
            try:
                n = int(var.get())
            except ValueError:
                return None, f"{label}: inserire un numero intero."
            if not lo <= n <= hi:
                return None, f"{label}: valore ammesso tra {lo} e {hi} secondi."
            values[key] = n
        values["notifications"] = {k: v.get() for k, v in self._notif_vars.items()}
        values["favorites"] = list(self._favorites)
        values["autostart"] = self._var_autostart.get()
        values["prod_console_theme"] = self._var_prod_theme.get() or console_themes.NO_THEME
        values["dark_theme"] = self._var_dark.get()
        values["text_editor"] = dict((label, exe) for label, exe in self._editor_choices).get(
            self._var_editor.get(), text_editor.ASK)
        values["host_groups"] = {g: list(h) for g, h in self._groups.items()}
        values["group_styles"] = {g: dict(st) for g, st in self._group_styles.items()
                                  if g in self._groups and (st.get("color") or st.get("scheme"))}
        values["color_schemes"] = {n: dict(sch) for n, sch in self._color_schemes.items()}
        values["terminal_mode"] = next((k for k, label in TERMINAL_LABELS.items()
                                        if label == self._var_terminal.get()),
                                       DEFAULTS["terminal_mode"])
        values["auto_reconnect"] = {env: v.get() for env, v in self._reconnect_vars.items()}
        # imported preferences without a widget of their own (recents, folders...)
        values.update(self._pending_prefs)
        if self._host_changes:
            values["recents"] = self._recents_after_changes()
        return values, None

    def _apply_jump_hosts(self) -> Optional[str]:
        """Jump host addresses typed in the Host page -> working copy."""
        if self._doc is None:
            return None
        for env in ENVS:
            jump = self._doc.jump_host(env)
            entry = self._doc.host(jump) if jump else None
            new = self._var_jump[env].get().strip()
            if entry is None or new == entry.hostname:
                continue
            try:
                self._doc.set_jump_hostname(env, new)
            except ConfigError as e:
                return f"Jump host {jump}: {e}"
        return None

    def _write_files(self) -> Optional[str]:
        """~/.ssh/config (if hosts changed) and settings.xml (if the
        credentials changed). Returns an error message or None."""
        if self._doc is not None and self._doc.dirty:
            if self._inventory_doc():
                error = self._write_inventory()
                if error:
                    return error
            else:
                try:
                    backup = self._doc.save()
                    logging.info(f"SSH config saved from the settings (backup: {backup})")
                except ConfigError as e:
                    return str(e)
        creds = (self._var_user.get().strip(), self._var_password.get())
        if creds != self._creds_loaded:
            if not creds[0] or not creds[1]:
                return "Utente e password: compila entrambi i campi (o lasciali com'erano)."
            try:
                ConfigLoader.save_maven_credentials(*creds)
                logging.info("Credentials saved in settings.xml from the settings dialog")
            except ValueError as e:
                return f"Utente e password non salvati: {e}"
            self._creds_loaded = creds
        return None

    def _write_inventory(self) -> Optional[str]:
        """The hosts of the working copy into the JSON. `on_save` has just written the
        preferences into the same file (so the document's own hash is stale): the file
        is read again, checked to still hold the hosts this dialog loaded (someone
        else may have edited them) and only the hosts' keys are replaced."""
        path = self._doc.path
        try:
            fresh = InventoryDocument.load(path)
        except ConfigError as e:
            return str(e)
        if self._hosts_keys(fresh.data) != self._doc_base:
            return (f"{path.name} è stato modificato da un altro programma dopo l'apertura delle "
                    f"Impostazioni: chiudile e riaprile (le modifiche agli host non sono state "
                    f"salvate).")
        for key in list(fresh.data):
            if key not in self._PREF_KEYS:
                del fresh.data[key]
        fresh.data.update(copy.deepcopy(self._hosts_keys(self._doc.data)))
        fresh.dirty = True
        try:
            saved = fresh.save()
        except ConfigError as e:
            return str(e)
        logging.info(f"Inventory saved from the settings (backup: {saved})")
        try:
            inventory.refresh()
        except Exception as e:
            logging.debug(f"Inventory refresh after the settings save failed: {e}")
        return None

    SAVED_MESSAGE = "Impostazioni salvate."

    SAVED_MESSAGE_MS = 4000

    def _sync_footer_role(self) -> None:
        """The footer line is red for errors, green for the "salvate" note."""
        ok = self._var_error.get() == self.SAVED_MESSAGE
        theme.set_role(self._error_label, "ok" if ok else "error")

    def _flash_saved(self) -> None:
        """Say the save went through, then clear the note (unless something
        else was written to the footer meanwhile)."""
        self._var_error.set(self.SAVED_MESSAGE)

        def clear():
            if self._var_error.get() == self.SAVED_MESSAGE:
                self._var_error.set("")
        self._top.after(self.SAVED_MESSAGE_MS, clear)

    def _save(self) -> None:
        values, error = self.collect()
        if error is None:
            error = self._apply_jump_hosts()
        if error is None:
            AppSettings.last_error = ""
            try:
                error = self._on_save(values)
            except Exception as e:
                logging.error(f"Saving settings failed: {e}", exc_info=True)
                error = f"Errore nel salvataggio: {e}"
            if error is None and AppSettings.last_error:
                error = AppSettings.last_error      # the shared file refused the write
        if error is None:
            error = self._write_files()
        if error:
            self._var_error.set(error)
            return
        if self._pending_inv_path is not None:
            AppSettings.set_inventory_path(self._pending_inv_path)
            logging.info(f"Inventory file chosen in the settings: {self._pending_inv_path}")
        # The window stays open: the settings are applied, so reload the working
        # copies from what is now on disk (no pending edits, clean config copy,
        # credentials as written) and say so. Annulla / the X close it.
        self._load_values()
        self._flash_saved()
