"""Page Host: jump host addresses and the table of hosts, edited on the working copy of the config.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

from typing import Dict, List, Optional

from ...config import inventory
from ...config.app_settings import AppSettings
from ...config.inventory import InventoryDocument
from ...ssh.ssh_config_editor import ConfigError, ENVS, HostEntry, SshConfigDocument
from .. import theme
from ..theme import px
from .host_form import HostForm


class HostsPage:
    """Page Host: jump host addresses and the table of hosts, edited on the working copy of the config."""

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

    def _init_targets(self) -> Dict[str, tuple]:
        """Init env -> hosts it opens hidden (the settlement ones): their DB tunnels
        come from the wildcard blocks / rules, shown in the host form."""
        try:
            from ...ssh.init_orchestrator import INIT_ENVS
        except Exception:                        # Win32-only deps missing
            return {}
        return {env: tuple(cfg["targets"]) for env, cfg in INIT_ENVS.items()}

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

    def _host_entries(self) -> List[HostEntry]:
        return [h for h in (self._doc.hosts() if self._doc else []) if not h.is_jump]

    def _refresh_host_table(self, select: Optional[str] = None) -> None:
        tree = self._host_tree
        tree.delete(*tree.get_children())
        needle = self._var_host_search.get().strip().lower()
        seen = set()
        for h in self._host_entries():
            ports = [] if h.duplicate else [str(f.local_port) for f in self._doc.forwards(h.name)]
            if needle and needle not in h.name.lower() and needle not in h.description.lower() \
                    and needle not in ports:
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
            fwd = ", ".join(ports)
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
