"""Page Preferiti: working copy of favorites and recents.

Moved verbatim from the former settings_dialog.py; `self` is the
SettingsDialog, which owns every attribute used here.
"""

from typing import Optional

from ...config.app_settings import AppSettings
from .. import theme
from ..theme import px


class FavoritesPage:
    """Page Preferiti: working copy of favorites and recents."""

    def _page_favorites(self, page, w, tk) -> None:
        self._var_fav_filter = tk.StringVar()
        bar = theme.style(tk.Frame(page), "window")
        bar.pack(fill="x")
        w.SearchEntry(bar, self._var_fav_filter, "Filtra host...").pack(
            side="left", fill="x", expand=True)
        w.Button(bar, "Aggiungi ai preferiti", self._add_favorite, "primary").pack(
            side="left", padx=(px(8), 0))
        self._var_fav_filter.trace_add("write", lambda *_: self._refresh_hosts())
        self._hosts_list = w.ListView(page, height=6, detail_width=60)
        self._hosts_list.pack(fill="both", expand=True, pady=(px(6), 0))
        self._hosts_list.bind("<Double-Button-1>", lambda e: self._add_favorite())

        w.section_title(page, "Preferiti — in cima al menu e alla ricerca, in quest'ordine").pack(
            fill="x", pady=(px(16), px(6)))
        favrow = theme.style(tk.Frame(page), "window")
        favrow.pack(fill="both", expand=True)
        self._fav_list = w.ListView(favrow, height=5, detail_width=150)
        self._fav_list.pack(side="left", fill="both", expand=True)
        self._fav_list.bind("<Double-Button-1>", lambda e: self._remove_favorite())
        side = theme.style(tk.Frame(favrow), "window")
        side.pack(side="left", fill="y", padx=(px(8), 0))
        for text, cmd in (("Su", lambda: self._move_favorite(-1)),
                          ("Giù", lambda: self._move_favorite(1)),
                          ("Rimuovi", self._remove_favorite)):
            w.Button(side, text, cmd, width=8).pack(fill="x", pady=(0, px(6)))

        rec = theme.style(tk.Frame(page), "window")
        rec.pack(fill="x", pady=(px(10), 0))
        self._var_recents = tk.StringVar()
        w.label(rec, "", "hint", size=9, textvariable=self._var_recents).pack(side="left")
        w.Button(rec, "Svuota recenti", self._clear_recents).pack(side="right")

    def _refresh_hosts(self) -> None:
        needle = self._var_fav_filter.get().strip().lower()
        lb = self._hosts_list
        lb.delete(0, "end")
        self._shown_hosts = []
        for env, hosts in self._envs:
            for h in hosts:
                if needle and needle not in h.lower():
                    continue
                self._shown_hosts.append(h)
                mark = "★  " if h in self._favorites else ""
                lb.insert("end", f"  {mark}{h}", detail=env)
        if self._shown_hosts:
            lb.selection_set(0)

    def _refresh_favorites(self, select: Optional[int] = None) -> None:
        lb = self._fav_list
        lb.delete(0, "end")
        for h in self._favorites:
            env = self._env_of.get(h)
            lb.insert("end", f"  {h}", detail=env or "non più nel config")
        if not self._favorites:
            lb.insert("end", "  Nessun preferito: scegli un host sopra e premi Aggiungi",
                      tags=("muted",))
        elif select is not None:
            select = max(0, min(select, len(self._favorites) - 1))
            lb.selection_set(select)
            lb.see(select)

    def _add_favorite(self) -> None:
        sel = self._hosts_list.curselection()
        if not sel:
            return
        host = self._shown_hosts[sel[0]]
        if host not in self._favorites:
            self._favorites.append(host)
        self._refresh_favorites(select=self._favorites.index(host))
        self._refresh_hosts_keep(sel[0])

    def _refresh_hosts_keep(self, idx: int) -> None:
        self._refresh_hosts()
        self._hosts_list.selection_clear(0, "end")
        if idx < len(self._shown_hosts):
            self._hosts_list.selection_set(idx)
            self._hosts_list.see(idx)

    def _selected_favorite(self) -> Optional[int]:
        sel = self._fav_list.curselection()
        if not sel or not self._favorites:
            return None
        return sel[0]

    def _remove_favorite(self) -> None:
        idx = self._selected_favorite()
        if idx is None:
            return
        del self._favorites[idx]
        self._refresh_favorites(select=idx)
        self._refresh_hosts_keep(self._hosts_list.curselection()[0]
                                 if self._hosts_list.curselection() else 0)

    def _move_favorite(self, delta: int) -> None:
        idx = self._selected_favorite()
        if idx is None:
            return
        new = idx + delta
        if not 0 <= new < len(self._favorites):
            return
        favs = self._favorites
        favs[idx], favs[new] = favs[new], favs[idx]
        self._refresh_favorites(select=new)

    def _clear_recents(self) -> None:
        AppSettings.update(recents=[])
        self._var_recents.set("Recenti: 0")
