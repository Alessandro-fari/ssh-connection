"""Sub-screens of the settings dialog (as in Windows Settings): forms and pickers
replace the page inside the same window, with a "Indietro" button, instead of
opening popup windows.

Views stack: the host form opens the port form on top of itself. Destroying a
view (`view.destroy()`) goes back to the one below; the sidebar, closing the
window and reloading the values drop them all.
"""

from __future__ import annotations

from typing import Callable, List, Optional, TYPE_CHECKING

import tkinter as tk

from .. import theme
from .. import widgets as w
from ..theme import px

if TYPE_CHECKING:
    from .dialog import SettingsDialog


class SubView(tk.Frame):
    """One sub-screen: back header, scrollable `body`, fixed `foot` (error and
    buttons stay visible whatever the height of the content)."""

    def __init__(self, dialog: SettingsDialog, title: str):
        super().__init__(dialog._content)
        theme.style(self, "window")
        self._dlg = dialog
        self.title = title
        self.on_ok: Optional[Callable[[], None]] = None     # Return
        head = theme.style(tk.Frame(self), "window")
        head.pack(side="top", fill="x", pady=(0, px(12)))
        w.Button(head, "← Indietro", self.destroy).pack(side="left")
        w.page_title(head, title).pack(side="left", padx=(px(14), 0))
        self.foot = theme.style(tk.Frame(self), "window")
        self.foot.pack(side="bottom", fill="x")
        scroll = w.ScrollFrame(self)
        scroll.pack(side="top", fill="both", expand=True)
        self.body = scroll.inner

    def destroy(self) -> None:
        super().destroy()
        self._dlg._view_destroyed(self)


class ViewsMixin:
    """The stack of sub-screens shown over the current page."""

    def _new_view(self, title: str) -> SubView:
        return SubView(self, title)

    def _push_view(self, view: SubView) -> None:
        if self._views:
            self._views[-1].pack_forget()
        else:                                   # leave the page and its "Salva" footer
            self._pages[self._current_page].pack_forget()
            self._footer.pack_forget()
            self._footer_line.pack_forget()
        self._views.append(view)
        view.pack(fill="both", expand=True)

    def _wait_view(self, view: SubView, focus=None) -> None:
        """Show `view` and return when it has been closed (for one-value pickers)."""
        self._push_view(view)
        if focus is not None:
            focus.focus_set()
        view.wait_window()

    def _view_destroyed(self, view: SubView) -> None:
        if view not in self._views:
            return
        i = self._views.index(view)
        above: List[SubView] = self._views[i + 1:]
        del self._views[i:]
        for v in above:
            v.destroy()
        try:
            if self._views:
                self._views[-1].pack(fill="both", expand=True)
            else:
                self._footer.pack(side="bottom", fill="x", before=self._content)
                self._footer_line.pack(side="bottom", fill="x", before=self._content)
                self._pages[self._current_page].pack(fill="both", expand=True)
        except tk.TclError:
            pass                                # the whole window is being destroyed

    def _close_views(self) -> None:
        if self._views:
            self._views[0].destroy()            # takes the ones above with it

    def _on_escape(self, _event=None) -> str:
        if self._views:
            self._views[-1].destroy()
            return "break"
        return self._hide()

    def _on_return(self, _event=None) -> None:
        if self._views and self._views[-1].on_ok:
            self._views[-1].on_ok()
