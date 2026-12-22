"""Page Info.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

from ...config.app_settings import AppSettings
from ...config.config_loader import ConfigLoader
from ..theme import px
from .constants import LOG_FILE


class InfoPage:
    """Page Info."""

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
