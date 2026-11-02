"""
Widgets for colour schemes and group colours (used by the settings dialog):

- SchemePreview  a strip showing a scheme: default background / foreground with
                 a sample line and cursor, and the 16 ANSI colours;
- SchemePicker   a combo over the catalogue (ssh.console_themes), ordered by
                 origin (Integrati, Windows Terminal, Preview, Frammenti,
                 Importati) and alphabetically inside each, with a preview;
- ColorPicker    a palette of swatches, a hex field (#RGB / #RRGGBB, checked as
                 it is typed) and "Altro..." for any other colour.

They hold no state of the application: the dialog reads `.var` / `.get()` and
is told of user changes through `on_change`. Programmatic `set()` never calls
`on_change`, so loading a group into the editor cannot write back to it.
"""

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, List, Mapping, Optional

from ..ssh import console_themes
from . import theme, widgets as w
from .theme import px

# Mid-tones that read on both the light and the dark theme.
GROUP_COLORS = ("#e74856", "#f7630c", "#f9a825", "#16c60c", "#00b294",
                "#3a96dd", "#0063b1", "#886ce4", "#e3008c", "#767676")

_ANSI_ROWS = (("black", "red", "green", "yellow", "blue", "purple", "cyan", "white"),
              ("brightBlack", "brightRed", "brightGreen", "brightYellow",
               "brightBlue", "brightPurple", "brightCyan", "brightWhite"))


def _alive(widget) -> bool:
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


class SchemePreview(tk.Canvas):
    """Strip showing one scheme (or a note when there is none to show)."""

    def __init__(self, parent, surface: str = "card", width: int = 250, height: int = 52):
        super().__init__(parent, width=px(width), height=px(height), bd=0, highlightthickness=0)
        theme.style(self, "window", surface)
        self._pw, self._ph = px(width), px(height)   # not _w: Tk's own widget path
        self._scheme: Optional[Mapping[str, str]] = None
        self._note = ""
        theme.on_change(self._redraw)
        self._redraw()

    def show(self, scheme: Optional[Mapping[str, str]], note: str = "") -> None:
        self._scheme, self._note = scheme, note
        self._redraw()

    def _redraw(self) -> None:
        if not _alive(self):
            return
        self.delete("all")
        w_, h = self._pw, self._ph
        if not self._scheme:
            self.create_rectangle(1, 1, w_ - 2, h - 2, outline=theme.color("border"), dash=(3, 3))
            self.create_text(w_ // 2, h // 2, text=self._note or "Colori predefiniti del terminale",
                             fill=theme.color("muted"), font=theme.font(9), width=w_ - px(16))
            return
        s = self._scheme
        bg = console_themes.normalize_color(s.get("background")) or "#000000"
        fg = console_themes.normalize_color(s.get("foreground")) or "#CCCCCC"
        cur = console_themes.normalize_color(s.get("cursorColor")) or fg
        left = px(110)
        self.create_rectangle(0, 0, left, h, fill=bg, outline=theme.color("border"))
        self.create_text(px(8), px(14), anchor="w", text="Aa  ssh host", fill=fg,
                         font=("Consolas", 10))
        self.create_text(px(8), h - px(14), anchor="w", text="$ ls -l", fill=fg,
                         font=("Consolas", 10))
        self.create_rectangle(left - px(16), h - px(21), left - px(9), h - px(7),
                              fill=cur, outline=cur)
        size = (w_ - left - px(8)) // 8
        sq = min(size, (h - px(4)) // 2)
        for r, keys in enumerate(_ANSI_ROWS):
            for c, key in enumerate(keys):
                color = console_themes.normalize_color(s.get(key)) or bg
                x, y = left + px(8) + c * sq, px(2) + r * sq
                self.create_rectangle(x, y, x + sq - 1, y + sq - 1, fill=color,
                                      outline=theme.color("border"))


class SchemePicker(tk.Frame):
    """Combo over the catalogue plus a preview. `var` holds the scheme *name*
    (`none_value` for "no scheme"); the combo shows labels, which carry the
    origin of each scheme once there is more than one origin."""

    def __init__(self, parent, none_label: str, none_value: str,
                 on_change: Optional[Callable[[str], None]] = None, surface: str = "card",
                 horizontal: bool = False, width: int = 26, anchor: str = "e",
                 preview_width: int = 250):
        super().__init__(parent)
        theme.style(self, "window", surface)
        self.none_label, self.none_value = none_label, none_value
        self.on_change = on_change
        self.var = tk.StringVar(value=none_value)
        self._label_var = tk.StringVar()
        self._names: List[str] = [none_value]
        self._labels: List[str] = [none_label]
        self._known = {none_value}
        self.combo = theme.style(
            ttk.Combobox(self, textvariable=self._label_var, state="readonly", width=width,
                         font=theme.font(10), values=self._labels), "combo")
        self.preview = SchemePreview(self, surface, width=preview_width)
        if horizontal:
            self.combo.pack(side="left", anchor="n")
            self.preview.pack(side="left", padx=(px(12), 0))
        else:
            self.combo.pack(anchor=anchor)
            self.preview.pack(anchor=anchor, pady=(px(8), 0))
        self.combo.bind("<<ComboboxSelected>>", self._picked)
        self.var.trace_add("write", lambda *_: self._sync())
        self._catalog: Dict[str, console_themes.SchemeInfo] = {}
        self.refresh(None)

    # --- catalogue ---------------------------------------------------------

    def refresh(self, imported: Optional[Mapping[str, Mapping]]) -> None:
        """Rebuild the choices from the catalogue (with `imported` = the dialog's
        working copy of the imported schemes)."""
        self._catalog = console_themes.catalog(imported)
        groups = console_themes.grouped_scheme_names(imported)
        tag = len(groups) > 1
        self._names, self._labels = [self.none_value], [self.none_label]
        for origin, names in groups:
            for name in names:
                self._names.append(name)
                self._labels.append(f"{name}   ·   {origin}" if tag else name)
        self._known = set(self._names)
        self._apply()

    def origins_summary(self) -> str:
        """"15 schemi: Windows Terminal 14, Importati 1" for the settings page."""
        counts: Dict[str, int] = {}
        for info in self._catalog.values():
            counts[info.origin] = counts.get(info.origin, 0) + 1
        parts = [f"{o} {counts[o]}" for o in console_themes.ORIGINS if o in counts]
        return f"{len(self._catalog)} schemi: " + ", ".join(parts) if parts else "Nessuno schema"

    # --- value -------------------------------------------------------------

    def get(self) -> str:
        return self.var.get() or self.none_value

    def set(self, name: str, notify: bool = False) -> None:
        self.var.set(name or self.none_value)       # -> _sync
        if notify and self.on_change:
            self.on_change(self.get())

    def enable(self, flag: bool) -> None:
        self.combo.configure(state="readonly" if flag else "disabled")

    # --- internals ---------------------------------------------------------

    def _apply(self) -> None:
        """Choices + shown label for the current value; a value the catalogue
        does not know (saved on another PC, or removed) stays selectable and
        is flagged, so saving never loses it silently."""
        names, labels = list(self._names), list(self._labels)
        name = self.var.get() or self.none_value
        if name not in self._known:
            names.append(name)
            labels.append(f"{name}   ·   non trovato su questo PC")
        self._shown_names = names
        self.combo.configure(values=labels)
        self._label_var.set(labels[names.index(name)])
        self._preview(name)

    def _sync(self) -> None:
        self._apply()

    def _preview(self, name: str) -> None:
        if name == self.none_value:
            self.preview.show(None)
        elif name in self._catalog:
            self.preview.show(self._catalog[name].scheme)
        else:
            self.preview.show(None, "Schema non trovato su questo PC: nessun colore applicato")

    def _picked(self, _event=None) -> None:
        idx = self.combo.current()
        if 0 <= idx < len(self._shown_names):
            self.var.set(self._shown_names[idx])
            if self.on_change:
                self.on_change(self.get())


class ColorPicker(tk.Frame):
    """Swatches, a hex field and "Altro...". `get()` is '' (no colour) or a
    lower-case '#rrggbb'."""

    def __init__(self, parent, on_change: Optional[Callable[[str], None]] = None,
                 surface: str = "card", colors=GROUP_COLORS):
        super().__init__(parent)
        theme.style(self, "window", surface)
        self.on_change = on_change
        self._colors = tuple(colors)
        self._color = ""
        self._enabled = True
        self._silent = False
        self._d, self._gap = px(22), px(8)
        self.canvas = tk.Canvas(self, height=self._d + px(8), bd=0, highlightthickness=0,
                                width=len(self._colors) * (self._d + self._gap) + px(4))
        theme.style(self.canvas, "window", surface)
        self.canvas.pack(anchor="w")
        row = theme.style(tk.Frame(self), "window", surface)
        row.pack(anchor="w", pady=(px(6), 0))
        self.var = tk.StringVar()
        self.entry = theme.style(tk.Entry(row, textvariable=self.var, font=theme.font(10), width=10),
                                 "entry")
        self.entry.pack(side="left", ipady=px(3))
        self.more = w.Button(row, "Altro...", self._choose)
        self.more.pack(side="left", padx=(px(8), 0))
        self.clear_btn = w.Button(row, "Nessuno", lambda: self.set("", notify=True))
        self.clear_btn.pack(side="left", padx=(px(8), 0))
        self.canvas.bind("<Button-1>", self._click)
        self.var.trace_add("write", lambda *_: self._typed())
        theme.on_change(self._redraw)
        self._redraw()

    # --- value -------------------------------------------------------------

    def get(self) -> str:
        return self._color

    def set(self, color: str, notify: bool = False) -> None:
        color = console_themes.normalize_color(color, upper=False) or ""
        changed = color != self._color
        self._color = color
        self._silent = True
        try:
            self.var.set(color)
        finally:
            self._silent = False
        self._mark_valid(True)
        self._redraw()
        if notify and changed and self.on_change:
            self.on_change(color)

    def enable(self, flag: bool) -> None:
        self._enabled = flag
        state = "normal" if flag else "disabled"
        for widget in (self.entry, self.more, self.clear_btn):
            widget.configure(state=state)
        self._redraw()

    # --- internals ---------------------------------------------------------

    def _mark_valid(self, ok: bool) -> None:
        self.entry.configure(fg=theme.color("text" if ok else "error"))

    def _typed(self) -> None:
        if self._silent:
            return
        text = self.var.get().strip()
        if not text:
            self._mark_valid(True)
            if self._color:
                self.set("", notify=True)
            return
        color = console_themes.normalize_color(text if text.startswith("#") else "#" + text,
                                               upper=False)
        self._mark_valid(color is not None)
        if color and color != self._color:
            self._color = color
            self._redraw()
            if self.on_change:
                self.on_change(color)

    def _items(self) -> List[str]:
        items = list(self._colors)
        if self._color and self._color not in items:
            items.append(self._color)          # a custom colour gets its own chip
        return items

    def _redraw(self) -> None:
        if not _alive(self.canvas):
            return
        c = self.canvas
        c.delete("all")
        c.configure(width=len(self._items()) * (self._d + self._gap) + px(4))
        for i, color in enumerate(self._items()):
            x = px(4) + i * (self._d + self._gap)
            y = px(4)
            if color == self._color:
                c.create_oval(x - px(3), y - px(3), x + self._d + px(3), y + self._d + px(3),
                              outline=theme.color("text"), width=2)
            c.create_oval(x, y, x + self._d, y + self._d, fill=color,
                          outline=theme.color("border"))

    def _click(self, event) -> None:
        if not self._enabled:
            return
        i = (event.x - px(4)) // (self._d + self._gap)
        items = self._items()
        if 0 <= i < len(items):
            self.set(items[i], notify=True)

    def _choose(self) -> None:
        from tkinter import colorchooser
        _rgb, hex_color = colorchooser.askcolor(color=self._color or None,
                                                parent=self.winfo_toplevel(),
                                                title="Colore del gruppo")
        if hex_color:
            self.set(hex_color, notify=True)
