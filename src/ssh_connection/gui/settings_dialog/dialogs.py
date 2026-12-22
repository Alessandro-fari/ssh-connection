"""Small sub-screens shared by the pages: ask for a text, pick names or hosts.
They are shown inside the settings window (views.py) and return the answer when
closed. `self` is the SettingsDialog, which owns every attribute used here.
"""

from typing import Dict, List, Optional, Sequence, Set

from .. import theme
from ..theme import px


class PickersMixin:
    """One-question sub-screens."""

    def _ask_text(self, title: str, prompt: str, initial: str = "",
                  secret: bool = False) -> Optional[str]:
        """Modal one-line input; None when cancelled."""
        import tkinter as tk

        from .. import widgets as w
        view = self._new_view(title)
        body = view.body
        w.label(body, prompt, "hint", size=9, anchor="w").pack(fill="x", pady=(px(2), px(10)))
        var = tk.StringVar(value=initial)
        entry = theme.style(tk.Entry(body, textvariable=var, font=theme.font(10), width=34,
                                     show="•" if secret else ""), "entry")
        entry.pack(fill="x", ipady=px(4))
        result: Dict[str, str] = {}

        def ok():
            result["value"] = var.get()
            view.destroy()
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, "OK", ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        view.on_ok = ok
        entry.select_range(0, "end")
        self._wait_view(view, entry)
        return result.get("value")

    def _pick_names(self, title: str, prompt: str, names: Sequence[str], ok_text: str) -> List[str]:
        """Modal multi-selection among `names`."""
        import tkinter as tk

        from .. import widgets as w
        view = self._new_view(title)
        body = view.body
        w.label(body, prompt, "hint", size=9, anchor="w", justify="left",
                wraplength=px(420)).pack(fill="x", pady=(px(2), px(10)))
        lv = w.ListView(body, height=10)
        lv.tree.configure(selectmode="extended")
        lv.pack(fill="both", expand=True)
        for n in names:
            lv.insert("end", f"  {n}")
        result: List[str] = []

        def ok():
            result.extend(names[i] for i in lv.curselection() if i < len(names))
            view.destroy()
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, ok_text, ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        self._wait_view(view)
        return result

    def _pick_hosts(self, exclude: Set[str]) -> List[str]:
        """Modal multi-selection among the hosts of the config (not in `exclude`)."""
        import tkinter as tk

        from .. import widgets as w
        view = self._new_view("Aggiungi host al gruppo")
        body = view.body
        w.label(body, "Seleziona uno o più host (Ctrl / Maiusc per più righe).", "hint", size=9,
                anchor="w").pack(fill="x", pady=(px(2), px(10)))
        var = tk.StringVar()
        w.SearchEntry(body, var, "Filtra host...").pack(fill="x")
        lv = w.ListView(body, height=12, detail_width=60)
        lv.tree.configure(selectmode="extended")
        lv.pack(fill="both", expand=True, pady=(px(6), 0))
        shown: List[str] = []

        def fill(*_):
            needle = var.get().strip().lower()
            lv.delete(0, "end")
            shown.clear()
            for env, hosts in self._envs:
                for h in hosts:
                    if h in exclude or (needle and needle not in h.lower()):
                        continue
                    shown.append(h)
                    lv.insert("end", f"  {h}", detail=env)
        var.trace_add("write", fill)
        fill()
        result: List[str] = []

        def ok():
            result.extend(shown[i] for i in lv.curselection() if i < len(shown))
            view.destroy()
        lv.bind("<Double-Button-1>", lambda e: ok())
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, "Aggiungi", ok, "primary", width=10).pack(side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        self._wait_view(view)
        return result
