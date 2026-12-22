"""ForwardForm: sub-screen of the settings dialog.
"""

from __future__ import annotations

from typing import Dict, Optional, TYPE_CHECKING

from ...ssh.ssh_config_editor import ConfigError, PortForward
from .. import theme
from ..theme import px

if TYPE_CHECKING:
    from .host_form import HostForm


class ForwardForm:
    """Sub-screen on top of HostForm: one forwarded port, either of the host
    itself or (`rule` given) of a shared wildcard block that applies to it."""

    def __init__(self, host_form: HostForm, idx: Optional[int], rule: Optional[str] = None):
        self._form = host_form
        self._idx = idx
        self._target = host_form if rule is None else RuleView(host_form, rule)
        self._fwd = self._target._forwards[idx] if idx is not None else None

    def open(self) -> None:
        import tkinter as tk

        from .. import widgets as w
        dlg, f = self._form._dlg, self._fwd
        title = "Nuova porta inoltrata" if f is None else f"Porta {f.local_port}"
        view = self._top = dlg._new_view(title)
        body = view.body
        w.label(body, "Come una riga LocalForward: la porta locale del PC porta a "
                "destinazione:porta vista dall'host.", "hint", size=9, anchor="w",
                justify="left", wraplength=px(400)).pack(fill="x", pady=(px(2), px(14)))
        card = w.Card(body)
        card.pack(fill="x")
        self._vars: Dict[str, tk.StringVar] = {}

        def field(key, title, desc, value, width, first=False):
            var = tk.StringVar(value=value)
            self._vars[key] = var
            _, e, _ = w.setting_row(card, title, desc, first=first, control=lambda p: theme.style(
                tk.Entry(p, textvariable=var, font=theme.font(10), width=width), "entry"))
            e.grid_configure(ipady=px(4))
            return e

        # new port: where it goes (this host's block, or a shared block it matches)
        scopes = self._form.scope_choices() if f is None and self._target is self._form else []
        self._scope_keys = {label: key for key, label in scopes}
        if len(scopes) > 1:
            from tkinter import ttk
            self._var_scope = tk.StringVar(value=scopes[0][1])
            w.setting_row(
                card, "Dove", "Solo questo host, oppure il blocco condiviso (es. i tunnel DB): "
                "in quel caso la porta vale per tutti gli host del blocco.", first=True,
                control=lambda p: ttk.Combobox(p, textvariable=self._var_scope, state="readonly",
                                               width=30, values=[label for _, label in scopes]))
        first = field("local_port", "Porta locale", "La porta da usare sul PC (localhost).",
                      "" if f is None else str(f.local_port), 8, first=not len(scopes) > 1)
        field("dest", "Destinazione", "Nome o IP visto dall'host. Vuoto = localhost (l'host "
              "stesso).", "" if f is None or f.dest == "localhost" else f.dest, 22)
        field("dest_port", "Porta remota", "Vuoto = uguale alla porta locale.",
              "" if f is None or f.dest_port == f.local_port else str(f.dest_port), 8)
        field("description", "Descrizione", "Facoltativa, scritta come commento sopra la riga.",
              "" if f is None else f.description, 26)

        self._var_error = tk.StringVar()
        w.label(view.foot, "", "error", size=9, anchor="w", justify="left", wraplength=px(400),
                textvariable=self._var_error).pack(fill="x", pady=(px(10), 0))
        btns = theme.style(tk.Frame(view.foot), "window")
        btns.pack(fill="x", pady=(px(10), 0))
        w.Button(btns, "Aggiungi" if f is None else "Applica", self._ok, "primary",
                 width=10).pack(side="right")
        w.Button(btns, "Annulla", view.destroy, width=10).pack(side="right", padx=(0, px(8)))
        view.on_ok = self._ok
        dlg._push_view(view)
        first.focus_set()

    def _ok(self) -> None:
        from tkinter import messagebox
        v = {k: var.get().strip() for k, var in self._vars.items()}
        if not v["local_port"].isdigit():
            self._var_error.set("Porta locale: inserire un numero.")
            return
        if v["dest_port"] and not v["dest_port"].isdigit():
            self._var_error.set("Porta remota: inserire un numero.")
            return
        target = self._target
        if getattr(self, "_var_scope", None) is not None:
            key = self._scope_keys.get(self._var_scope.get(), "")
            if key:
                target = RuleView(self._form, key)
        old = self._fwd
        fwd = PortForward(int(v["local_port"]), v["dest"] or "localhost",
                          int(v["dest_port"]) if v["dest_port"] else None, v["description"],
                          bind=old.bind if old else "", origin=old.origin if old else None)
        candidate = list(target._forwards)
        if self._idx is None:
            candidate.append(fwd)
        else:
            candidate[self._idx] = fwd
        try:
            normalized, warnings = target.check_forwards(candidate)
        except ConfigError as e:
            self._var_error.set(str(e))
            return
        fwd = normalized[len(candidate) - 1 if self._idx is None else self._idx]
        mine = [m for m in warnings if f" {fwd.local_port} " in m]
        if mine and not messagebox.askyesno("Porta già usata", mine[0] + "\n\nContinuare?",
                                            parent=self._top):
            return
        try:
            target.set_forward(self._idx, fwd)
        except ConfigError as e:
            self._var_error.set(str(e))
            return
        self._top.destroy()                    # back to the host screen


class RuleView:
    """The ports of one shared wildcard block (Host *it1pe*, `rules` of the JSON)
    as ForwardForm sees them. Edits stay in the HostForm's buffer and reach the
    working copy of the config only with its Applica."""

    def __init__(self, host_form: HostForm, match: str):
        self._form = host_form
        self.match = match

    @property
    def _forwards(self):
        return self._form.rule_ports(self.match)

    def check_forwards(self, forwards):
        return self._form._doc.check_rule_forwards(self.match, self._form._env(), forwards)

    def set_forward(self, idx: Optional[int], forward: PortForward) -> None:
        self._form.set_rule_forward(self.match, idx, forward)
