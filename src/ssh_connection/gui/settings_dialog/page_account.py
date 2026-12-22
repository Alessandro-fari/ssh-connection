"""Page Utente e password (~/.m2/settings.xml).

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

import logging

from ...config.config_loader import ConfigLoader
from .. import theme
from ..theme import px


class AccountPage:
    """Page Utente e password (~/.m2/settings.xml)."""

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

    def _toggle_password(self) -> None:
        e = self._password_entry
        e.configure(show="" if e.cget("show") else "•")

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
