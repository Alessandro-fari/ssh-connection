"""Shared constants of the settings dialog.
"""

from pathlib import Path


LOG_FILE = Path.home() / "ssh_connection_debug.log"

PAGES = (("general", "Generale", "settings"), ("appearance", "Aspetto", "color"),
         ("hosts", "Host", "host"), ("account", "Utente e password", "account"),
         ("favorites", "Preferiti", "star"), ("groups", "Gruppi", "folder"),
         ("backup", "Backup", "download"), ("info", "Info", "info"))

HOTKEY_HINT = "Clicca il campo e premi la combinazione (es. Ctrl+Shift+Space)."

# short labels of the terminal modes (the long ones of TERMINAL_MODES go in the hint)
TERMINAL_LABELS = {"separate": "Finestre separate", "tabs_env": "Per ambiente",
                   "tabs_all": "Finestra unica"}
