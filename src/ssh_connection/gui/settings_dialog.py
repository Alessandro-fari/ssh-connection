"""
Settings dialog (tkinter), Windows 11 style: navigation pane on the left,
pages made of "setting cards" on the right, Salva / Annulla at the bottom.

Same pre-warm pattern as the search popup, and actually the SAME Tk
interpreter: the dialog is a Toplevel of the SearchPopup root, built and
driven exclusively through `SearchPopup.run_on_ui()`. Tcl is not
thread-safe and a second Tk() on another thread would be a second
interpreter with its own mainloop — sharing one thread avoids both issues.
The window is built hidden at startup; opening it only reloads the values
and deiconifies it, so it appears instantly. Closing only hides it.

Pages: Generale (hotkey, autostart, text editor, the configuration file — see below —,
keepalive, tunnel timeout, and the notifications and sessions — terminal mode, automatic
reconnection — in sections at the bottom: the page scrolls), Aspetto
(dark theme — previewed at once, reverted by Annulla — and the PROD console
scheme), Host (jump host addresses, add / edit / delete hosts of
~/.ssh/config through `SshConfigDocument` — or of the JSON inventory through
`InventoryDocument` when it is active —, each with its extra forwarded
ports), Utente e password (fields
written into ~/.m2/settings.xml), Preferiti, Gruppi (free-form groups of hosts,
independent of the TEST/PROD sections), Backup (export / import of everything,
see config.backup), Info.

"Salva" applies and writes everything but leaves the window open, with a
"Impostazioni salvate." note; Annulla or the X close it.

Nothing is written before "Salva": host edits change an in-memory copy of
the config (written with a backup in config.bak), the credentials are
written only when changed, the preferences go to `on_save(values)` — it
runs on the Tk thread and returns None or an error message (e.g. hotkey
already taken), which is shown and keeps the dialog open.

Importing a backup follows the same rule: the file is validated as a whole
(`backup.plan_import`) and then *loaded into the dialog* — widgets, working
copies of favorites and groups, the config document, the credential fields —
so it is applied by "Salva" through the usual path (hotkey rebind with its
conflict check, theme, autostart) and discarded by "Annulla". Nothing is
written to disk by the import itself.

Configuration file (Generale): the path of the JSON inventory (a local pointer, valid from
the next start, written by "Salva"), "Apri", and "Migra da ~/.ssh/config" (verified with
`ssh -G` on a worker thread; an existing file is replaced only after a confirmation, with a
.bak copy). With the inventory active "Salva" writes the hosts as a read-modify-write of the
JSON (the preferences are written by `on_save` / AppSettings, the other keys of the file are
left alone) and refuses if the hosts changed on disk since the dialog was loaded.

Hotkey field: the user clicks it and presses the combination. While it has
the focus the global hotkey is suspended (`hotkey_suspend(True)`), otherwise
pressing the current combination would be swallowed by RegisterHotKey and
open the search popup instead of reaching the field.
"""

import copy
import hashlib
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from ..config import autostart
from ..config import backup
from ..config import inventory, inventory_setup
from ..config.inventory import InventoryDocument
from ..config.app_settings import (AUTO_RECONNECT_ENVS, DEFAULTS, LIMITS, NOTIFICATION_KINDS,
                                   TERMINAL_MODES, AppSettings)
from ..config.config_loader import ConfigLoader
from ..ssh import console_themes
from ..ssh.ssh_config_editor import ENVS, ConfigError, HostEntry, PortForward, SshConfigDocument
from . import scheme_widgets, text_editor, theme
from .hotkey_manager import KEYS, MODIFIERS, parse_binding
from .search_dialog import _force_foreground
from .theme import px

LOG_FILE = Path.home() / "ssh_connection_debug.log"

PAGES = (("general", "Generale", "settings"), ("appearance", "Aspetto", "color"),
         ("hosts", "Host", "host"), ("account", "Utente e password", "account"),
         ("favorites", "Preferiti", "star"), ("groups", "Gruppi", "folder"),
         ("backup", "Backup", "download"), ("info", "Info", "info"))

# Tk keysym of a modifier key -> our modifier name
_MOD_KEYSYMS = {
    "Control_L": "Ctrl", "Control_R": "Ctrl",
    "Shift_L": "Shift", "Shift_R": "Shift",
    "Alt_L": "Alt", "Alt_R": "Alt",
    "Win_L": "Win", "Win_R": "Win",
}

_HOTKEY_HINT = "Clicca il campo e premi la combinazione (es. Ctrl+Shift+Space)."

_VK_TO_KEY = {vk: name for name, vk in KEYS.items()}

# short labels of the terminal modes (the long ones of TERMINAL_MODES go in the hint)
_TERMINAL_LABELS = {"separate": "Finestre separate", "tabs_env": "Per ambiente",
                    "tabs_all": "Finestra unica"}


def binding_from_keys(mods: Set[str], keysym: str, keycode: Optional[int] = None) -> Optional[str]:
    """Pressed modifiers + final key -> 'Ctrl+Shift+Space', or None if the
    key is not supported or the combination is not valid.

    On Windows Tk's `keycode` is the virtual-key code: it is preferred over
    the keysym, which depends on the layout and on Shift (Shift+1 is
    'exclam' on an Italian keyboard, but VK 0x31 either way)."""
    if keycode in _VK_TO_KEY:
        key = _VK_TO_KEY[keycode]
    elif keysym == "space":
        key = "Space"
    elif len(keysym) == 1 and keysym.isalnum():
        key = keysym.upper()
    elif keysym.upper() in KEYS:          # F1..F12
        key = keysym.upper()
    else:
        return None
    binding = "+".join([n for n, _ in MODIFIERS if n in mods] + [key])
    return binding if parse_binding(binding) else None


class SettingsDialog:
    # Window size at the first open, and the smallest it can be shrunk to: wide
    # enough for the two button rows of the Gruppi page (tests check it).
    DEFAULT_SIZE = (1040, 680)
    MIN_SIZE = (920, 600)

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

    # ------------------------------------------------------------------
    # Public API (any thread)

    def prewarm(self) -> None:
        self._ui.run_on_ui(self._build)

    def show(self, page: Optional[str] = None) -> None:
        self._ui.run_on_ui(lambda: self._do_show(page))

    # ------------------------------------------------------------------
    # Tk thread: build

    def _build(self) -> None:
        if self._top is not None:
            return
        import tkinter as tk

        from . import widgets as w

        top = tk.Toplevel(self._ui.root)
        self._top = top
        top.title("SSH Connection Manager - Impostazioni")
        theme.toplevel(top)
        top.minsize(px(self.MIN_SIZE[0]), px(self.MIN_SIZE[1]))
        top.withdraw()
        top.protocol("WM_DELETE_WINDOW", self._hide)
        top.bind("<Escape>", lambda e: self._hide())

        # --- navigation pane ----------------------------------------------
        nav = theme.style(tk.Frame(top, width=px(230), pady=px(16)), "window", "nav")
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        w.label(nav, "SSH Connection Manager", "hint", "nav", size=9,
                anchor="w").pack(fill="x", padx=px(18))
        w.label(nav, "Impostazioni", "title", "nav", size=16, weight="semibold",
                anchor="w").pack(fill="x", padx=px(18), pady=(0, px(14)))
        self._sidebar = w.Sidebar(nav, PAGES, self._show_page, width=230)
        self._sidebar.pack(fill="both", expand=True)

        # --- content + footer ---------------------------------------------
        right = theme.style(tk.Frame(top), "window")
        right.pack(side="left", fill="both", expand=True)
        foot = theme.style(tk.Frame(right, padx=px(24), pady=px(14)), "window")
        foot.pack(side="bottom", fill="x")
        w.Divider(right, "bg").pack(side="bottom", fill="x")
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

    def _show_page(self, key: str) -> None:
        for k, page in self._pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

    def _page_general(self, page, w, tk) -> None:
        # Generale also holds the notifications and the sessions (terminals,
        # reconnection): more than fits the window, so this page scrolls.
        scroll = w.ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        page = scroll.inner
        card = w.Card(page)
        card.pack(fill="x")
        self._var_hotkey = tk.StringVar()
        self._var_hotkey_hint = tk.StringVar(value=_HOTKEY_HINT)

        def hotkey_control(parent):
            box = theme.style(tk.Frame(parent), "window", "card")
            entry = theme.style(tk.Entry(box, textvariable=self._var_hotkey, font=theme.font(11),
                                         justify="center", cursor="hand2", width=18,
                                         state="readonly"), "entry")
            entry.pack(side="left", ipady=px(4))
            w.Button(box, "Predefinita", self._reset_hotkey, surface="card").pack(
                side="left", padx=(px(8), 0))
            self._hotkey_entry = entry
            return box
        w.setting_row(card, "Scorciatoia ricerca host", control=hotkey_control, first=True,
                      textvariable=self._var_hotkey_hint)
        entry = self._hotkey_entry
        entry.bind("<FocusIn>", self._capture_start)
        entry.bind("<FocusOut>", self._capture_end)
        entry.bind("<KeyPress>", self._on_key_press)
        entry.bind("<KeyRelease>", self._on_key_release)

        self._var_autostart = tk.BooleanVar()
        self._var_autostart_hint = tk.StringVar()
        w.setting_row(card, "Avvia automaticamente con Windows",
                      control=lambda p: w.Toggle(p, self._var_autostart),
                      textvariable=self._var_autostart_hint)

        self._var_editor = tk.StringVar()
        self._editor_choices: List[Tuple[str, str]] = []

        def editor_control(parent):
            from tkinter import ttk
            box = theme.style(tk.Frame(parent), "window", "card")
            self._editor_combo = theme.style(
                ttk.Combobox(box, textvariable=self._var_editor, state="readonly", width=24,
                             font=theme.font(10)), "combo")
            self._editor_combo.pack(side="left")
            w.Button(box, "Sfoglia...", self._browse_editor, surface="card").pack(
                side="left", padx=(px(8), 0))
            return box
        _, _, desc = w.setting_row(
            card, "Editor dei file di testo",
            "Per i pulsanti Apri (config, log...) e i file di Cerca file. "
            "\"Chiedi ogni volta\": scelta con Solo questa volta / Sempre.",
            control=editor_control)
        desc.configure(wraplength=px(300))     # the combo + button take the rest

        self._section_inventory(page, w, tk)

        w.section_title(page, "Connessioni").pack(fill="x", pady=(px(18), px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._var_keepalive = tk.StringVar()
        self._var_tunnel = tk.StringVar()

        def spin(var, key, step):
            lo, hi = LIMITS[key]
            return lambda p: theme.style(tk.Spinbox(p, from_=lo, to=hi, increment=step, width=7,
                                                    textvariable=var, font=theme.font(10),
                                                    justify="right"), "spinbox")
        w.setting_row(card, "Intervallo keepalive (secondi)",
                      "Ogni quanto i jump host eseguono 'date' per tenere viva la sessione e i "
                      "tunnel.", control=spin(self._var_keepalive, "keepalive_interval", 30),
                      first=True)
        w.setting_row(card, "Timeout attesa tunnel (secondi)",
                      "Quanto aspettare il tunnel del jump host, compreso il tempo per il token.",
                      control=spin(self._var_tunnel, "tunnel_timeout", 10))
        w.label(page, "Keepalive e timeout valgono dalla prossima connessione aperta.", "hint",
                size=9, anchor="w").pack(fill="x", pady=(px(6), 0))
        self._section_notifications(page, w, tk)
        self._section_sessions(page, w, tk)

    def _section_inventory(self, page, w, tk) -> None:
        w.section_title(page, "File di configurazione").pack(fill="x", pady=(px(18), px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._var_inv_path = tk.StringVar()
        self._var_inv_note = tk.StringVar()

        def path_buttons(parent):
            box = theme.style(tk.Frame(parent), "window", "card")
            w.Button(box, "Cambia...", self._change_inventory, surface="card").pack(side="left")
            w.Button(box, "Apri", self._open_inventory, surface="card", width=7).pack(
                side="left", padx=(px(8), 0))
            return box
        w.setting_row(card, "File degli host (JSON)", first=True, control=path_buttons,
                      textvariable=self._var_inv_path)
        w.setting_row(card, "Migra da ~/.ssh/config",
                      "Crea il file JSON dal tuo ~/.ssh/config (che non viene toccato), dopo aver "
                      "verificato ogni host con ssh -G.",
                      control=lambda p: w.Button(p, "Migra...", self._migrate, surface="card",
                                                 width=12))
        w.label(page, "Host, tunnel, gruppi e preferenze condivise stanno in un solo file: "
                      "scegliendo una cartella di rete lo usa chi lo apre da lì. Il cambio di file "
                      "vale dal prossimo avvio dell'app (dopo Salva).", "hint", size=9,
                anchor="w", justify="left", wraplength=px(620)).pack(fill="x", pady=(px(6), 0))
        w.label(page, "", "hint", size=9, anchor="w", justify="left", wraplength=px(620),
                textvariable=self._var_inv_note).pack(fill="x", pady=(px(4), 0))

    def _page_appearance(self, page, w, tk) -> None:
        card = w.Card(page)
        card.pack(fill="x")
        self._var_dark = tk.BooleanVar()
        w.setting_row(card, "Tema scuro",
                      "One Half Dark, come Windows Terminal. Vale per Cerca host, Cerca file e "
                      "Impostazioni; l'anteprima è immediata, Annulla la toglie.",
                      control=lambda p: w.Toggle(p, self._var_dark,
                                                 command=lambda: theme.use(self._var_dark.get())),
                      first=True)

        def prod_picker(parent):
            self._prod_picker = scheme_widgets.SchemePicker(
                parent, "Nessuno (nessun colore)", console_themes.NO_THEME, surface="card",
                width=22, preview_width=200)
            self._var_prod_theme = self._prod_picker.var      # holds the scheme name
            self._prod_theme_combo = self._prod_picker.combo
            return self._prod_picker
        w.setting_row(card, "Tema delle console PROD",
                      "Schema colori dei terminali PROD, tra quelli di Windows Terminal e gli "
                      "importati. Vale per i PROD che stanno in nessun gruppo o in gruppi senza "
                      "schema: se il gruppo ne ha uno, vince quello. Tutte le console hanno il titolo [TEST]/[PROD] host.",
                      control=prod_picker)

        self._var_schemes_info = tk.StringVar()

        def scheme_buttons(parent):
            frame = theme.style(tk.Frame(parent), "window", "card")
            w.Button(frame, "Importa...", self._import_schemes).pack(side="left")
            w.Button(frame, "Rimuovi...", self._remove_imported_schemes).pack(
                side="left", padx=(px(8), 0))
            return frame
        w.setting_row(card, "Schemi colori",
                      control=scheme_buttons, textvariable=self._var_schemes_info)

    def _page_hosts(self, page, w, tk) -> None:
        from tkinter import ttk
        w.section_title(page, "Jump host").pack(fill="x", pady=(0, px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._var_jump: Dict[str, tk.StringVar] = {}
        self._jump_rows: Dict[str, tuple] = {}
        for i, env in enumerate(ENVS):
            var = tk.StringVar()
            self._var_jump[env] = var
            row, entry, desc = w.setting_row(
                card, env, f"Indirizzo del jump host {env}.", first=(i == 0),
                control=lambda p, v=var: theme.style(
                    tk.Entry(p, textvariable=v, font=theme.font(10), width=22), "entry"))
            entry.grid_configure(ipady=px(4))
            self._jump_rows[env] = (row.grid_slaves(row=0, column=0)[0], entry, desc)

        head = theme.style(tk.Frame(page), "window")
        head.pack(fill="x", pady=(px(18), px(6)))
        w.section_title(head, "Host").pack(side="left")
        bar = theme.style(tk.Frame(page), "window")
        bar.pack(fill="x", pady=(0, px(6)))
        self._var_host_search = tk.StringVar()
        w.SearchEntry(bar, self._var_host_search, "Cerca host...").pack(
            side="left", fill="x", expand=True)
        self._var_host_search.trace_add("write", lambda *_: self._refresh_host_table())
        w.Button(bar, "Elimina", self._delete_host).pack(side="right")
        w.Button(bar, "Modifica...", self._edit_host).pack(side="right", padx=(px(8), px(8)))
        w.Button(bar, "Aggiungi host...", self._add_host, "primary").pack(side="right",
                                                                          padx=(px(8), 0))

        self._var_hosts_hint = tk.StringVar()
        w.label(page, "", "hint", size=9, anchor="w", justify="left", wraplength=px(620),
                textvariable=self._var_hosts_hint).pack(side="bottom", fill="x", pady=(px(6), 0))
        tframe = theme.style(tk.Frame(page), "field_frame")
        tframe.pack(fill="both", expand=True)
        cols = (("env", "Ambiente", 75), ("dest", "Server", 130), ("port", "Porta locale", 85),
                ("fwd", "Porte inoltrate", 120), ("desc", "Descrizione", 160))
        tree = theme.style(ttk.Treeview(tframe, columns=[c for c, _, _ in cols],
                                        show="tree headings", selectmode="browse", height=8),
                           "tree")
        tree.heading("#0", text="Nome", anchor="w")
        tree.column("#0", width=px(140), stretch=False)
        for c, title, width in cols:
            tree.heading(c, text=title, anchor="w")
            tree.column(c, width=px(width), anchor="w", stretch=(c == "desc"))
        tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb = ttk.Scrollbar(tframe, orient="vertical", command=tree.yview)
        sb.pack(side="right", fill="y", pady=1)
        tree.configure(yscrollcommand=sb.set)
        tree.bind("<Double-Button-1>", lambda e: self._edit_host())
        tree.bind("<Return>", lambda e: self._edit_host())
        tree.bind("<Delete>", lambda e: self._delete_host())
        self._host_tree = tree

    def _page_account(self, page, w, tk) -> None:
        card = w.Card(page)
        card.pack(fill="x")
        self._var_user = tk.StringVar()
        self._var_password = tk.StringVar()
        row, entry, _ = w.setting_row(
            card, "Nome utente",
            "Con o senza dominio (es. DOMINIO\\nome.cognome): il dominio viene tolto al login.",
            control=lambda p: theme.style(tk.Entry(p, textvariable=self._var_user,
                                                   font=theme.font(10), width=28), "entry"),
            first=True)
        entry.grid_configure(ipady=px(4))

        def password_control(parent):
            box = theme.style(tk.Frame(parent), "window", "card")
            self._password_entry = theme.style(
                tk.Entry(box, textvariable=self._var_password, font=theme.font(10), width=24,
                         show="•"), "entry")
            self._password_entry.pack(side="left", ipady=px(4))
            w.IconButton(box, "eye", self._toggle_password, "card",
                         tooltip="Mostra / nascondi").pack(side="left", padx=(px(4), 0))
            return box
        w.setting_row(card, "Password",
                      "Usata per il login su tutti gli host; viene digitata solo nel terminale "
                      "della connessione.", control=password_control)
        self._var_creds_path = tk.StringVar()
        w.setting_row(card, "File", control=lambda p: w.Button(
            p, "Apri file", self._open_credentials, surface="card"),
            textvariable=self._var_creds_path)
        self._var_info = tk.StringVar()
        w.label(page, "", "hint", size=9, anchor="w", justify="left", wraplength=px(620),
                textvariable=self._var_info).pack(fill="x", pady=(px(8), 0))

    def _page_favorites(self, page, w, tk) -> None:
        self._var_fav_filter = tk.StringVar()
        bar = theme.style(tk.Frame(page), "window")
        bar.pack(fill="x")
        w.SearchEntry(bar, self._var_fav_filter, "Filtra host...").pack(
            side="left", fill="x", expand=True)
        w.Button(bar, "Aggiungi ai preferiti", self._add_favorite, "primary").pack(
            side="left", padx=(px(8), 0))
        self._var_fav_filter.trace_add("write", lambda *_: self._refresh_hosts())
        self._hosts_list = w.ListView(page, height=6, detail_width=60)
        self._hosts_list.pack(fill="both", expand=True, pady=(px(6), 0))
        self._hosts_list.bind("<Double-Button-1>", lambda e: self._add_favorite())

        w.section_title(page, "Preferiti — in cima al menu e alla ricerca, in quest'ordine").pack(
            fill="x", pady=(px(16), px(6)))
        favrow = theme.style(tk.Frame(page), "window")
        favrow.pack(fill="both", expand=True)
        self._fav_list = w.ListView(favrow, height=5, detail_width=150)
        self._fav_list.pack(side="left", fill="both", expand=True)
        self._fav_list.bind("<Double-Button-1>", lambda e: self._remove_favorite())
        side = theme.style(tk.Frame(favrow), "window")
        side.pack(side="left", fill="y", padx=(px(8), 0))
        for text, cmd in (("Su", lambda: self._move_favorite(-1)),
                          ("Giù", lambda: self._move_favorite(1)),
                          ("Rimuovi", self._remove_favorite)):
            w.Button(side, text, cmd, width=8).pack(fill="x", pady=(0, px(6)))

        rec = theme.style(tk.Frame(page), "window")
        rec.pack(fill="x", pady=(px(10), 0))
        self._var_recents = tk.StringVar()
        w.label(rec, "", "hint", size=9, textvariable=self._var_recents).pack(side="left")
        w.Button(rec, "Svuota recenti", self._clear_recents).pack(side="right")

    def _page_groups(self, page, w, tk) -> None:
        w.label(page, "Raggruppa gli host per tema (es. Settlement, Finance), a prescindere da "
                "TEST e PROD: un host può stare in più gruppi, o in nessuno.", "hint", size=9,
                anchor="w", justify="left", wraplength=px(620)).pack(fill="x", pady=(0, px(8)))
        body = theme.style(tk.Frame(page), "window")
        body.pack(fill="both", expand=True)
        body.rowconfigure(1, weight=1)
        w.section_title(body, "Gruppi").grid(row=0, column=0, sticky="w", pady=(0, px(6)))
        w.section_title(body, "Host del gruppo").grid(row=0, column=1, sticky="w",
                                                      padx=(px(12), 0), pady=(0, px(6)))
        self._group_list = w.ListView(body, height=5, detail_width=50)
        self._group_list.grid(row=1, column=0, sticky="nsew")
        self._group_list.bind("<<ListboxSelect>>", lambda e: self._refresh_group_hosts())
        self._group_hosts = w.ListView(body, height=5, detail_width=90)
        self._group_hosts.grid(row=1, column=1, sticky="nsew", padx=(px(12), 0))
        self._group_hosts.tree.configure(selectmode="extended")
        self._group_hosts.bind("<Delete>", lambda e: self._remove_group_hosts())
        left = theme.style(tk.Frame(body), "window")
        left.grid(row=2, column=0, sticky="w", pady=(px(8), 0))
        for text, cmd, kind in (("Aggiungi", self._add_group, "primary"),
                                ("Rinomina", self._rename_group, "button"),
                                ("Elimina", self._delete_group, "button"),
                                ("Su", lambda: self._move_group(-1), "button"),
                                ("Giù", lambda: self._move_group(1), "button")):
            w.Button(left, text, cmd, kind).pack(side="left", padx=(0, px(6)))
        right = theme.style(tk.Frame(body), "window")
        right.grid(row=2, column=1, sticky="w", padx=(px(12), 0), pady=(px(8), 0))
        w.Button(right, "Aggiungi host...", self._add_group_hosts, "primary").pack(
            side="left", padx=(0, px(6)))
        w.Button(right, "Rimuovi", self._remove_group_hosts).pack(side="left")

        # Look of the selected group: tab colour and console scheme. It applies to
        # the hosts of the group; PROD keeps its title and banner, and its own
        # tab colour / scheme where the group sets none.
        card = w.Card(body)
        card.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(px(10), 0))
        inner = theme.style(tk.Frame(card, padx=px(16), pady=px(12)), "window", "card")
        inner.pack(fill="x")
        inner.columnconfigure(0, weight=1)
        inner.columnconfigure(1, weight=1)
        self._var_style_title = tk.StringVar()
        w.label(inner, "", surface="card", anchor="w",
                textvariable=self._var_style_title).grid(row=0, column=0, columnspan=2, sticky="w")
        w.label(inner, "Colore della scheda", "hint", "card", size=9, anchor="w").grid(
            row=1, column=0, sticky="w", pady=(px(6), px(4)))
        w.label(inner, "Schema colori del terminale", "hint", "card", size=9, anchor="w").grid(
            row=1, column=1, sticky="w", padx=(px(16), 0), pady=(px(6), px(4)))
        self._group_color = scheme_widgets.ColorPicker(inner, on_change=self._group_color_changed)
        self._group_color.grid(row=2, column=0, sticky="nw")
        self._group_scheme = scheme_widgets.SchemePicker(
            inner, "Nessuno (predefinito)", "", on_change=self._group_scheme_changed,
            anchor="w", width=24)
        self._group_scheme.grid(row=2, column=1, sticky="nw", padx=(px(16), 0))
        w.label(inner, "Valgono per gli host del gruppo (colore: scheda di Windows Terminal). "
                "Su PROD restano il titolo [PROD] e il banner rosso; senza colore o schema di "
                "gruppo, PROD usa la scheda rossa e il tema delle console PROD.", "hint", "card", size=8, anchor="w", justify="left",
                wraplength=px(600)).grid(row=3, column=0, columnspan=2, sticky="w",
                                         pady=(px(8), 0))
        # Each column is at least as wide as its row of buttons (measured, so it
        # holds at any DPI scale): equal halves cut "Giù" off at the default size.
        body.update_idletasks()
        body.columnconfigure(0, weight=3, minsize=left.winfo_reqwidth())
        body.columnconfigure(1, weight=2, minsize=right.winfo_reqwidth() + px(12))

    def _section_notifications(self, page, w, tk) -> None:
        w.section_title(page, "Notifiche").pack(fill="x", pady=(px(18), px(2)))
        w.label(page, "Notifiche di Windows (balloon della tray) da mostrare:", "hint", size=9,
                anchor="w").pack(fill="x", pady=(0, px(8)))
        card = w.Card(page)
        card.pack(fill="x")
        self._notif_vars = {}
        for i, (kind, text) in enumerate(NOTIFICATION_KINDS.items()):
            v = tk.BooleanVar()
            self._notif_vars[kind] = v
            w.setting_row(card, text, control=lambda p, v=v: w.Toggle(p, v), first=(i == 0))

    def _section_sessions(self, page, w, tk) -> None:
        w.section_title(page, "Terminali").pack(fill="x", pady=(px(18), px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._var_terminal = tk.StringVar()

        def combo(parent):
            from tkinter import ttk
            self._terminal_combo = theme.style(
                ttk.Combobox(parent, textvariable=self._var_terminal, state="readonly", width=18,
                             font=theme.font(10), values=list(_TERMINAL_LABELS.values())),
                "combo")
            return self._terminal_combo
        w.setting_row(card, "Come aprire i terminali",
                      "Finestre separate: una console per host. Per ambiente: una finestra di "
                      "Windows Terminal per TEST e una per PROD, una scheda per host con il suo "
                      "nome. Finestra unica: tutte le schede insieme.",
                      control=combo, first=True)
        self._var_terminal_hint = tk.StringVar()
        w.label(page, "", "hint", size=9, anchor="w", justify="left", wraplength=px(620),
                textvariable=self._var_terminal_hint).pack(fill="x", pady=(px(6), 0))

        w.section_title(page, "Riconnessione automatica").pack(fill="x", pady=(px(18), px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._reconnect_vars: Dict[str, tk.BooleanVar] = {}
        hints = {"TEST": "Se una sessione TEST cade (rete, VPN, timeout) l'app prova a "
                         "riaprirla da sola.",
                 "PROD": "Disattivata di default: su PROD ogni connessione resta una scelta "
                         "deliberata. Il login di PROD richiede comunque un nuovo token 2FA "
                         "(Init PROD)."}
        for i, env in enumerate(AUTO_RECONNECT_ENVS):
            v = tk.BooleanVar()
            self._reconnect_vars[env] = v
            w.setting_row(card, env, hints.get(env, ""), first=(i == 0),
                          control=lambda p, v=v: w.Toggle(p, v))
        w.label(page, "Le scelte valgono dalla prossima connessione aperta.", "hint", size=9,
                anchor="w").pack(fill="x", pady=(px(6), 0))

    def _page_backup(self, page, w, tk) -> None:
        w.section_title(page, "Esporta").pack(fill="x", pady=(0, px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        self._var_exp = {"preferences": tk.BooleanVar(value=True),
                         "ssh_config": tk.BooleanVar(value=True),
                         "credentials": tk.BooleanVar(value=False)}
        for i, section in enumerate(backup.SECTIONS):
            desc = ("Cifrati con la passphrase: nel file non compaiono mai in chiaro."
                    if section == "credentials" else "")
            w.setting_row(card, backup.SECTION_LABELS[section], desc, first=(i == 0),
                          control=lambda p, v=self._var_exp[section]: w.Toggle(p, v))
        self._var_pass1, self._var_pass2 = tk.StringVar(), tk.StringVar()

        def pass_control(parent):
            box = theme.style(tk.Frame(parent), "window", "card")
            for var in (self._var_pass1, self._var_pass2):
                e = theme.style(tk.Entry(box, textvariable=var, font=theme.font(10), width=14,
                                         show="•"), "entry")
                e.pack(side="left", ipady=px(4), padx=(0, px(6)))
            return box
        w.setting_row(card, "Passphrase delle credenziali",
                      "Scrivila due volte. Serve solo se esporti utente e password: senza non "
                      "si possono recuperare.", control=pass_control)
        w.setting_row(card, "Esporta in un file",
                      "Esporta ciò che è salvato: premi prima Salva per includere le modifiche.",
                      control=lambda p: w.Button(p, "Esporta...", self._export, "primary",
                                                 surface="card", width=12))
        w.section_title(page, "Importa").pack(fill="x", pady=(px(18), px(6)))
        card = w.Card(page)
        card.pack(fill="x")
        w.setting_row(card, "Importa da un file",
                      "Accetta un backup, il vecchio file delle preferenze o un config SSH. "
                      "Il contenuto viene caricato nelle Impostazioni e si applica con Salva "
                      "(Annulla lo scarta).", first=True,
                      control=lambda p: w.Button(p, "Importa...", self._import, surface="card",
                                                 width=12))
        self._var_backup_info = tk.StringVar()
        w.label(page, "", "hint", size=9, anchor="w", justify="left", wraplength=px(620),
                textvariable=self._var_backup_info).pack(fill="x", pady=(px(8), 0))

    def _page_info(self, page, w, tk) -> None:
        card = w.Card(page)
        card.pack(fill="x")
        w.setting_row(card, "SSH Connection Manager", f"Versione {self._version}", first=True)
        self._var_info_config = tk.StringVar()
        w.setting_row(card, "File degli host", textvariable=self._var_info_config,
                      control=lambda p: w.Button(p, "Apri", self._open_inventory,
                                                 surface="card", width=7))
        for title, path in (("Utente e password", ConfigLoader.maven_settings_path()),
                            ("Preferenze", AppSettings.path),
                            ("Log", LOG_FILE)):
            opener = (self._open_credentials if title == "Utente e password"
                      else lambda p=path: self._open(p))
            w.setting_row(card, title, str(path),
                          control=lambda parent, o=opener: w.Button(parent, "Apri", o,
                                                                    surface="card", width=7))
        w.label(page, "Modificare i file a mano resta possibile: le pagine Host e Utente e "
                      "password lo fanno per te senza toccare il resto del file.", "hint", size=9,
                anchor="w", justify="left", wraplength=px(620)).pack(fill="x", pady=(px(8), 0))

    # ------------------------------------------------------------------
    # Tk thread: values

    def _load_values(self) -> None:
        cfg = AppSettings.all()
        self._saved = False
        self._set_binding(cfg["hotkey"])
        self._var_hotkey_hint.set(_HOTKEY_HINT)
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
        self._var_terminal.set(_TERMINAL_LABELS.get(cfg["terminal_mode"],
                                                    _TERMINAL_LABELS[DEFAULTS["terminal_mode"]]))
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

    def _load_config_doc(self) -> None:
        self._doc_base = None
        try:
            if inventory.is_active():
                self._doc = InventoryDocument.load(inventory.inventory_path())
                self._doc_base = self._hosts_keys(self._doc.data)
            else:
                self._doc = SshConfigDocument.load(self._ssh_config_path)
        except ConfigError as e:
            self._doc = None
            self._var_hosts_hint.set(str(e))
        self._refresh_config_widgets()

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

    def _refresh_config_widgets(self) -> None:
        """Jump host fields and host table from the working copy `self._doc`."""
        for env in ENVS:
            title, entry, desc = self._jump_rows[env]
            jump = self._doc.jump_host(env) if self._doc else None
            entry_host = self._doc.host(jump) if jump else None
            title.configure(text=jump or env)
            self._var_jump[env].set(entry_host.hostname if entry_host else "")
            entry.configure(state="normal" if entry_host else "disabled")
            if desc is not None:
                desc.configure(text=f"Indirizzo del jump host {env}: gli host {env} passano dai "
                                    f"suoi tunnel." if entry_host else
                               f"Nessun host login_... nella sezione {env} del config.")
        self._refresh_host_table()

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
        if not self._saved and theme.is_dark() != AppSettings.get("dark_theme"):
            theme.use(AppSettings.get("dark_theme"))       # drop the preview
        if self._top is not None:
            self._top.withdraw()
        return "break"

    # ------------------------------------------------------------------
    # Hotkey capture

    def _set_binding(self, binding: str) -> None:
        self._binding = binding
        self._var_hotkey.set(binding)

    def _reset_hotkey(self) -> None:
        self._set_binding(DEFAULTS["hotkey"])
        self._var_hotkey_hint.set("Ripristinata la scorciatoia predefinita.")
        self._top.focus_set()

    def _capture_start(self, _event=None) -> None:
        if self._capturing:
            return
        self._capturing = True
        self._pressed.clear()
        if self._hotkey_suspend:
            self._hotkey_suspend(True)
        self._var_hotkey_hint.set("Premi la combinazione... (Esc annulla)")

    def _capture_end(self, _event=None) -> None:
        if not self._capturing:
            return
        self._capturing = False
        self._pressed.clear()
        self._var_hotkey.set(self._binding)
        if self._hotkey_suspend:
            self._hotkey_suspend(False)
        self._var_hotkey_hint.set(_HOTKEY_HINT)

    def _on_key_press(self, event) -> str:
        keysym = event.keysym
        if keysym in _MOD_KEYSYMS:
            self._pressed.add(_MOD_KEYSYMS[keysym])
            # Live preview of the modifiers being held.
            self._var_hotkey.set("+".join(n for n, _ in MODIFIERS if n in self._pressed) + "+...")
            return "break"
        if keysym == "Escape" and not self._pressed:
            self._top.focus_set()           # cancel: FocusOut restores the value
            return "break"
        if keysym == "Tab" and not self._pressed:
            return None                     # let Tab move the focus
        binding = binding_from_keys(self._pressed, keysym, event.keycode)
        if binding is None:
            self._var_hotkey_hint.set(
                "Combinazione non valida: serve almeno un modificatore (Ctrl, Shift, Alt, Win) "
                "e un tasto tra lettere, numeri, Spazio, F1-F12.")
            self._var_hotkey.set(self._binding)
            return "break"
        self._set_binding(binding)
        self._var_hotkey_hint.set(f"Nuova scorciatoia: {binding}  (Salva per applicarla)")
        self._top.focus_set()               # done: leave the field
        return "break"

    def _on_key_release(self, event) -> str:
        if event.keysym in _MOD_KEYSYMS:
            self._pressed.discard(_MOD_KEYSYMS[event.keysym])
            if self._capturing and not self._pressed:
                self._var_hotkey.set(self._binding)
        return "break"

    # ------------------------------------------------------------------
    # Hosts page

    def _host_entries(self) -> List[HostEntry]:
        return [h for h in (self._doc.hosts() if self._doc else []) if not h.is_jump]

    def _refresh_host_table(self, select: Optional[str] = None) -> None:
        tree = self._host_tree
        tree.delete(*tree.get_children())
        needle = self._var_host_search.get().strip().lower()
        seen = set()
        for h in self._host_entries():
            if needle and needle not in h.name.lower() and needle not in h.description.lower():
                continue
            iid = h.name if h.name not in seen else f"{h.name}#{len(seen)}"
            seen.add(iid)
            if h.kind == "tunnel":
                dest = h.dest if h.dest_port in (None, 22) else f"{h.dest}:{h.dest_port}"
                port = str(h.port)
            else:
                dest = h.hostname + (f":{h.port}" if h.port else "")
                port = "diretto"
            desc = h.description + ("  (definito due volte!)" if h.duplicate else "")
            fwd = ", ".join(str(f.local_port) for f in self._doc.forwards(h.name)) \
                if not h.duplicate else ""
            tree.insert("", "end", iid=iid, text=h.name, values=(h.env, dest, port, fwd, desc))
        n = len(tree.get_children())
        pending = "  Modifiche non ancora salvate: premi Salva." if (self._doc and
                                                                   self._doc.dirty) else ""
        if self._inventory_doc():
            name = self._doc.path.name
            saving = (f"prima di scrivere {name} ne viene fatta una copia ({name}.bak); gruppi, "
                      f"preferenze e il resto del file restano come sono.")
        else:
            saving = ("prima di scrivere ~/.ssh/config ne viene fatta una copia (config.bak); "
                      "commenti e altre righe restano come sono.")
        self._var_hosts_hint.set(f"{n} host. Si salva con Salva: {saving}{pending}")
        if select and tree.exists(select):
            tree.selection_set(select)
            tree.focus(select)
            tree.see(select)

    def _selected_host(self) -> Optional[HostEntry]:
        sel = self._host_tree.selection()
        if not sel or self._doc is None:
            return None
        name = sel[0].split("#")[0]
        return next((h for h in self._host_entries() if h.name == name), None)

    def _add_host(self) -> None:
        if self._doc is None:
            return
        HostForm(self, None).open()

    def _edit_host(self) -> None:
        entry = self._selected_host()
        if entry is None:
            self._var_error.set("Seleziona un host da modificare.")
            return
        if entry.duplicate or not entry.editable:
            self._var_error.set(f"{entry.name} è definito più volte o insieme ad altri nomi: "
                                f"correggilo a mano nel config (Info → File degli host → Apri).")
            return
        HostForm(self, entry).open()

    def _delete_host(self) -> None:
        from tkinter import messagebox
        entry = self._selected_host()
        if entry is None:
            self._var_error.set("Seleziona un host da eliminare.")
            return
        tunnel = " e il tunnel sul jump host" if entry.kind == "tunnel" else ""
        if not messagebox.askyesno(
                "Elimina host", f"Eliminare {entry.name}?\n\nVengono tolti il blocco Host, "
                f"la sua descrizione{tunnel}. Il file si aggiorna quando premi Salva.",
                parent=self._top):
            return
        try:
            self._doc.delete_host(entry.name)
        except ConfigError as e:
            self._var_error.set(str(e))
            return
        self._var_error.set("")
        self._host_forgotten(entry.name)
        self._refresh_host_table()

    def _host_renamed(self, old: str, new: str) -> None:
        """A host was renamed in the working copy of the config: follow it in the
        working copies of favorites and groups; recents are adjusted by collect().
        Like everything else it is written on "Salva"."""
        swap = lambda hosts: list(dict.fromkeys(new if h == old else h for h in hosts))
        self._favorites = swap(self._favorites)
        self._groups = {g: swap(h) for g, h in self._groups.items()}
        self._host_changes.append((old, new))
        self._refresh_favorites()
        self._refresh_groups()

    def _host_forgotten(self, name: str) -> None:
        """A host was deleted from the working copy of the config."""
        self._favorites = [h for h in self._favorites if h != name]
        self._groups = {g: [h for h in hosts if h != name] for g, hosts in self._groups.items()}
        self._host_changes.append((name, None))
        self._refresh_favorites()
        self._refresh_groups()

    def _recents_after_changes(self) -> List[str]:
        recents = self._pending_prefs.get("recents", AppSettings.get("recents"))
        for old, new in self._host_changes:
            recents = [new if h == old else h for h in recents if new is not None or h != old]
        return list(dict.fromkeys(recents))

    # ------------------------------------------------------------------
    # Account page

    def _toggle_password(self) -> None:
        e = self._password_entry
        e.configure(show="" if e.cget("show") else "•")

    # ------------------------------------------------------------------
    # Favorites

    def _refresh_hosts(self) -> None:
        needle = self._var_fav_filter.get().strip().lower()
        lb = self._hosts_list
        lb.delete(0, "end")
        self._shown_hosts = []
        for env, hosts in self._envs:
            for h in hosts:
                if needle and needle not in h.lower():
                    continue
                self._shown_hosts.append(h)
                mark = "★  " if h in self._favorites else ""
                lb.insert("end", f"  {mark}{h}", detail=env)
        if self._shown_hosts:
            lb.selection_set(0)

    def _refresh_favorites(self, select: Optional[int] = None) -> None:
        lb = self._fav_list
        lb.delete(0, "end")
        for h in self._favorites:
            env = self._env_of.get(h)
            lb.insert("end", f"  {h}", detail=env or "non più nel config")
        if not self._favorites:
            lb.insert("end", "  Nessun preferito: scegli un host sopra e premi Aggiungi",
                      tags=("muted",))
        elif select is not None:
            select = max(0, min(select, len(self._favorites) - 1))
            lb.selection_set(select)
            lb.see(select)

    def _add_favorite(self) -> None:
        sel = self._hosts_list.curselection()
        if not sel:
            return
        host = self._shown_hosts[sel[0]]
        if host not in self._favorites:
            self._favorites.append(host)
        self._refresh_favorites(select=self._favorites.index(host))
        self._refresh_hosts_keep(sel[0])

    def _refresh_hosts_keep(self, idx: int) -> None:
        self._refresh_hosts()
        self._hosts_list.selection_clear(0, "end")
        if idx < len(self._shown_hosts):
            self._hosts_list.selection_set(idx)
            self._hosts_list.see(idx)

    def _selected_favorite(self) -> Optional[int]:
        sel = self._fav_list.curselection()
        if not sel or not self._favorites:
            return None
        return sel[0]

    def _remove_favorite(self) -> None:
        idx = self._selected_favorite()
        if idx is None:
            return
        del self._favorites[idx]
        self._refresh_favorites(select=idx)
        self._refresh_hosts_keep(self._hosts_list.curselection()[0]
                                 if self._hosts_list.curselection() else 0)

    def _move_favorite(self, delta: int) -> None:
        idx = self._selected_favorite()
        if idx is None:
            return
        new = idx + delta
        if not 0 <= new < len(self._favorites):
            return
        favs = self._favorites
        favs[idx], favs[new] = favs[new], favs[idx]
        self._refresh_favorites(select=new)

    def _clear_recents(self) -> None:
        AppSettings.update(recents=[])
        self._var_recents.set("Recenti: 0")

    def _open_credentials(self) -> None:
        """Open ~/.m2/settings.xml (username/password of every SSH login),
        creating it from a template first if it does not exist."""
        path = ConfigLoader.maven_settings_path()
        try:
            created = ConfigLoader.ensure_maven_settings()
        except OSError as e:
            logging.error(f"Cannot create {path}: {e}")
            self._var_info.set(f"Impossibile creare {path}: {e}")
            return
        if created:
            self._var_info.set(
                f"Creato {path}: sostituisci INSERISCI_UTENTE e INSERISCI_PASSWORD e salva "
                f"(oppure compila i campi qui sopra). Vale dalla prossima connessione.")
        else:
            self._var_info.set("Le credenziali sono lette dal primo <server> del file. "
                               "Le modifiche valgono dalla prossima connessione.")
        # The text editor, not the default .xml handler (often a browser).
        self._open(path)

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

    # ------------------------------------------------------------------
    # Configuration file (Generale): where the JSON inventory is

    def _inventory_target(self) -> Path:
        """The file chosen (not yet saved) or the one the next start will use."""
        if self._pending_inv_path:
            return Path(self._pending_inv_path)
        return inventory_setup.resolve_path()

    def _inventory_status(self) -> str:
        target = self._inventory_target()
        active = Path(inventory.inventory_path()) if inventory.is_active() else None
        if active is not None and active == target:
            return f"{target}\nIn uso: host, gruppi e preferenze condivise stanno qui."
        if active is not None:
            return (f"{target}\nUsato dal prossimo avvio (ora in uso: {active})."
                    + (" Salva per confermare la scelta." if self._pending_inv_path else ""))
        last = inventory_setup.last_result()
        why = f"\n{last.message}" if last is not None and last.message else ""
        return (f"{target}\nNon in uso: gli host sono ancora letti da ~/.ssh/config."
                + (" Salva per confermare la scelta." if self._pending_inv_path else "") + why)

    def _refresh_inventory_widgets(self) -> None:
        self._var_inv_path.set(self._inventory_status())
        self._var_info_config.set(str(self._config_file()))

    def _apply_inventory_choice(self, path: Path) -> Optional[str]:
        """Stage `path` as the inventory file (written by "Salva", used from the
        next start). Returns an error message, or None. An existing file must be
        a valid inventory; a missing one will be created by the migration at start."""
        path = Path(str(path)).expanduser()
        if path.exists():
            try:
                inventory.Inventory.load(path)
            except ConfigError as e:
                return f"{path.name} non è un file di configurazione valido: {e}"
            note = (f"Dal prossimo avvio host, gruppi e preferenze si leggono da {path}. "
                    f"Salva per confermare.")
        else:
            note = (f"{path} non esiste: al prossimo avvio verrà creato dal tuo ~/.ssh/config "
                    f"(dopo la verifica con ssh -G). Salva per confermare, oppure usa Migra.")
        self._pending_inv_path = str(path)
        self._var_inv_note.set(note)
        self._refresh_inventory_widgets()
        return None

    def _change_inventory(self) -> None:
        from tkinter import filedialog
        current = self._inventory_target()
        options = {"initialfile": current.name}
        if current.parent.exists():
            options["initialdir"] = str(current.parent)
        chosen = filedialog.asksaveasfilename(
            parent=self._top, title="File di configurazione degli host",
            defaultextension=".json", confirmoverwrite=False,
            filetypes=[("Configurazione (*.json)", "*.json"), ("Tutti i file", "*.*")], **options)
        if chosen:
            self._var_error.set(self._apply_inventory_choice(Path(chosen)) or "")

    def _open_inventory(self) -> None:
        self._open(self._config_file())

    def _do_migrate(self, target: Path, overwrite: bool = False,
                    source: Optional[Path] = None) -> Tuple[bool, str]:
        """Convert ~/.ssh/config (`source`, only ever read) into the JSON at
        `target`, after `ssh -G` found every host identical. An existing `target`
        is replaced only with `overwrite` (the caller asked the user), keeping the
        previous content in <name>.bak. Slow (ssh -G per host): not for the Tk thread."""
        target = Path(target)
        prefs, groups = inventory_setup.shared_preferences()
        res = inventory.migrate(source=source, target=target, preferences=prefs, groups=groups,
                                write=not overwrite)
        if not res.ok:
            detail = res.message + (f" Prima differenza: {res.differences[0]}"
                                    if res.differences else "")
            return False, f"{detail} Non ho scritto {target}."
        if overwrite:
            doc = res.inventory
            try:
                doc.path = target
                doc._loaded_hash = hashlib.sha256(target.read_bytes()).hexdigest()
                doc.save()                       # copies the old content to <name>.bak first
            except Exception as e:
                return False, f"Verifica riuscita ma {target} non è stato scritto: {e}"
        message = f"{res.message} Scritto {target}"
        if overwrite:
            message += f" (la versione precedente è in {target.name}.bak)"
        message += ". ~/.ssh/config non è stato toccato."
        if res.warnings:
            message += f" {len(res.warnings)} avvisi nel log."
        return True, message

    def _migrate(self) -> None:
        if self._migrating:
            return
        from tkinter import messagebox
        target = self._inventory_target()
        overwrite = target.exists()
        if overwrite and not messagebox.askyesno(
                "Migra da ~/.ssh/config",
                f"{target} esiste già.\n\nSostituire i suoi host con quelli del tuo "
                f"~/.ssh/config? Preferenze e gruppi attuali vengono riportati; il contenuto "
                f"di adesso resta in {target.name}.bak.", icon="warning", default="no",
                parent=self._top):
            return
        self._migrating = True
        self._var_error.set("")
        self._var_inv_note.set("Migrazione in corso: ogni host viene verificato con ssh -G...")
        threading.Thread(target=self._migrate_worker, args=(target, overwrite), daemon=True,
                         name="InventoryMigrate").start()

    def _migrate_worker(self, target: Path, overwrite: bool) -> None:
        try:
            ok, message = self._do_migrate(target, overwrite)
        except Exception as e:
            logging.error(f"Migration from the settings failed: {e}", exc_info=True)
            ok, message = False, f"Migrazione non riuscita: {e}"
        try:
            self._ui.run_on_ui(lambda: self._migrate_done(target, ok, message))
        except Exception:
            self._migrating = False

    def _migrate_done(self, target: Path, ok: bool, message: str) -> None:
        self._migrating = False
        if not ok:
            self._var_inv_note.set("")
            self._var_error.set(message)
            return
        active = Path(inventory.inventory_path()) if inventory.is_active() else None
        if active is not None and active == target:
            # in use: the app reloads it by itself; refresh the host list if untouched
            if self._doc is not None and not self._doc.dirty:
                self._load_config_doc()
            self._var_inv_note.set(message)
        else:
            self._pending_inv_path = str(target)
            self._var_inv_note.set(message + " Dal prossimo avvio lo userò: Salva per confermare.")
        self._refresh_inventory_widgets()

    # ------------------------------------------------------------------
    # Text editor (Generale)

    def _load_editors(self, saved: str, keep_selection: bool = False) -> None:
        """Fill the editor combo: Chiedi ogni volta, the editors found, the
        saved one (even if not found any more)."""
        current = self._var_editor.get() if keep_selection else None
        found = text_editor.find_editors()
        choices = [(text_editor.ASK_LABEL, text_editor.ASK)] + found
        if saved and not any(os.path.normcase(exe) == os.path.normcase(saved)
                             for _, exe in found):
            missing = "" if Path(saved).is_file() else " (non trovato)"
            choices.append((f"{text_editor.editor_label(saved)} - {saved}{missing}", saved))
        self._editor_choices = choices
        self._editor_combo["values"] = [label for label, _ in choices]
        if keep_selection and current and current != text_editor.ASK_LABEL:
            self._var_editor.set(current)
            return
        label = next((l for l, exe in choices
                      if os.path.normcase(exe) == os.path.normcase(saved or "")),
                     text_editor.ASK_LABEL)
        self._var_editor.set(label)

    def _browse_editor(self) -> None:
        exe = text_editor.browse_executable(self._top)
        if exe:
            self._choose_editor(exe)

    def _choose_editor(self, exe: str) -> None:
        """Select `exe` in the editor combo, adding it if it is not listed."""
        for label, known in self._editor_choices:
            if os.path.normcase(known) == os.path.normcase(exe):
                self._var_editor.set(label)
                return
        label = f"{text_editor.editor_label(exe)} - {exe}"
        self._editor_choices.append((label, exe))
        self._editor_combo["values"] = [l for l, _ in self._editor_choices]
        self._var_editor.set(label)

    # ------------------------------------------------------------------
    # Groups (working copy `self._groups`, written on "Salva")

    def _group_names(self) -> List[str]:
        return list(self._groups)

    def _selected_group(self) -> Optional[str]:
        sel = self._group_list.curselection()
        names = self._group_names()
        return names[sel[0]] if sel and sel[0] < len(names) else None

    def _refresh_groups(self, select: Optional[str] = None) -> None:
        keep = select if select is not None else self._selected_group()
        lb = self._group_list
        lb.delete(0, "end")
        names = self._group_names()
        for g in names:
            lb.insert("end", f"  {g}", image=self._dot((self._group_styles.get(g) or {}).get("color", "")),
                      detail=str(len(self._groups[g])))
        if not names:
            lb.insert("end", "  Nessun gruppo: premi Aggiungi", tags=("muted",))
        elif keep in self._groups:
            lb.selection_set(names.index(keep))
            lb.see(names.index(keep))
        else:
            lb.selection_set(0)
        self._refresh_group_hosts()

    def _dot(self, color: str):
        """Colour dot of a group in the list (an empty one keeps the text aligned)."""
        from . import widgets
        s = px(12)

        def draw(d, k):
            if color:
                box = [k, k, s * k - k - 1, s * k - k - 1]
                d.ellipse(box, fill=widgets._rgba(color), outline=widgets._rgba(theme.color("border")))
        return widgets._photo(("group-dot", color or ""), (s, s), draw)

    def _load_group_style(self) -> None:
        """Show the look of the selected group in the editor (no write back)."""
        group = self._selected_group()
        style = self._group_styles.get(group) or {} if group else {}
        self._var_style_title.set(f"Aspetto del gruppo {group}" if group else
                                  "Seleziona un gruppo per sceglierne colore e schema")
        self._group_color.set(style.get("color", ""))
        self._group_scheme.set(style.get("scheme", ""))
        self._group_color.enable(group is not None)
        self._group_scheme.enable(group is not None)

    def _group_color_changed(self, color: str) -> None:
        self._set_style_field("color", color)

    def _group_scheme_changed(self, name: str) -> None:
        self._set_style_field("scheme", name)

    def _set_style_field(self, key: str, value: str) -> None:
        group = self._selected_group()
        if group is None:
            return
        style = dict(self._group_styles.get(group) or {"color": "", "scheme": ""})
        style[key] = value
        if style["color"] or style["scheme"]:
            self._group_styles[group] = style
        else:
            self._group_styles.pop(group, None)
        self._style_editing = True          # redrawing the list must not rewrite the editor
        try:
            self._refresh_groups(select=group)
        finally:
            self._style_editing = False

    def _refresh_scheme_pickers(self) -> None:
        """Catalogue (with the working copy of the imported schemes) -> pickers."""
        self._prod_picker.refresh(self._color_schemes)
        self._group_scheme.refresh(self._color_schemes)
        imported = len(self._color_schemes)
        self._var_schemes_info.set(
            self._prod_picker.origins_summary()
            + (f". Importati da te: {imported} (si salvano con Salva)." if imported else
               ". Importa quelli che non trovi qui: un file .json o il testo incollato."))

    def _refresh_group_hosts(self) -> None:
        if not self._style_editing:
            self._load_group_style()
        lb = self._group_hosts
        lb.delete(0, "end")
        group = self._selected_group()
        hosts = self._groups.get(group, []) if group else []
        for h in hosts:
            lb.insert("end", f"  {h}", detail=self._env_of.get(h) or "non più nel config")
        if group and not hosts:
            lb.insert("end", "  Gruppo vuoto: premi Aggiungi host", tags=("muted",))

    def _group_name_error(self, name: str, ignore: Optional[str] = None) -> Optional[str]:
        if not name.strip():
            return "Il nome del gruppo non può essere vuoto."
        taken = {g.lower() for g in self._groups if g != ignore}
        if name.strip().lower() in taken:
            return f"Esiste già un gruppo chiamato {name.strip()}."
        return None

    def _create_group(self, name: str) -> bool:
        error = self._group_name_error(name)
        self._var_error.set(error or "")
        if error:
            return False
        name = name.strip()
        self._groups[name] = []
        self._refresh_groups(select=name)
        return True

    def _rename_group_to(self, old: str, new: str) -> bool:
        error = self._group_name_error(new, ignore=old)
        self._var_error.set(error or "")
        if error:
            return False
        new = new.strip()
        self._groups = {(new if g == old else g): h for g, h in self._groups.items()}
        self._group_styles = {(new if g == old else g): st for g, st in self._group_styles.items()}
        self._refresh_groups(select=new)
        return True

    def _remove_group(self, name: str) -> None:
        names = self._group_names()
        idx = names.index(name)
        del self._groups[name]
        self._group_styles.pop(name, None)
        names.remove(name)
        self._refresh_groups(select=names[min(idx, len(names) - 1)] if names else None)

    def _move_group(self, delta: int) -> None:
        group = self._selected_group()
        if group is None:
            return
        names = self._group_names()
        idx, new = names.index(group), names.index(group) + delta
        if not 0 <= new < len(names):
            return
        names[idx], names[new] = names[new], names[idx]
        self._groups = {g: self._groups[g] for g in names}
        self._refresh_groups(select=group)

    def _add_hosts_to_group(self, group: str, hosts: Sequence[str]) -> None:
        have = self._groups[group]
        have += [h for h in dict.fromkeys(hosts) if h not in have]
        self._refresh_groups(select=group)

    def _remove_hosts_from_group(self, group: str, hosts: Sequence[str]) -> None:
        self._groups[group] = [h for h in self._groups[group] if h not in set(hosts)]
        self._refresh_groups(select=group)

    def _add_group(self) -> None:
        name = self._ask_text("Nuovo gruppo", "Nome del gruppo")
        if name is not None:
            self._create_group(name)

    def _rename_group(self) -> None:
        group = self._selected_group()
        if group is None:
            self._var_error.set("Seleziona un gruppo da rinominare.")
            return
        name = self._ask_text("Rinomina gruppo", "Nuovo nome del gruppo", group)
        if name is not None:
            self._rename_group_to(group, name)

    def _delete_group(self) -> None:
        from tkinter import messagebox
        group = self._selected_group()
        if group is None:
            self._var_error.set("Seleziona un gruppo da eliminare.")
            return
        if messagebox.askyesno("Elimina gruppo", f"Eliminare il gruppo {group}?\n\nGli host "
                               f"restano dove sono: viene tolto solo il raggruppamento. Si "
                               f"salva con Salva.", parent=self._top):
            self._var_error.set("")
            self._remove_group(group)

    def _add_group_hosts(self) -> None:
        group = self._selected_group()
        if group is None:
            self._var_error.set("Crea o seleziona un gruppo.")
            return
        hosts = self._pick_hosts(exclude=set(self._groups[group]))
        if hosts:
            self._var_error.set("")
            self._add_hosts_to_group(group, hosts)

    def _remove_group_hosts(self) -> None:
        group = self._selected_group()
        if group is None:
            return
        hosts = self._groups[group]
        picked = [hosts[i] for i in self._group_hosts.curselection() if i < len(hosts)]
        if picked:
            self._remove_hosts_from_group(group, picked)

    # ------------------------------------------------------------------
    # Small modals: a line of text, a choice of hosts

    def _modal(self, title: str):
        """A themed modal Toplevel over the dialog; returns (top, body)."""
        import tkinter as tk
        top = tk.Toplevel(self._top)
        theme.hide_until_placed(top)       # shown by _show_modal once it is placed
        top.title(title)
        theme.toplevel(top)
        top.transient(self._top)
        top.resizable(False, False)
        body = theme.style(tk.Frame(top, padx=px(24), pady=px(20)), "window")
        body.pack(fill="both", expand=True)
        return top, body

    def _show_modal(self, top, focus=None) -> None:
        top.update_idletasks()
        x = self._top.winfo_rootx() + (self._top.winfo_width() - top.winfo_reqwidth()) // 2
        y = self._top.winfo_rooty() + max(0, (self._top.winfo_height() - top.winfo_reqheight()) // 3)
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        theme.reveal(top)
        top.grab_set()
        if focus is not None:
            focus.focus_set()
        top.wait_window()

    def _ask_text(self, title: str, prompt: str, initial: str = "",
                  secret: bool = False) -> Optional[str]:
        """Modal one-line input; None when cancelled."""
        import tkinter as tk

        from . import widgets as w
        top, body = self._modal(title)
        w.page_title(body, title).pack(fill="x")
        w.label(body, prompt, "hint", size=9, anchor="w").pack(fill="x", pady=(px(2), px(10)))
        var = tk.StringVar(value=initial)
        entry = theme.style(tk.Entry(body, textvariable=var, font=theme.font(10), width=34,
                                     show="•" if secret else ""), "entry")
        entry.pack(fill="x", ipady=px(4))
        result: Dict[str, str] = {}

        def ok():
            result["value"] = var.get()
            top.destroy()
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, "OK", ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Return>", lambda e: ok())
        entry.select_range(0, "end")
        self._show_modal(top, entry)
        return result.get("value")

    def _import_schemes(self) -> None:
        """Modal: paste the JSON of Windows Terminal schemes or open a file. The
        schemes join the working copy (written on Salva)."""
        import tkinter as tk
        from tkinter import filedialog

        from . import widgets as w
        top, body = self._modal("Importa schemi colori")
        w.page_title(body, "Importa schemi").pack(fill="x")
        w.label(body, "Incolla il JSON di Windows Terminal (uno schema, una lista, "
                "{\"schemes\": [...]} o un intero settings.json) oppure aprilo da un file. "
                "Un nome già in uso non viene mai sovrascritto: lo schema diverso prende il "
                "suffisso \"(importato)\".", "hint", size=9, anchor="w", justify="left",
                wraplength=px(560)).pack(fill="x", pady=(px(2), px(8)))
        text = theme.style(tk.Text(body, width=70, height=12, wrap="none", undo=True,
                                   font=("Consolas", 9)), "entry")
        text.pack(fill="both", expand=True)
        err = tk.StringVar()
        w.label(body, "", "error", size=9, anchor="w", justify="left", wraplength=px(560),
                textvariable=err).pack(fill="x", pady=(px(8), 0))

        def open_file():
            path = filedialog.askopenfilename(
                parent=top, title="Apri schemi colori",
                filetypes=[("JSON (*.json)", "*.json"), ("Tutti i file", "*.*")])
            if not path:
                return
            try:
                data = Path(path).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError) as e:
                err.set(f"Impossibile leggere il file: {e}")
                return
            text.delete("1.0", "end")
            text.insert("1.0", data)
            err.set("")

        def do_import():
            result = self._import_from_text(text.get("1.0", "end"))
            if not result.schemes and not result.skipped:
                err.set("\n".join(result.errors) or "Niente da importare.")
                return
            top.destroy()
            self._report_import(result)
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(12), 0))
        w.Button(btns, "Importa", do_import, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        w.Button(btns, "Apri file...", open_file).pack(side="left")
        top.bind("<Escape>", lambda e: top.destroy())
        self._show_modal(top, text)

    def _import_from_text(self, text: str):
        """Check pasted / opened JSON against the catalogue as it stands (with the
        working copy of the imported schemes) and add the schemes found to the
        working copy. Returns the ImportResult; with no scheme in it nothing
        changes. Written on Salva, like everything else."""
        result = console_themes.parse_import(
            text, console_themes.available_schemes(self._color_schemes))
        if result.schemes:
            self._color_schemes.update(result.schemes)
            self._refresh_scheme_pickers()
        return result

    def _drop_imported(self, names: Sequence[str]) -> None:
        """Take imported schemes out of the working copy."""
        for name in names:
            self._color_schemes.pop(name, None)
        self._var_error.set("")
        self._refresh_scheme_pickers()

    def _report_import(self, result) -> None:
        from tkinter import messagebox
        lines = []
        if result.schemes:
            lines.append(f"Importati {len(result.schemes)}: " + ", ".join(result.schemes) + ".")
        for old, new in result.renamed:
            lines.append(f"\"{old}\" esisteva già con colori diversi: importato come \"{new}\".")
        if result.skipped:
            lines.append("Già presenti, uguali: " + ", ".join(result.skipped) + ".")
        for e in result.errors:
            lines.append(f"Non importato — {e}")
        lines.append("\nSi salvano con Salva.")
        (messagebox.showwarning if result.errors else messagebox.showinfo)(
            "Schemi importati", "\n".join(lines), parent=self._top)

    def _remove_imported_schemes(self) -> None:
        names = sorted(self._color_schemes, key=str.lower)
        if not names:
            self._var_error.set("Non ci sono schemi importati da togliere.")
            return
        picked = self._pick_names("Rimuovi schemi importati",
                                  "Seleziona gli schemi da togliere (Ctrl / Maiusc per più righe). "
                                  "Quelli di Windows Terminal non si toccano.", names, "Rimuovi")
        if picked:
            self._drop_imported(picked)

    def _pick_names(self, title: str, prompt: str, names: Sequence[str], ok_text: str) -> List[str]:
        """Modal multi-selection among `names`."""
        import tkinter as tk

        from . import widgets as w
        top, body = self._modal(title)
        w.page_title(body, title).pack(fill="x")
        w.label(body, prompt, "hint", size=9, anchor="w", justify="left",
                wraplength=px(420)).pack(fill="x", pady=(px(2), px(10)))
        lv = w.ListView(body, height=10)
        lv.tree.configure(selectmode="extended")
        lv.pack(fill="both", expand=True)
        for n in names:
            lv.insert("end", f"  {n}")
        result: List[str] = []

        def ok():
            result.extend(names[i] for i in lv.curselection() if i < len(names))
            top.destroy()
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, ok_text, ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        self._show_modal(top)
        return result

    def _pick_hosts(self, exclude: Set[str]) -> List[str]:
        """Modal multi-selection among the hosts of the config (not in `exclude`)."""
        import tkinter as tk

        from . import widgets as w
        top, body = self._modal("Aggiungi host al gruppo")
        w.page_title(body, "Aggiungi host").pack(fill="x")
        w.label(body, "Seleziona uno o più host (Ctrl / Maiusc per più righe).", "hint", size=9,
                anchor="w").pack(fill="x", pady=(px(2), px(10)))
        var = tk.StringVar()
        w.SearchEntry(body, var, "Filtra host...").pack(fill="x")
        lv = w.ListView(body, height=12, detail_width=60)
        lv.tree.configure(selectmode="extended")
        lv.pack(fill="both", expand=True, pady=(px(6), 0))
        shown: List[str] = []

        def fill(*_):
            needle = var.get().strip().lower()
            lv.delete(0, "end")
            shown.clear()
            for env, hosts in self._envs:
                for h in hosts:
                    if h in exclude or (needle and needle not in h.lower()):
                        continue
                    shown.append(h)
                    lv.insert("end", f"  {h}", detail=env)
        var.trace_add("write", fill)
        fill()
        result: List[str] = []

        def ok():
            result.extend(shown[i] for i in lv.curselection() if i < len(shown))
            top.destroy()
        lv.bind("<Double-Button-1>", lambda e: ok())
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, "Aggiungi", ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        self._show_modal(top)
        return result

    # ------------------------------------------------------------------
    # Backup: export / import (see config.backup)

    def _export(self) -> None:
        from tkinter import filedialog
        sections = [s for s in backup.SECTIONS if self._var_exp[s].get()]
        error = self._export_error(sections, self._var_pass1.get(), self._var_pass2.get())
        if error:
            self._var_error.set(error)
            return
        path = filedialog.asksaveasfilename(
            parent=self._top, title="Esporta backup", defaultextension=".json",
            initialfile=backup.default_file_name(),
            filetypes=[("Backup di SSH Connection Manager (*.json)", "*.json")])
        if path:
            self._do_export(Path(path), sections, self._var_pass1.get())

    @staticmethod
    def _export_error(sections: Sequence[str], pass1: str, pass2: str) -> Optional[str]:
        if not sections:
            return "Scegli almeno una cosa da esportare."
        if "credentials" in sections:
            if not pass1:
                return "Per esportare utente e password scrivi una passphrase."
            if pass1 != pass2:
                return "Le due passphrase non coincidono."
        return None

    def _do_export(self, path: Path, sections: Sequence[str], passphrase: str) -> bool:
        try:
            lines = backup.export_backup(path, sections, passphrase,
                                         ssh_config_path=self._ssh_config_path,
                                         app_version=self._version)
        except backup.BackupError as e:
            self._var_error.set(str(e))
            return False
        self._var_error.set("")
        for var in (self._var_pass1, self._var_pass2):
            var.set("")
        self._var_backup_info.set(f"Esportato in {path}\n" + "\n".join(lines))
        return True

    def _import(self) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self._top, title="Importa backup",
            filetypes=[("Tutti i file", "*.*"), ("Backup (*.json)", "*.json")])
        if not path:
            return
        try:
            loaded = backup.read_backup(Path(path))
        except backup.BackupError as e:
            self._var_error.set(str(e))
            return
        self._var_error.set("")
        ImportForm(self, loaded).open()

    def _stage_import(self, plan: "backup.ImportPlan") -> List[str]:
        """Load a validated plan into the dialog: nothing is written until
        "Salva" (and "Annulla" drops it). Raises ConfigError if the config
        cannot be staged; in that case nothing at all has been changed."""
        staged: List[str] = []
        if getattr(plan, "inventory", None) is not None and self._inventory_doc():
            self._stage_inventory(plan.inventory)
            staged.append("host e tunnel (JSON)")
        elif plan.ssh_config is not None:
            if self._inventory_doc():
                raise ConfigError("Il backup contiene il config SSH come testo, ma gli host sono "
                                  "nel file JSON: l'importazione lo converte, non lo applica qui.")
            base = self._doc or SshConfigDocument.load(self._ssh_config_path)
            self._doc = backup.replace_document(base, plan.ssh_config)
            self._refresh_config_widgets()
            staged.append("config SSH")
        if plan.credentials is not None:
            self._var_user.set(plan.credentials[0])
            self._var_password.set(plan.credentials[1])
            staged.append("utente e password")
        if plan.preferences is not None:
            self._stage_preferences(plan.preferences)
            staged.append("preferenze")
        return staged

    def _stage_inventory(self, data: dict) -> None:
        """Hosts of an imported inventory into the working copy (validated first, so a
        refusal changes nothing). Its preferences and groups are not taken from here:
        they follow the "preferenze" section of the import, through the widgets."""
        new = {k: copy.deepcopy(v) for k, v in data.items() if k not in self._PREF_KEYS}
        for key in self._PREF_KEYS:
            if key in self._doc.data:
                new[key] = copy.deepcopy(self._doc.data[key])
        probe = InventoryDocument(copy.deepcopy(new), self._doc.path)
        probe.validate()                           # raises ConfigError
        self._doc.data = new
        self._doc.dirty = True
        self._refresh_config_widgets()

    def _stage_preferences(self, prefs: Dict[str, object]) -> None:
        if "hotkey" in prefs and parse_binding(prefs["hotkey"]):
            self._set_binding(prefs["hotkey"])
        for key, var in (("keepalive_interval", self._var_keepalive),
                         ("tunnel_timeout", self._var_tunnel)):
            if key in prefs:
                var.set(str(prefs[key]))
        for kind, v in self._notif_vars.items():
            if "notifications" in prefs:
                v.set(prefs["notifications"].get(kind, True))
        if "favorites" in prefs:
            self._favorites = list(prefs["favorites"])
            self._refresh_favorites()
            self._refresh_hosts()
        if "color_schemes" in prefs:
            self._color_schemes = {n: dict(sch) for n, sch in prefs["color_schemes"].items()}
            self._refresh_scheme_pickers()
        if "group_styles" in prefs:
            self._group_styles = {g: dict(st) for g, st in prefs["group_styles"].items()}
        if "host_groups" in prefs:
            self._groups = {g: list(h) for g, h in prefs["host_groups"].items()}
        if "host_groups" in prefs or "group_styles" in prefs:
            self._refresh_groups()
        if "prod_console_theme" in prefs:
            self._prod_picker.set(prefs["prod_console_theme"])
        if "dark_theme" in prefs:
            self._var_dark.set(prefs["dark_theme"])
            theme.use(prefs["dark_theme"])           # preview, Annulla drops it
        if "text_editor" in prefs:
            self._choose_editor(prefs["text_editor"])
        if "terminal_mode" in prefs:
            self._var_terminal.set(_TERMINAL_LABELS[prefs["terminal_mode"]])
        for env, v in self._reconnect_vars.items():
            if "auto_reconnect" in prefs:
                v.set(prefs["auto_reconnect"].get(env, False))
        for key in ("recents", "file_search_paths", "search_env"):
            if key in prefs:
                self._pending_prefs[key] = prefs[key]

    # ------------------------------------------------------------------
    # Save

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
        values["terminal_mode"] = next((k for k, label in _TERMINAL_LABELS.items()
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


class HostForm:
    """Modal form to add or edit a host (working copy of the config)."""

    def __init__(self, dialog: SettingsDialog, entry: Optional[HostEntry]):
        self._dlg = dialog
        self._entry = entry
        self._doc = dialog._doc

    def open(self) -> None:
        import tkinter as tk

        from . import widgets as w
        dlg, entry = self._dlg, self._entry
        new = entry is None
        kind = "tunnel" if new else entry.kind
        top = tk.Toplevel(dlg._top)
        theme.hide_until_placed(top)       # transparent until it has its place
        self._top = top
        top.title("Nuovo host" if new else f"Modifica {entry.name}")
        theme.toplevel(top)
        top.transient(dlg._top)
        top.resizable(False, False)
        body = theme.style(tk.Frame(top, padx=px(24), pady=px(20)), "window")
        body.pack(fill="both", expand=True)
        w.page_title(body, "Nuovo host" if new else entry.name).pack(fill="x")
        subtitle = ("Raggiunto tramite un tunnel del jump host: l'app aggiunge da sola il "
                    "LocalForward e la voce Host." if kind == "tunnel" else
                    "Host raggiunto direttamente (HostName e porta propri).")
        w.label(body, subtitle, "hint", size=9, anchor="w", justify="left",
                wraplength=px(440)).pack(fill="x", pady=(px(2), px(14)))

        card = w.Card(body)
        card.pack(fill="x")
        self._vars: Dict[str, tk.StringVar] = {}

        def field(key, title, desc, value="", width=26, first=False):
            var = tk.StringVar(value=value)
            self._vars[key] = var
            _, e, _ = w.setting_row(card, title, desc, first=first, control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=width), "entry"))
            e.grid_configure(ipady=px(4))
            return e

        self._var_env = tk.StringVar(value=entry.env if entry else
                                     (AppSettings.get("search_env")
                                      if AppSettings.get("search_env") in ENVS else "TEST"))
        if new:
            w.setting_row(card, "Ambiente", "Sezione del config e jump host da usare.",
                          first=True, control=lambda p: w.Segmented(
                              p, ENVS, self._var_env, command=self._update_port_hint,
                              surface="card"))
        name_entry = field("name", "Nome", "Il nome usato nel menu e con ssh (es. gwit1te05).",
                           "" if new else entry.name, first=not new)
        field("description", "Descrizione", "Facoltativa, scritta come commento sopra l'host.",
              "" if new else entry.description)
        if kind == "tunnel":
            dest = "" if new or entry.dest == entry.name else entry.dest
            field("dest", "Server di destinazione",
                  "Nome o IP visto dal jump host. Vuoto = uguale al nome.", dest)
            field("dest_port", "Porta SSH del server", "", "22" if new else str(entry.dest_port),
                  width=8)
            self._port_row_desc = tk.StringVar()
            var = tk.StringVar(value="" if new else str(entry.port))
            self._vars["local_port"] = var
            _, e, _ = w.setting_row(card, "Porta locale del tunnel", control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=8), "entry"),
                textvariable=self._port_row_desc)
            e.grid_configure(ipady=px(4))
            self._update_port_hint()
        else:
            field("hostname", "HostName", "Nome o indirizzo IP del server.", entry.hostname)
            field("port", "Porta", "Vuoto = 22.", str(entry.port or ""), width=8)

        self._build_membership(body, w, tk)
        self._build_forwards(body, w, tk)

        self._var_error = tk.StringVar()
        w.label(body, "", "error", size=9, anchor="w", justify="left", wraplength=px(440),
                textvariable=self._var_error).pack(fill="x", pady=(px(10), 0))
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(10), 0))
        w.Button(btns, "Aggiungi" if new else "Applica", self._ok, "primary", width=10).pack(
            side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Return>", lambda e: self._ok())

        top.update_idletasks()
        x = dlg._top.winfo_rootx() + (dlg._top.winfo_width() - top.winfo_reqwidth()) // 2
        y = dlg._top.winfo_rooty() + max(0, (dlg._top.winfo_height() - top.winfo_reqheight()) // 3)
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        theme.reveal(top)
        top.grab_set()          # transient: stays above its parent, not above other apps
        name_entry.focus_set()

    # ------------------------------------------------------------------
    # Favorite and groups (working copies of the dialog, written on "Salva")

    GROUP_COLUMNS = 3

    def _build_membership(self, body, w, tk) -> None:
        dlg, entry = self._dlg, self._entry
        name = entry.name if entry else ""
        self._var_fav = tk.BooleanVar(value=bool(name) and name in dlg._favorites)
        self._group_vars = {g: tk.BooleanVar(value=bool(name) and name in hosts)
                            for g, hosts in dlg._groups.items()}
        self._var_new_group = tk.StringVar()

        w.section_title(body, "Preferiti e gruppi").pack(
            fill="x", pady=(px(16), px(6)), anchor="w")
        card = w.Card(body)
        card.pack(fill="x")
        w.setting_row(card, "Nei preferiti",
                      "In cima al menu del tray e alla ricerca.", first=True,
                      control=lambda p: w.Toggle(p, self._var_fav, "card"))
        if self._group_vars:
            def boxes(parent):
                frame = theme.style(tk.Frame(parent), "window", "card")
                for i, (g, var) in enumerate(self._group_vars.items()):
                    theme.style(tk.Checkbutton(frame, text=g, variable=var, anchor="w",
                                               font=theme.font(10), cursor="hand2"),
                                "check", "card").grid(row=i // self.GROUP_COLUMNS,
                                                      column=i % self.GROUP_COLUMNS,
                                                      sticky="w", padx=(0, px(10)))
                return frame
            w.setting_row(card, "Gruppi", "Un host può stare in più gruppi, o in nessuno.",
                          control=boxes)
        group_desc = ("Facoltativo: crea un gruppo nuovo e ci mette l'host." if self._group_vars
                      else "Non ci sono ancora gruppi: scrivi un nome per crearne uno con questo host.")
        _, e, _ = w.setting_row(card, "Nuovo gruppo", group_desc, control=lambda p: theme.style(
            tk.Entry(p, textvariable=self._var_new_group, font=theme.font(10), width=22), "entry"))
        e.grid_configure(ipady=px(4))

    def _new_group_error(self) -> Optional[str]:
        name = self._var_new_group.get().strip()
        return self._dlg._group_name_error(name) if name else None

    def _apply_membership(self, host: str) -> None:
        """Favorite and groups of `host` (its final name) in the dialog's copies."""
        dlg = self._dlg
        favs = [h for h in dlg._favorites if h != host]
        if self._var_fav.get():
            favs.append(host)
        dlg._favorites = favs
        groups = {}
        for g, hosts in dlg._groups.items():
            hosts = [h for h in hosts if h != host]
            var = self._group_vars.get(g)
            if var is not None and var.get():
                hosts.append(host)
            groups[g] = hosts
        new_group = self._var_new_group.get().strip()
        if new_group:
            groups[new_group] = [host]
        dlg._groups = groups
        dlg._refresh_favorites()
        dlg._refresh_groups()

    # ------------------------------------------------------------------
    # Forwarded ports (LocalForward lines of the host's own block)

    def _build_forwards(self, body, w, tk) -> None:
        from tkinter import ttk
        self._forwards: List[PortForward] = ([] if self._entry is None
                                             else self._doc.forwards(self._entry.name))
        self._forwards_loaded = list(self._forwards)
        head = theme.style(tk.Frame(body), "window")
        head.pack(fill="x", pady=(px(16), px(2)))
        w.section_title(head, "Porte inoltrate").pack(side="left")
        w.Button(head, "Elimina", self._delete_forward).pack(side="right")
        w.Button(head, "Modifica...", self._edit_forward).pack(side="right", padx=(px(8), px(8)))
        w.Button(head, "Aggiungi porta...", self._add_forward).pack(side="right")
        w.label(body, "Altre porte aperte con la sessione di questo host (LocalForward nel suo "
                "blocco), oltre al tunnel. Valgono dalla prossima connessione.", "hint", size=9,
                anchor="w", justify="left", wraplength=px(440)).pack(fill="x", pady=(0, px(6)))
        tframe = theme.style(tk.Frame(body), "field_frame")
        tframe.pack(fill="x")
        cols = (("dest", "Destinazione", 150), ("desc", "Descrizione", 170))
        tree = theme.style(ttk.Treeview(tframe, columns=[c for c, _, _ in cols],
                                        show="tree headings", selectmode="browse", height=4),
                           "tree")
        tree.heading("#0", text="Porta locale", anchor="w")
        tree.column("#0", width=px(90), stretch=False)
        for c, title, width in cols:
            tree.heading(c, text=title, anchor="w")
            tree.column(c, width=px(width), anchor="w", stretch=(c == "desc"))
        tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb = ttk.Scrollbar(tframe, orient="vertical", command=tree.yview)
        sb.pack(side="right", fill="y", pady=1)
        tree.configure(yscrollcommand=sb.set)
        tree.bind("<Double-Button-1>", lambda e: self._edit_forward())
        tree.bind("<Return>", lambda e: (self._edit_forward(), "break")[1])
        tree.bind("<Delete>", lambda e: self._delete_forward())
        self._fwd_tree = tree
        self._refresh_forwards()

    def _refresh_forwards(self, select: Optional[int] = None) -> None:
        tree = self._fwd_tree
        tree.delete(*tree.get_children())
        for i, f in enumerate(self._forwards):
            tree.insert("", "end", iid=str(i), text=str(f.local_port),
                        values=(f"{f.dest}:{f.dest_port or f.local_port}", f.description))
        if select is not None and tree.exists(str(select)):
            tree.selection_set(str(select))
            tree.focus(str(select))
            tree.see(str(select))

    def _selected_forward(self) -> Optional[int]:
        sel = self._fwd_tree.selection()
        return int(sel[0]) if sel else None

    def _host_name(self) -> str:
        return self._vars["name"].get().strip() or (self._entry.name if self._entry else "")

    def _env(self) -> str:
        return self._entry.env if self._entry else self._var_env.get()

    def _add_forward(self) -> None:
        ForwardForm(self, None).open()

    def _edit_forward(self) -> None:
        idx = self._selected_forward()
        if idx is None:
            self._var_error.set("Seleziona una porta da modificare.")
            return
        ForwardForm(self, idx).open()

    def _delete_forward(self) -> None:
        idx = self._selected_forward()
        if idx is None:
            self._var_error.set("Seleziona una porta da eliminare.")
            return
        del self._forwards[idx]
        self._var_error.set("")
        self._refresh_forwards(select=min(idx, len(self._forwards) - 1))

    def check_forwards(self, forwards: List[PortForward]):
        """(normalized forwards, warnings) or raises ConfigError."""
        return self._doc.check_forwards(self._host_name(), self._env(), forwards,
                                        current=self._entry.name if self._entry else None)

    def set_forward(self, idx: Optional[int], forward: PortForward) -> None:
        if idx is None:
            self._forwards.append(forward)
            idx = len(self._forwards) - 1
        else:
            self._forwards[idx] = forward
        self._var_error.set("")
        self._refresh_forwards(select=idx)

    def _update_port_hint(self) -> None:
        if not hasattr(self, "_port_row_desc"):
            return
        try:
            free = self._doc.next_free_port(self._var_env.get())
        except Exception:
            free = None
        own = "" if self._entry is None else "Cambiala solo se serve. "
        self._port_row_desc.set(f"{own}Vuoto = prima libera ({free})." if free else own)

    def _ok(self) -> None:
        v = {k: var.get().strip() for k, var in self._vars.items()}
        doc, entry = self._doc, self._entry
        group_error = self._new_group_error()
        if group_error:
            self._var_error.set(group_error)
            return
        # host + ports: all or nothing
        snapshot = doc.snapshot() if isinstance(doc, InventoryDocument) else (list(doc.lines), doc.dirty)
        try:
            if entry is None:
                result = doc.add_host(self._var_env.get(), v["name"], dest=v["dest"],
                                      dest_port=v["dest_port"] or 22,
                                      local_port=v["local_port"] or None,
                                      description=v["description"])
            elif entry.kind == "tunnel":
                result = doc.update_host(entry.name, new_name=v["name"],
                                         dest=v["dest"] or v["name"],
                                         dest_port=v["dest_port"] or 22,
                                         local_port=v["local_port"] or None,
                                         description=v["description"])
            else:
                result = doc.update_host(entry.name, new_name=v["name"], hostname=v["hostname"],
                                         port=v["port"] or None, description=v["description"])
            if result is not None and self._forwards != self._forwards_loaded:
                doc.set_forwards(result.name, self._forwards)
        except ConfigError as e:
            if isinstance(doc, InventoryDocument):
                doc.restore(snapshot)
            else:
                doc.lines[:], doc.dirty = snapshot
            self._var_error.set(str(e))
            return
        dlg = self._dlg
        if entry is not None and result is not None and result.name != entry.name:
            dlg._host_renamed(entry.name, result.name)
        if result is not None:
            self._apply_membership(result.name)
        dlg._var_error.set("")
        dlg._refresh_host_table(select=result.name if result else None)
        self._top.destroy()


class ForwardForm:
    """Small modal form over HostForm: one forwarded port."""

    def __init__(self, host_form: HostForm, idx: Optional[int]):
        self._form = host_form
        self._idx = idx
        self._fwd = host_form._forwards[idx] if idx is not None else None

    def open(self) -> None:
        import tkinter as tk

        from . import widgets as w
        parent, f = self._form._top, self._fwd
        top = tk.Toplevel(parent)
        theme.hide_until_placed(top)       # transparent until it has its place
        self._top = top
        title = "Nuova porta inoltrata" if f is None else f"Porta {f.local_port}"
        top.title(title)
        theme.toplevel(top)
        top.transient(parent)
        top.resizable(False, False)
        body = theme.style(tk.Frame(top, padx=px(24), pady=px(20)), "window")
        body.pack(fill="both", expand=True)
        w.page_title(body, title).pack(fill="x")
        w.label(body, "Come una riga LocalForward: la porta locale del PC porta a "
                "destinazione:porta vista dall'host.", "hint", size=9, anchor="w",
                justify="left", wraplength=px(400)).pack(fill="x", pady=(px(2), px(14)))
        card = w.Card(body)
        card.pack(fill="x")
        self._vars: Dict[str, tk.StringVar] = {}

        def field(key, title, desc, value, width, first=False):
            var = tk.StringVar(value=value)
            self._vars[key] = var
            _, e, _ = w.setting_row(card, title, desc, first=first, control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=width), "entry"))
            e.grid_configure(ipady=px(4))
            return e

        first = field("local_port", "Porta locale", "La porta da usare sul PC (localhost).",
                      "" if f is None else str(f.local_port), 8, first=True)
        field("dest", "Destinazione", "Nome o IP visto dall'host. Vuoto = localhost (l'host "
              "stesso).", "" if f is None or f.dest == "localhost" else f.dest, 22)
        field("dest_port", "Porta remota", "Vuoto = uguale alla porta locale.",
              "" if f is None or f.dest_port == f.local_port else str(f.dest_port), 8)
        field("description", "Descrizione", "Facoltativa, scritta come commento sopra la riga.",
              "" if f is None else f.description, 26)

        self._var_error = tk.StringVar()
        w.label(body, "", "error", size=9, anchor="w", justify="left", wraplength=px(400),
                textvariable=self._var_error).pack(fill="x", pady=(px(10), 0))
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(10), 0))
        w.Button(btns, "Aggiungi" if f is None else "Applica", self._ok, "primary",
                 width=10).pack(side="right")
        w.Button(btns, "Annulla", self._close, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: self._close())
        top.bind("<Return>", lambda e: (self._ok(), "break")[1])
        top.protocol("WM_DELETE_WINDOW", self._close)

        top.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - top.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - top.winfo_reqheight()) // 3)
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        theme.reveal(top)
        top.grab_set()          # transient: stays above its parent, not above other apps
        first.focus_set()

    def _close(self) -> None:
        self._top.destroy()
        try:
            self._form._top.grab_set()      # back to the host form's modality
        except Exception:
            pass

    def _ok(self) -> None:
        from tkinter import messagebox
        v = {k: var.get().strip() for k, var in self._vars.items()}
        if not v["local_port"].isdigit():
            self._var_error.set("Porta locale: inserire un numero.")
            return
        if v["dest_port"] and not v["dest_port"].isdigit():
            self._var_error.set("Porta remota: inserire un numero.")
            return
        old = self._fwd
        fwd = PortForward(int(v["local_port"]), v["dest"] or "localhost",
                          int(v["dest_port"]) if v["dest_port"] else None, v["description"],
                          bind=old.bind if old else "", origin=old.origin if old else None)
        candidate = list(self._form._forwards)
        if self._idx is None:
            candidate.append(fwd)
        else:
            candidate[self._idx] = fwd
        try:
            normalized, warnings = self._form.check_forwards(candidate)
        except ConfigError as e:
            self._var_error.set(str(e))
            return
        fwd = normalized[len(candidate) - 1 if self._idx is None else self._idx]
        mine = [m for m in warnings if f" {fwd.local_port} " in m]
        if mine and not messagebox.askyesno("Porta già usata", mine[0] + "\n\nContinuare?",
                                            parent=self._top):
            return
        self._form.set_forward(self._idx, fwd)
        self._close()


class ImportForm:
    """Modal over the settings dialog: what to import from a backup file, with
    a preview, then "Carica nelle Impostazioni" (nothing is written yet)."""

    def __init__(self, dialog: SettingsDialog, loaded: "backup.Backup"):
        self._dlg = dialog
        self._backup = loaded
        self._sections: Dict[str, object] = {}

    def open(self) -> None:
        import tkinter as tk

        from . import widgets as w
        dlg, bk = self._dlg, self._backup
        top, body = dlg._modal("Importa")
        self._top = top
        w.page_title(body, "Importa").pack(fill="x")
        w.label(body, bk.describe(), "hint", size=9, anchor="w").pack(fill="x", pady=(px(2), px(12)))
        card = w.Card(body)
        card.pack(fill="x")
        for i, section in enumerate(bk.sections):
            var = tk.BooleanVar(value=True)
            self._sections[section] = var
            w.setting_row(card, backup.SECTION_LABELS[section], first=(i == 0),
                          control=lambda p, v=var: w.Toggle(p, v))
        self._var_mode = tk.StringVar(value="Sostituisci")
        if "preferences" in bk.sections:
            w.setting_row(card, "Preferiti, gruppi, recenti",
                          "Sostituisci: prendono il posto degli attuali. Unisci: si sommano.",
                          control=lambda p: w.Segmented(p, ("Sostituisci", "Unisci"),
                                                        self._var_mode, surface="card"))
        self._var_pass = tk.StringVar()
        if "credentials" in bk.sections:
            def pass_control(parent):
                self._pass_entry = theme.style(
                    tk.Entry(parent, textvariable=self._var_pass, font=theme.font(10), width=22,
                             show="•"), "entry")
                return self._pass_entry
            row, entry, _ = w.setting_row(card, "Passphrase delle credenziali",
                                          "Quella scelta all'esportazione.", control=pass_control)
            entry.grid_configure(ipady=px(4))
        self._var_summary = tk.StringVar()
        w.label(body, "", "hint", size=9, anchor="w", justify="left", wraplength=px(480),
                textvariable=self._var_summary).pack(fill="x", pady=(px(10), 0))
        self._var_error = tk.StringVar()
        w.label(body, "", "error", size=9, anchor="w", justify="left", wraplength=px(480),
                textvariable=self._var_error).pack(fill="x", pady=(px(6), 0))
        btns = theme.style(tk.Frame(body), "window")
        btns.pack(fill="x", pady=(px(12), 0))
        w.Button(btns, "Carica nelle Impostazioni", self._load, "primary").pack(side="right")
        w.Button(btns, "Anteprima", self._preview).pack(side="right", padx=(0, px(8)))
        w.Button(btns, "Annulla", top.destroy).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        dlg._show_modal(top)

    def _plan(self) -> Optional["backup.ImportPlan"]:
        chosen = [s for s, v in self._sections.items() if v.get()]
        mode = "merge" if self._var_mode.get() == "Unisci" else "replace"
        try:
            plan = backup.plan_import(self._backup, chosen, mode, self._var_pass.get(),
                                      ssh_config_path=self._dlg._ssh_config_path)
        except backup.BackupError as e:
            self._var_error.set(str(e))
            self._var_summary.set("")
            return None
        self._var_error.set("")
        return plan

    def _preview(self) -> None:
        plan = self._plan()
        if plan is not None:
            self._var_summary.set("\n".join(plan.summary + plan.warnings))

    def _load(self) -> None:
        plan = self._plan()
        if plan is None:
            return
        dlg = self._dlg
        try:
            staged = dlg._stage_import(plan)
        except ConfigError as e:
            self._var_error.set(str(e))
            return
        dlg._var_error.set("")
        notes = "".join(f"\n{w}" for w in plan.warnings)
        dlg._var_backup_info.set(f"Caricati nelle Impostazioni: {', '.join(staged)}. "
                                 f"Premi Salva per applicarli, Annulla per scartarli.{notes}")
        self._top.destroy()
