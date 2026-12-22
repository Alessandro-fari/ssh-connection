"""Page Backup: export / import of everything (see config.backup).

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

import copy
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ...config import backup
from ...config.inventory import InventoryDocument
from ...ssh.ssh_config_editor import ConfigError, SshConfigDocument
from .. import theme
from ..hotkey_manager import parse_binding
from ..theme import px
from .constants import TERMINAL_LABELS
from .import_form import ImportForm


class BackupPage:
    """Page Backup: export / import of everything (see config.backup)."""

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
            self._var_terminal.set(TERMINAL_LABELS[prefs["terminal_mode"]])
        for env, v in self._reconnect_vars.items():
            if "auto_reconnect" in prefs:
                v.set(prefs["auto_reconnect"].get(env, False))
        for key in ("recents", "file_search_paths", "search_env"):
            if key in prefs:
                self._pending_prefs[key] = prefs[key]
