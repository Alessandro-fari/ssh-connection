"""Rounded corners for the Tk widgets of the app: the one place that decides
their shape. `theme` calls `apply` for every widget painted with a rounded role
(cards, fields, buttons, sidebar rows...), so pages need nothing of their own.

Tk only draws rectangles. Each rounded widget gets four small antialiased corner
pieces on top of it, clipped (window region) to what lies outside the arc, so
they never cover the content.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import tkinter as tk
from typing import Callable, Optional, Tuple

from PIL import Image, ImageDraw, ImageTk

RADIUS = 10          # at 96 DPI: change it here for the whole interface

_gdi = ctypes.WinDLL("gdi32")            # private instances: own argtypes
_user = ctypes.WinDLL("user32")
_gdi.CreateRectRgn.restype = wt.HRGN
_gdi.CreateEllipticRgn.restype = wt.HRGN
_gdi.CombineRgn.argtypes = [wt.HRGN, wt.HRGN, wt.HRGN, ctypes.c_int]
_gdi.DeleteObject.argtypes = [wt.HGDIOBJ]
_user.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
_RGN_DIFF = 4

# relx, rely, anchor, offset (in radii) of the circle centre in the corner square
_CORNERS = ((0, 0, "nw", (1, 1)), (1, 0, "ne", (0, 1)),
            (0, 1, "sw", (1, 0)), (1, 1, "se", (0, 0)))

Colors = Callable[[tk.Widget], Tuple[str, str, str]]     # outside, line, inside

_images: dict = {}


def apply(widget, radius: int, colors: Optional[Colors] = None) -> None:
    """Round `widget` (radius in screen pixels) with its current colours; safe to
    call again after they change (theme, hover, focus)."""
    corners = getattr(widget, "_corners", None)
    if corners is None:
        corners = widget._corners = _Corners(widget, radius, colors or _widget_colors)
    corners.colors = colors or _widget_colors
    corners.schedule()


def refresh(widget) -> None:
    """Redraw the corners of `widget`, if it has them."""
    corners = getattr(widget, "_corners", None)
    if corners is not None:
        corners.schedule()


def _widget_colors(widget) -> Tuple[str, str, str]:
    inside = str(widget.cget("bg"))
    try:
        outside = str(widget.master.cget("bg"))
    except tk.TclError:
        outside = inside
    line = inside
    # tk.Button draws no highlight border on Windows
    if widget.winfo_class() != "Button" and int(str(widget.cget("highlightthickness"))):
        focused = str(widget.tk.call("focus")) == str(widget)
        line = str(widget.cget("highlightcolor" if focused else "highlightbackground"))
    return outside, line, inside


def _quadrants(widget, r: int, outside: str, line: str, inside: str) -> list:
    """Images of the four corners of a circle of radius `r` on `outside`."""
    rgb = tuple(tuple(v // 257 for v in widget.winfo_rgb(c)) for c in (outside, line, inside))
    key = (r, rgb, id(widget.tk))
    if key not in _images:
        k = 4
        big = Image.new("RGB", (2 * r * k, 2 * r * k), rgb[0])
        ImageDraw.Draw(big).ellipse([0, 0, 2 * r * k - 1, 2 * r * k - 1], fill=rgb[2],
                                    outline=rgb[1], width=k)
        circle = big.resize((2 * r, 2 * r), Image.LANCZOS)
        _images[key] = [ImageTk.PhotoImage(circle.crop((x * r, y * r, (x + 1) * r, (y + 1) * r)),
                                           master=widget)
                        for x, y, _, _ in _CORNERS]
    return _images[key]


def _clip(label, r: int, centre: Tuple[int, int]) -> None:
    """Keep only the part of the corner square outside the arc (and its line)."""
    cx, cy = centre[0] * r, centre[1] * r
    region = _gdi.CreateRectRgn(0, 0, r, r)
    inner = _gdi.CreateEllipticRgn(cx - r + 1, cy - r + 1, cx + r, cy + r)
    _gdi.CombineRgn(region, region, inner, _RGN_DIFF)
    _gdi.DeleteObject(inner)
    _user.SetWindowRgn(label.winfo_id(), region, True)     # owns `region` now


class _Corners:
    def __init__(self, widget, radius: int, colors: Colors):
        self.widget, self.radius, self.colors = widget, radius, colors
        self._pending = False
        self._shaped = 0                 # radius the window regions were made for
        self.labels = [tk.Label(widget, bd=0, highlightthickness=0, padx=0, pady=0)
                       for _ in _CORNERS]
        for event in ("<Configure>", "<Map>", "<FocusIn>", "<FocusOut>"):
            # tk.Misc: composites (ListView) forward their own bind() to a child
            tk.Misc.bind(widget, event, lambda e: self.schedule(), "+")

    def schedule(self) -> None:
        # later, once: parents are painted and children created by then
        if not self._pending:
            self._pending = True
            try:
                self.widget.after_idle(self._draw)
            except tk.TclError:
                self._pending = False

    def _draw(self) -> None:
        self._pending = False
        widget = self.widget
        try:
            if not widget.winfo_exists():
                return
            r = min(self.radius, max(2, widget.winfo_reqheight() // 2))
            images = _quadrants(widget, r, *self.colors(widget))
            for label, image, (relx, rely, anchor, centre) in zip(self.labels, images, _CORNERS):
                label.configure(image=image)
                label.place(relx=relx, rely=rely, anchor=anchor, bordermode="outside")
                label.lift()
                if self._shaped != r:
                    _clip(label, r, centre)
            self._shaped = r
        except tk.TclError:
            pass                                    # destroyed meanwhile
        except (OSError, ValueError) as e:
            logging.debug(f"Rounded corners failed: {e}")
