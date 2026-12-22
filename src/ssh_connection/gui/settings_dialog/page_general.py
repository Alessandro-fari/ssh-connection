"""Page Generale: shortcut, autostart, editor, keepalive, notifications, terminals and reconnection.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

import os
from pathlib import Path
from typing import Dict, List, Tuple

from ...config.app_settings import AUTO_RECONNECT_ENVS, LIMITS, NOTIFICATION_KINDS
from .. import text_editor, theme
from ..theme import px
from .constants import HOTKEY_HINT, TERMINAL_LABELS


class GeneralPage:
    """Page Generale: shortcut, autostart, editor, keepalive, notifications, terminals and reconnection."""

    def _page_general(self, page, w, tk) -> None:
        # Generale also holds the notifications and the sessions (terminals,
        # reconnection): more than fits the window, so this page scrolls.
        scroll = w.ScrollFrame(page)
        scroll.pack(fill="both", expand=True)
        page = scroll.inner
        card = w.Card(page)
        card.pack(fill="x")
        self._var_hotkey = tk.StringVar()
        self._var_hotkey_hint = tk.StringVar(value=HOTKEY_HINT)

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
                             font=theme.font(10), values=list(TERMINAL_LABELS.values())),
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
