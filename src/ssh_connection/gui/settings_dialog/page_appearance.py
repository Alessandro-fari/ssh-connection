"""Page Aspetto: dark theme, PROD console scheme, import and removal of color schemes.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

from pathlib import Path
from typing import Sequence

from ...ssh import console_themes
from .. import scheme_widgets, theme
from ..theme import px


class AppearancePage:
    """Page Aspetto: dark theme, PROD console scheme, import and removal of color schemes."""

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

    def _import_schemes(self) -> None:
        """Modal: paste the JSON of Windows Terminal schemes or open a file. The
        schemes join the working copy (written on Salva)."""
        import tkinter as tk
        from tkinter import filedialog

        from .. import widgets as w
        view = self._new_view("Importa schemi colori")
        body = view.body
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
                parent=view, title="Apri schemi colori",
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
            view.destroy()
            self._report_import(result)
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(12), 0))
        w.Button(btns, "Importa", do_import, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        w.Button(btns, "Apri file...", open_file).pack(side="left")
        self._wait_view(view, text)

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
