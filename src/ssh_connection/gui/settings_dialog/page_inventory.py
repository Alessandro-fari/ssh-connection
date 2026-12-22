"""Generale > File di configurazione: the JSON inventory pointer, "Apri" and "Migra".

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

import hashlib
import logging
import threading
from pathlib import Path
from typing import Optional, Tuple

from ...config import inventory, inventory_setup
from ...ssh.ssh_config_editor import ConfigError
from .. import theme
from ..theme import px


class InventorySection:
    """Generale > File di configurazione: the JSON inventory pointer, "Apri" and "Migra"."""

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
