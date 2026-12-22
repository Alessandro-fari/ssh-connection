"""Page Gruppi: free-form groups of hosts with color and scheme.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

from typing import List, Optional, Sequence

from .. import scheme_widgets, theme
from ..theme import px


class GroupsPage:
    """Page Gruppi: free-form groups of hosts with color and scheme."""

    def _page_groups(self, page, w, tk) -> None:
        w.label(page, "Raggruppa gli host per tema (es. Settlement, Finance), a prescindere da "
                "TEST e PROD: un host può stare in più gruppi, o in nessuno.", "hint", size=9,
                anchor="w", justify="left", wraplength=px(620)).pack(fill="x", pady=(0, px(8)))
        body = theme.style(tk.Frame(page), "window")
        body.pack(fill="both", expand=True)
        body.rowconfigure(1, weight=1)
        w.section_title(body, "Gruppi").grid(row=0, column=0, sticky="w", pady=(0, px(6)))
        w.section_title(body, "Host del gruppo").grid(row=0, column=1, sticky="w",
                                                      padx=(px(12), 0), pady=(0, px(6)))
        self._group_list = w.ListView(body, height=5, detail_width=50)
        self._group_list.grid(row=1, column=0, sticky="nsew")
        self._group_list.bind("<<ListboxSelect>>", lambda e: self._refresh_group_hosts())
        self._group_hosts = w.ListView(body, height=5, detail_width=90)
        self._group_hosts.grid(row=1, column=1, sticky="nsew", padx=(px(12), 0))
        self._group_hosts.tree.configure(selectmode="extended")
        self._group_hosts.bind("<Delete>", lambda e: self._remove_group_hosts())
        left = theme.style(tk.Frame(body), "window")
        left.grid(row=2, column=0, sticky="w", pady=(px(8), 0))
        for text, cmd, kind in (("Aggiungi", self._add_group, "primary"),
                                ("Rinomina", self._rename_group, "button"),
                                ("Elimina", self._delete_group, "button"),
                                ("Su", lambda: self._move_group(-1), "button"),
                                ("Giù", lambda: self._move_group(1), "button")):
            w.Button(left, text, cmd, kind).pack(side="left", padx=(0, px(6)))
        right = theme.style(tk.Frame(body), "window")
        right.grid(row=2, column=1, sticky="w", padx=(px(12), 0), pady=(px(8), 0))
        w.Button(right, "Aggiungi host...", self._add_group_hosts, "primary").pack(
            side="left", padx=(0, px(6)))
        w.Button(right, "Rimuovi", self._remove_group_hosts).pack(side="left")

        # Look of the selected group: tab colour and console scheme. It applies to
        # the hosts of the group; PROD keeps its title and banner, and its own
        # tab colour / scheme where the group sets none.
        card = w.Card(body)
        card.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(px(10), 0))
        inner = theme.style(tk.Frame(card, padx=px(16), pady=px(12)), "window", "card")
        inner.pack(fill="x")
        inner.columnconfigure(0, weight=1)
        inner.columnconfigure(1, weight=1)
        self._var_style_title = tk.StringVar()
        w.label(inner, "", surface="card", anchor="w",
                textvariable=self._var_style_title).grid(row=0, column=0, columnspan=2, sticky="w")
        w.label(inner, "Colore della scheda", "hint", "card", size=9, anchor="w").grid(
            row=1, column=0, sticky="w", pady=(px(6), px(4)))
        w.label(inner, "Schema colori del terminale", "hint", "card", size=9, anchor="w").grid(
            row=1, column=1, sticky="w", padx=(px(16), 0), pady=(px(6), px(4)))
        self._group_color = scheme_widgets.ColorPicker(inner, on_change=self._group_color_changed)
        self._group_color.grid(row=2, column=0, sticky="nw")
        self._group_scheme = scheme_widgets.SchemePicker(
            inner, "Nessuno (predefinito)", "", on_change=self._group_scheme_changed,
            anchor="w", width=24)
        self._group_scheme.grid(row=2, column=1, sticky="nw", padx=(px(16), 0))
        w.label(inner, "Valgono per gli host del gruppo (colore: scheda di Windows Terminal). "
                "Su PROD restano il titolo [PROD] e il banner rosso; senza colore o schema di "
                "gruppo, PROD usa la scheda rossa e il tema delle console PROD.", "hint", "card", size=8, anchor="w", justify="left",
                wraplength=px(600)).grid(row=3, column=0, columnspan=2, sticky="w",
                                         pady=(px(8), 0))
        # Each column is at least as wide as its row of buttons (measured, so it
        # holds at any DPI scale): equal halves cut "Giù" off at the default size.
        body.update_idletasks()
        body.columnconfigure(0, weight=3, minsize=left.winfo_reqwidth())
        body.columnconfigure(1, weight=2, minsize=right.winfo_reqwidth() + px(12))

    def _group_names(self) -> List[str]:
        return list(self._groups)

    def _selected_group(self) -> Optional[str]:
        sel = self._group_list.curselection()
        names = self._group_names()
        return names[sel[0]] if sel and sel[0] < len(names) else None

    def _refresh_groups(self, select: Optional[str] = None) -> None:
        keep = select if select is not None else self._selected_group()
        lb = self._group_list
        lb.delete(0, "end")
        names = self._group_names()
        for g in names:
            lb.insert("end", f"  {g}", image=self._dot((self._group_styles.get(g) or {}).get("color", "")),
                      detail=str(len(self._groups[g])))
        if not names:
            lb.insert("end", "  Nessun gruppo: premi Aggiungi", tags=("muted",))
        elif keep in self._groups:
            lb.selection_set(names.index(keep))
            lb.see(names.index(keep))
        else:
            lb.selection_set(0)
        self._refresh_group_hosts()

    def _dot(self, color: str):
        """Colour dot of a group in the list (an empty one keeps the text aligned)."""
        from .. import widgets
        s = px(12)

        def draw(d, k):
            if color:
                box = [k, k, s * k - k - 1, s * k - k - 1]
                d.ellipse(box, fill=widgets._rgba(color), outline=widgets._rgba(theme.color("border")))
        return widgets._photo(("group-dot", color or ""), (s, s), draw)

    def _load_group_style(self) -> None:
        """Show the look of the selected group in the editor (no write back)."""
        group = self._selected_group()
        style = self._group_styles.get(group) or {} if group else {}
        self._var_style_title.set(f"Aspetto del gruppo {group}" if group else
                                  "Seleziona un gruppo per sceglierne colore e schema")
        self._group_color.set(style.get("color", ""))
        self._group_scheme.set(style.get("scheme", ""))
        self._group_color.enable(group is not None)
        self._group_scheme.enable(group is not None)

    def _group_color_changed(self, color: str) -> None:
        self._set_style_field("color", color)

    def _group_scheme_changed(self, name: str) -> None:
        self._set_style_field("scheme", name)

    def _set_style_field(self, key: str, value: str) -> None:
        group = self._selected_group()
        if group is None:
            return
        style = dict(self._group_styles.get(group) or {"color": "", "scheme": ""})
        style[key] = value
        if style["color"] or style["scheme"]:
            self._group_styles[group] = style
        else:
            self._group_styles.pop(group, None)
        self._style_editing = True          # redrawing the list must not rewrite the editor
        try:
            self._refresh_groups(select=group)
        finally:
            self._style_editing = False

    def _refresh_scheme_pickers(self) -> None:
        """Catalogue (with the working copy of the imported schemes) -> pickers."""
        self._prod_picker.refresh(self._color_schemes)
        self._group_scheme.refresh(self._color_schemes)
        imported = len(self._color_schemes)
        self._var_schemes_info.set(
            self._prod_picker.origins_summary()
            + (f". Importati da te: {imported} (si salvano con Salva)." if imported else
               ". Importa quelli che non trovi qui: un file .json o il testo incollato."))

    def _refresh_group_hosts(self) -> None:
        if not self._style_editing:
            self._load_group_style()
        lb = self._group_hosts
        lb.delete(0, "end")
        group = self._selected_group()
        hosts = self._groups.get(group, []) if group else []
        for h in hosts:
            lb.insert("end", f"  {h}", detail=self._env_of.get(h) or "non più nel config")
        if group and not hosts:
            lb.insert("end", "  Gruppo vuoto: premi Aggiungi host", tags=("muted",))

    def _group_name_error(self, name: str, ignore: Optional[str] = None) -> Optional[str]:
        if not name.strip():
            return "Il nome del gruppo non può essere vuoto."
        taken = {g.lower() for g in self._groups if g != ignore}
        if name.strip().lower() in taken:
            return f"Esiste già un gruppo chiamato {name.strip()}."
        return None

    def _create_group(self, name: str) -> bool:
        error = self._group_name_error(name)
        self._var_error.set(error or "")
        if error:
            return False
        name = name.strip()
        self._groups[name] = []
        self._refresh_groups(select=name)
        return True

    def _rename_group_to(self, old: str, new: str) -> bool:
        error = self._group_name_error(new, ignore=old)
        self._var_error.set(error or "")
        if error:
            return False
        new = new.strip()
        self._groups = {(new if g == old else g): h for g, h in self._groups.items()}
        self._group_styles = {(new if g == old else g): st for g, st in self._group_styles.items()}
        self._refresh_groups(select=new)
        return True

    def _remove_group(self, name: str) -> None:
        names = self._group_names()
        idx = names.index(name)
        del self._groups[name]
        self._group_styles.pop(name, None)
        names.remove(name)
        self._refresh_groups(select=names[min(idx, len(names) - 1)] if names else None)

    def _move_group(self, delta: int) -> None:
        group = self._selected_group()
        if group is None:
            return
        names = self._group_names()
        idx, new = names.index(group), names.index(group) + delta
        if not 0 <= new < len(names):
            return
        names[idx], names[new] = names[new], names[idx]
        self._groups = {g: self._groups[g] for g in names}
        self._refresh_groups(select=group)

    def _add_hosts_to_group(self, group: str, hosts: Sequence[str]) -> None:
        have = self._groups[group]
        have += [h for h in dict.fromkeys(hosts) if h not in have]
        self._refresh_groups(select=group)

    def _remove_hosts_from_group(self, group: str, hosts: Sequence[str]) -> None:
        self._groups[group] = [h for h in self._groups[group] if h not in set(hosts)]
        self._refresh_groups(select=group)

    def _add_group(self) -> None:
        name = self._ask_text("Nuovo gruppo", "Nome del gruppo")
        if name is not None:
            self._create_group(name)

    def _rename_group(self) -> None:
        group = self._selected_group()
        if group is None:
            self._var_error.set("Seleziona un gruppo da rinominare.")
            return
        name = self._ask_text("Rinomina gruppo", "Nuovo nome del gruppo", group)
        if name is not None:
            self._rename_group_to(group, name)

    def _delete_group(self) -> None:
        from tkinter import messagebox
        group = self._selected_group()
        if group is None:
            self._var_error.set("Seleziona un gruppo da eliminare.")
            return
        if messagebox.askyesno("Elimina gruppo", f"Eliminare il gruppo {group}?\n\nGli host "
                               f"restano dove sono: viene tolto solo il raggruppamento. Si "
                               f"salva con Salva.", parent=self._top):
            self._var_error.set("")
            self._remove_group(group)

    def _add_group_hosts(self) -> None:
        group = self._selected_group()
        if group is None:
            self._var_error.set("Crea o seleziona un gruppo.")
            return
        hosts = self._pick_hosts(exclude=set(self._groups[group]))
        if hosts:
            self._var_error.set("")
            self._add_hosts_to_group(group, hosts)

    def _remove_group_hosts(self) -> None:
        group = self._selected_group()
        if group is None:
            return
        hosts = self._groups[group]
        picked = [hosts[i] for i in self._group_hosts.curselection() if i < len(hosts)]
        if picked:
            self._remove_hosts_from_group(group, picked)
