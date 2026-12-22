"""Settings dialog (tkinter), Windows 11 style: navigation pane on the left,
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

Module layout (a package: `from ssh_connection.gui.settings_dialog import SettingsDialog`
keeps working). `SettingsDialog` composes one mixin per page, all sharing the working
copies held by the dialog (the usual way to split a large Tk "god class" without
changing how its parts talk to each other):

    dialog.py           SettingsDialog: state, window construction, load values, collect, save
    dialogs.py          ModalMixin: small modals shared by the pages (ask a text, pick names / hosts)
    hotkey.py           binding_from_keys + HotkeyMixin (capture of the shortcut)
    page_general.py     GeneralPage (+ notifications, terminals and reconnection sections)
    page_inventory.py   InventorySection (Generale > File di configurazione)
    page_appearance.py  AppearancePage (theme, PROD scheme, import / removal of schemes)
    page_hosts.py       HostsPage          page_account.py    AccountPage
    page_favorites.py   FavoritesPage      page_groups.py     GroupsPage
    page_backup.py      BackupPage         page_info.py       InfoPage
    host_form.py / forward_form.py / import_form.py   the modal forms
    constants.py        PAGES, LOG_FILE, HOTKEY_HINT, TERMINAL_LABELS
"""

from .constants import LOG_FILE, PAGES
from .dialog import SettingsDialog
from .forward_form import ForwardForm
from .host_form import HostForm
from .hotkey import binding_from_keys
from .import_form import ImportForm

__all__ = ["LOG_FILE", "PAGES", "ForwardForm", "HostForm", "ImportForm", "SettingsDialog",
           "binding_from_keys"]
