"""ImportForm: sub-screen of the settings dialog.
"""

from __future__ import annotations

from typing import Dict, Optional, TYPE_CHECKING

from ...config import backup
from ...ssh.ssh_config_editor import ConfigError
from .. import theme
from ..theme import px

if TYPE_CHECKING:
    from .dialog import SettingsDialog


class ImportForm:
    """Sub-screen of the settings dialog: what to import from a backup file, with
    a preview, then "Carica nelle Impostazioni" (nothing is written yet)."""

    def __init__(self, dialog: SettingsDialog, loaded: "backup.Backup"):
        self._dlg = dialog
        self._backup = loaded
        self._sections: Dict[str, object] = {}

    def open(self) -> None:
        import tkinter as tk

        from .. import widgets as w
        dlg, bk = self._dlg, self._backup
        view = dlg._new_view("Importa")
        self._top = view
        body = view.body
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
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(12), 0))
        w.Button(btns, "Carica nelle Impostazioni", self._load, "primary").pack(side="right")
        w.Button(btns, "Anteprima", self._preview).pack(side="right", padx=(0, px(8)))
        w.Button(btns, "Annulla", view.destroy).pack(side="right", padx=(0, px(8)))
        dlg._push_view(view)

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
