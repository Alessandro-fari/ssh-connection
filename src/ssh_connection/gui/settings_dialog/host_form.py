"""HostForm: sub-screen of the settings dialog.
"""

from __future__ import annotations

from typing import Dict, List, Optional, TYPE_CHECKING

from ...config.app_settings import AppSettings
from ...config.inventory import InventoryDocument
from ...ssh.ssh_config_editor import ConfigError, ENVS, HostEntry, PortForward
from .. import theme
from ..theme import px
from .forward_form import ForwardForm

if TYPE_CHECKING:
    from .dialog import SettingsDialog


class HostForm:
    """Sub-screen to add or edit a host (working copy of the config)."""

    def __init__(self, dialog: SettingsDialog, entry: Optional[HostEntry]):
        self._dlg = dialog
        self._entry = entry
        self._doc = dialog._doc

    def open(self) -> None:
        import tkinter as tk

        from .. import widgets as w
        dlg, entry = self._dlg, self._entry
        new = entry is None
        kind = "tunnel" if new else entry.kind
        view = dlg._new_view("Nuovo host" if new else f"Modifica {entry.name}")
        self._top = view
        body = view.body
        foot = self._foot = view.foot
        subtitle = ("Raggiunto tramite un tunnel del jump host: l'app aggiunge da sola il "
                    "LocalForward e la voce Host." if kind == "tunnel" else
                    "Host raggiunto direttamente (HostName e porta propri).")
        w.label(body, subtitle, "hint", size=9, anchor="w", justify="left",
                wraplength=px(440)).pack(fill="x", pady=(px(2), px(14)))

        card = w.Card(body)
        card.pack(fill="x")
        self._vars: Dict[str, tk.StringVar] = {}

        def field(key, title, desc, value="", width=26, first=False):
            var = tk.StringVar(value=value)
            self._vars[key] = var
            _, e, _ = w.setting_row(card, title, desc, first=first, control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=width), "entry"))
            e.grid_configure(ipady=px(4))
            return e

        self._var_env = tk.StringVar(value=entry.env if entry else
                                     (AppSettings.get("search_env")
                                      if AppSettings.get("search_env") in ENVS else "TEST"))
        if new:
            w.setting_row(card, "Ambiente", "Sezione del config e jump host da usare.",
                          first=True, control=lambda p: w.Segmented(
                              p, ENVS, self._var_env, command=self._update_port_hint,
                              surface="card"))
        name_entry = field("name", "Nome", "Il nome usato nel menu e con ssh (es. gwit1te05).",
                           "" if new else entry.name, first=not new)
        field("description", "Descrizione", "Facoltativa, scritta come commento sopra l'host.",
              "" if new else entry.description)
        if kind == "tunnel":
            dest = "" if new or entry.dest == entry.name else entry.dest
            field("dest", "Server di destinazione",
                  "Nome o IP visto dal jump host. Vuoto = uguale al nome.", dest)
            field("dest_port", "Porta SSH del server", "", "22" if new else str(entry.dest_port),
                  width=8)
            self._port_row_desc = tk.StringVar()
            var = tk.StringVar(value="" if new else str(entry.port))
            self._vars["local_port"] = var
            _, e, _ = w.setting_row(card, "Porta locale del tunnel", control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=8), "entry"),
                textvariable=self._port_row_desc)
            e.grid_configure(ipady=px(4))
            self._update_port_hint()
        else:
            field("hostname", "HostName", "Nome o indirizzo IP del server.", entry.hostname)
            field("port", "Porta", "Vuoto = 22.", str(entry.port or ""), width=8)

        self._build_membership(body, w, tk)
        self._build_forwards(body, w, tk)

        self._var_error = tk.StringVar()
        w.label(foot, "", "error", size=9, anchor="w", justify="left", wraplength=px(440),
                textvariable=self._var_error).pack(fill="x", pady=(px(10), 0))
        btns = theme.style(tk.Frame(foot), "window")
        btns.pack(fill="x", pady=(px(10), 0))
        w.Button(btns, "Aggiungi" if new else "Applica", self._ok, "primary", width=10).pack(
            side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        view.on_ok = self._ok
        dlg._push_view(view)
        name_entry.focus_set()

    # ------------------------------------------------------------------
    # Favorite and groups (working copies of the dialog, written on "Salva")

    GROUP_COLUMNS = 3

    def _build_membership(self, body, w, tk) -> None:
        dlg, entry = self._dlg, self._entry
        name = entry.name if entry else ""
        self._var_fav = tk.BooleanVar(value=bool(name) and name in dlg._favorites)
        self._group_vars = {g: tk.BooleanVar(value=bool(name) and name in hosts)
                            for g, hosts in dlg._groups.items()}
        self._var_new_group = tk.StringVar()

        w.section_title(body, "Preferiti e gruppi").pack(
            fill="x", pady=(px(16), px(6)), anchor="w")
        card = w.Card(body)
        card.pack(fill="x")
        w.setting_row(card, "Nei preferiti",
                      "In cima al menu del tray e alla ricerca.", first=True,
                      control=lambda p: w.Toggle(p, self._var_fav, "card"))
        if self._group_vars:
            def boxes(parent):
                frame = theme.style(tk.Frame(parent), "window", "card")
                for i, (g, var) in enumerate(self._group_vars.items()):
                    theme.style(tk.Checkbutton(frame, text=g, variable=var, anchor="w",
                                               font=theme.font(10), cursor="hand2"),
                                "check", "card").grid(row=i // self.GROUP_COLUMNS,
                                                      column=i % self.GROUP_COLUMNS,
                                                      sticky="w", padx=(0, px(10)))
                return frame
            w.setting_row(card, "Gruppi", "Un host può stare in più gruppi, o in nessuno.",
                          control=boxes)
        group_desc = ("Facoltativo: crea un gruppo nuovo e ci mette l'host." if self._group_vars
                      else "Non ci sono ancora gruppi: scrivi un nome per crearne uno con questo host.")
        _, e, _ = w.setting_row(card, "Nuovo gruppo", group_desc, control=lambda p: theme.style(
            tk.Entry(p, textvariable=self._var_new_group, font=theme.font(10), width=22), "entry"))
        e.grid_configure(ipady=px(4))

    def _new_group_error(self) -> Optional[str]:
        name = self._var_new_group.get().strip()
        return self._dlg._group_name_error(name) if name else None

    def _apply_membership(self, host: str) -> None:
        """Favorite and groups of `host` (its final name) in the dialog's copies."""
        dlg = self._dlg
        favs = [h for h in dlg._favorites if h != host]
        if self._var_fav.get():
            favs.append(host)
        dlg._favorites = favs
        groups = {}
        for g, hosts in dlg._groups.items():
            hosts = [h for h in hosts if h != host]
            var = self._group_vars.get(g)
            if var is not None and var.get():
                hosts.append(host)
            groups[g] = hosts
        new_group = self._var_new_group.get().strip()
        if new_group:
            groups[new_group] = [host]
        dlg._groups = groups
        dlg._refresh_favorites()
        dlg._refresh_groups()

    # ------------------------------------------------------------------
    # Forwarded ports (LocalForward lines of the host's own block)

    def _build_forwards(self, body, w, tk) -> None:
        from tkinter import ttk
        self._forwards: List[PortForward] = ([] if self._entry is None
                                             else self._doc.forwards(self._entry.name))
        self._forwards_loaded = list(self._forwards)
        # ports of the shared wildcard blocks / rules that match this host. Edited on a
        # buffer (match -> ports) and written to the working copy with Applica.
        self._rules: Dict[str, List[PortForward]] = {}
        self._rule_desc: Dict[str, str] = {}
        if self._entry is not None:
            for match in self._doc.matching_rules(self._entry.name):
                self._rules[match] = list(self._doc.rule_forwards(match))
            for inh in self._doc.inherited_forwards(self._entry.name):
                self._rule_desc.setdefault(inh.source, inh.source_description)
        self._rules_loaded = {m: list(f) for m, f in self._rules.items()}
        self._rows: List[tuple] = []            # tree rows of the shared ports: (match, index)
        inits = [env for env, targets in self._dlg._init_targets().items()
                 if self._entry is not None and self._entry.name in targets]
        init_note = (f" Questo host lo apre Init {' / '.join(inits)}: le porte grigie (tunnel DB) "
                     f"restano aperte finché Init è attivo." if inits else "")
        head = theme.style(tk.Frame(body), "window")
        head.pack(fill="x", pady=(px(16), px(2)))
        w.section_title(head, "Porte inoltrate").pack(side="left")
        w.Button(head, "Elimina", self._delete_forward).pack(side="right")
        w.Button(head, "Modifica...", self._edit_forward).pack(side="right", padx=(px(8), px(8)))
        w.Button(head, "Aggiungi porta...", self._add_forward).pack(side="right")
        w.label(body, "Altre porte aperte con la sessione di questo host (LocalForward nel suo "
                "blocco), oltre al tunnel. Valgono dalla prossima connessione. In grigio le porte "
                "dei blocchi condivisi (es. i tunnel DB di Host *it1pe*): valgono per tutti gli "
                "host del blocco e, se le cambi, la modifica vale per tutti." + init_note,
                "hint", size=9,
                anchor="w", justify="left", wraplength=px(440)).pack(fill="x", pady=(0, px(6)))
        tframe = theme.style(tk.Frame(body), "field_frame")
        tframe.pack(fill="x")
        cols = (("dest", "Destinazione", 150), ("desc", "Descrizione", 170))
        tree = theme.style(ttk.Treeview(tframe, columns=[c for c, _, _ in cols],
                                        show="tree headings", selectmode="browse", height=4),
                           "tree")
        tree.heading("#0", text="Porta locale", anchor="w")
        tree.column("#0", width=px(90), stretch=False)
        for c, title, width in cols:
            tree.heading(c, text=title, anchor="w")
            tree.column(c, width=px(width), anchor="w", stretch=(c == "desc"))
        tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb = ttk.Scrollbar(tframe, orient="vertical", command=tree.yview)
        sb.pack(side="right", fill="y", pady=1)
        tree.configure(yscrollcommand=sb.set)
        tree.tag_configure("inherited", foreground=theme.color("faint"))
        tree.bind("<Double-Button-1>", lambda e: self._edit_forward())
        tree.bind("<Return>", lambda e: (self._edit_forward(), "break")[1])
        tree.bind("<Delete>", lambda e: self._delete_forward())
        self._fwd_tree = tree
        self._refresh_forwards()

    def _refresh_forwards(self, select: Optional[int] = None) -> None:
        tree = self._fwd_tree
        tree.delete(*tree.get_children())
        for i, f in enumerate(self._forwards):
            tree.insert("", "end", iid=str(i), text=str(f.local_port),
                        values=(f"{f.dest}:{f.dest_port or f.local_port}", f.description))
        self._rows = []
        for match, ports in self._rules.items():
            desc = self._rule_desc.get(match, "")
            why = f"Host {match}" + (f" ({desc})" if desc else "")
            for n, f in enumerate(ports):
                tree.insert("", "end", iid=f"r{len(self._rows)}", text=str(f.local_port),
                            tags=("inherited",),
                            values=(f"{f.dest}:{f.dest_port or f.local_port}",
                                    f"{f.description + ' - ' if f.description else ''}{why}"))
                self._rows.append((match, n))
        if select is not None and tree.exists(str(select)):
            tree.selection_set(str(select))
            tree.focus(str(select))
            tree.see(str(select))

    def _selected_forward(self):
        """None, ("own", index) or ("rule", match, index) of the selected row."""
        sel = self._fwd_tree.selection()
        if not sel:
            return None
        if sel[0].startswith("r"):
            return ("rule", *self._rows[int(sel[0][1:])])
        return ("own", int(sel[0]))

    def _rule_host_count(self, match: str) -> int:
        return sum(1 for h in self._doc.hosts()
                   if not h.is_jump and match in self._doc.matching_rules(h.name))

    def _confirm_shared(self, match: str, action: str) -> bool:
        from tkinter import messagebox
        return messagebox.askyesno(
            "Porta condivisa",
            f"Questa porta è nel blocco condiviso \"Host {match}\" e vale per "
            f"{self._rule_host_count(match)} host.\n{action} la cambia per tutti, dalla prossima "
            f"connessione (i tunnel già aperti non cambiano).\n\nContinuare?", parent=self._top)

    def rule_ports(self, match: str) -> List[PortForward]:
        """Buffer of the ports of the shared block `match` (loaded on first use)."""
        if match not in self._rules:
            self._rules[match] = list(self._doc.rule_forwards(match))
            self._rules_loaded.setdefault(match, list(self._rules[match]))
        return self._rules[match]

    def set_rule_forward(self, match: str, idx: Optional[int], forward: PortForward) -> None:
        ports = self.rule_ports(match)
        if idx is None:
            ports.append(forward)
        else:
            ports[idx] = forward
        self._var_error.set("")
        self._refresh_forwards()

    def scope_choices(self) -> List[tuple]:
        """(key, label) of where a new port can go: this host, or a shared block that
        applies to it ("" = the host itself)."""
        out = [("", "Solo questo host")]
        name = self._host_name()
        if name:
            for match in self._doc.matching_rules(name):
                out.append((match, f"Tutti gli host {match} ({self._rule_host_count(match)} host)"))
        return out

    def _host_name(self) -> str:
        return self._vars["name"].get().strip() or (self._entry.name if self._entry else "")

    def _env(self) -> str:
        return self._entry.env if self._entry else self._var_env.get()

    def _add_forward(self) -> None:
        ForwardForm(self, None).open()

    def _edit_forward(self) -> None:
        sel = self._selected_forward()
        if sel is None:
            self._var_error.set("Seleziona una porta da modificare.")
            return
        if sel[0] == "rule":
            if self._confirm_shared(sel[1], "Modificarla"):
                ForwardForm(self, sel[2], rule=sel[1]).open()
            return
        ForwardForm(self, sel[1]).open()

    def _delete_forward(self) -> None:
        sel = self._selected_forward()
        if sel is None:
            self._var_error.set("Seleziona una porta da eliminare.")
            return
        if sel[0] == "rule":
            if not self._confirm_shared(sel[1], "Eliminarla"):
                return
            del self._rules[sel[1]][sel[2]]
            self._var_error.set("")
            self._refresh_forwards()
            return
        idx = sel[1]
        del self._forwards[idx]
        self._var_error.set("")
        self._refresh_forwards(select=min(idx, len(self._forwards) - 1))

    def check_forwards(self, forwards: List[PortForward]):
        """(normalized forwards, warnings) or raises ConfigError."""
        return self._doc.check_forwards(self._host_name(), self._env(), forwards,
                                        current=self._entry.name if self._entry else None)

    def set_forward(self, idx: Optional[int], forward: PortForward) -> None:
        if idx is None:
            self._forwards.append(forward)
            idx = len(self._forwards) - 1
        else:
            self._forwards[idx] = forward
        self._var_error.set("")
        self._refresh_forwards(select=idx)

    def _update_port_hint(self) -> None:
        if not hasattr(self, "_port_row_desc"):
            return
        try:
            free = self._doc.next_free_port(self._var_env.get())
        except Exception:
            free = None
        own = "" if self._entry is None else "Cambiala solo se serve. "
        self._port_row_desc.set(f"{own}Vuoto = prima libera ({free})." if free else own)

    def _ok(self) -> None:
        v = {k: var.get().strip() for k, var in self._vars.items()}
        doc, entry = self._doc, self._entry
        group_error = self._new_group_error()
        if group_error:
            self._var_error.set(group_error)
            return
        # host + ports: all or nothing
        snapshot = doc.snapshot() if isinstance(doc, InventoryDocument) else (list(doc.lines), doc.dirty)
        try:
            if entry is None:
                result = doc.add_host(self._var_env.get(), v["name"], dest=v["dest"],
                                      dest_port=v["dest_port"] or 22,
                                      local_port=v["local_port"] or None,
                                      description=v["description"])
            elif entry.kind == "tunnel":
                result = doc.update_host(entry.name, new_name=v["name"],
                                         dest=v["dest"] or v["name"],
                                         dest_port=v["dest_port"] or 22,
                                         local_port=v["local_port"] or None,
                                         description=v["description"])
            else:
                result = doc.update_host(entry.name, new_name=v["name"], hostname=v["hostname"],
                                         port=v["port"] or None, description=v["description"])
            if result is not None and self._forwards != self._forwards_loaded:
                doc.set_forwards(result.name, self._forwards)
            if result is not None:
                for match, ports in self._rules.items():
                    if ports != self._rules_loaded.get(match, []):
                        doc.set_rule_forwards(match, result.env, ports)
        except ConfigError as e:
            if isinstance(doc, InventoryDocument):
                doc.restore(snapshot)
            else:
                doc.lines[:], doc.dirty = snapshot
            self._var_error.set(str(e))
            return
        dlg = self._dlg
        if entry is not None and result is not None and result.name != entry.name:
            dlg._host_renamed(entry.name, result.name)
        if result is not None:
            self._apply_membership(result.name)
        dlg._var_error.set("")
        dlg._refresh_host_table(select=result.name if result else None)
        self._top.destroy()
