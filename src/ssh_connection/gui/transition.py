"""Smooth resize of the two panes of a window (navigation + content).

Moving the live widgets cannot be fluid: each one is a native window that
repaints on its own. So what moves is a picture of them:

1. photograph the window as it is (A) and cover it with that picture;
2. under the cover, give the widgets their final layout and photograph it (B);
3. draw the frames in between from A and B on the cover, one per screen refresh;
4. remove the cover: the real widgets are already there.

A frame is not a cross-fade: every pixel row of a pane is cut where A and B stop
matching, so what is anchored to the left follows the left edge, what is anchored
to the right stays with the right edge and the gap between them grows or shrinks,
as a real layout at that width would. Rows made of two columns are cut twice, each
gap taking its column's share of the change. Only a row that fits neither is
cross-faded.
"""

import contextlib
import ctypes
import ctypes.wintypes as wt
import logging
import time
from collections import Counter
from typing import Callable, List, Optional, Tuple

from PIL import Image

DURATION = 0.25          # seconds

_user = ctypes.WinDLL("user32")          # private instances: own argtypes
_gdi = ctypes.WinDLL("gdi32")
_msimg = ctypes.WinDLL("msimg32")
_dwm = ctypes.WinDLL("dwmapi")


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", wt.BYTE), ("BlendFlags", wt.BYTE),
                ("SourceConstantAlpha", wt.BYTE), ("AlphaFormat", wt.BYTE)]


_user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user.RedrawWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.HRGN, wt.UINT]
_user.GetDCEx.restype = wt.HDC
_user.GetDCEx.argtypes = [wt.HWND, wt.HRGN, wt.DWORD]
_user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_user.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
_user.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_user.CreateWindowExW.restype = wt.HWND
_user.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                                  wt.HINSTANCE, wt.LPVOID]
_user.DestroyWindow.argtypes = [wt.HWND]
_user.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
_user.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.c_void_p, ctypes.c_void_p, wt.HDC,
                                      ctypes.c_void_p, wt.COLORREF, ctypes.c_void_p, wt.DWORD]
_gdi.CreateCompatibleDC.restype = wt.HDC
_gdi.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi.CreateDIBSection.restype = wt.HBITMAP
_gdi.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                  ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
_gdi.SelectObject.restype = wt.HGDIOBJ
_gdi.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi.DeleteDC.argtypes = [wt.HDC]
_gdi.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
_gdi.CreateRoundRectRgn.restype = wt.HRGN
_msimg.AlphaBlend.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              _BLENDFUNCTION]

_SRCCOPY = 0x00CC0020
_WM_SETREDRAW = 0x000B
_RDW_REPAINT_ALL = 0x0001 | 0x0004 | 0x0080 | 0x0100   # invalidate, erase, children, now


# ----------------------------------------------------------------------
# The cuts of every row (pure PIL, no window needed)

Cuts = Optional[Tuple[Tuple[int, int], ...]]


def _common(one: bytes, other: bytes, from_end: bool = False) -> int:
    """Pixels two runs of RGB pixels share at their head (or tail), by bisection:
    slices compare at memory speed, far faster than pixel by pixel."""
    low, high = 0, min(len(one), len(other))
    while low < high:
        mid = (low + high + 1) // 2
        same = one[-mid:] == other[-mid:] if from_end else one[:mid] == other[:mid]
        low, high = (mid, high) if same else (low, mid - 1)
    return low // 3


def _preferred(ranges: List[Tuple[int, int]], size: int) -> int:
    """The column inside as many ranges as possible: neighbouring rows cut alike."""
    votes = [0] * (size + 2)
    for low, high in ranges:
        votes[low] += 1
        votes[high + 1] -= 1
    best, total, column = -1, 0, size
    for k in range(size + 1):
        total += votes[k]
        if total > best:
            best, column = total, k
    return column


def _shift_of(middle: bytes, wide_row: bytes, start: int) -> int:
    """How far to the right of column `start` the `middle` run sits in the wide
    row (0: not there)."""
    at = wide_row.find(middle, 3 * start + 3)
    while at >= 0 and at % 3:                       # a match across pixels
        at = wide_row.find(middle, at + 1)
    return at // 3 - start if at >= 0 else 0


def seams(narrow: Image.Image, wide: Image.Image) -> List[Tuple[int, int, Cuts]]:
    """[(y, height, cuts)] covering the rows of two pictures of the same pane at
    two widths. `cuts` is ((k, grows), ...): at column k of the narrow row go
    `grows` pixels of the wide one, so that with all of them in, the narrow row
    is exactly the wide one. None where no such cut exists (cross-fade)."""
    wn, height = narrow.size
    total = wide.size[0] - wn
    a, b = narrow.convert("RGB").tobytes(), wide.convert("RGB").tobytes()
    row_a, row_b = 3 * wn, 3 * wide.size[0]
    found = []       # per row: None, or ((lowest k, highest k, grows), ...)
    split = []       # rows that may be two columns: (y, narrow, wide, head, end, shift)
    for y in range(height):
        one = a[y * row_a:(y + 1) * row_a]
        two = b[y * row_b:(y + 1) * row_b]
        head = _common(one, two[:row_a])
        tail = _common(one, two[-row_a:], True)
        if head + tail >= wn:                       # one gap
            found.append(((wn - tail, head, total),))
            continue
        found.append(None)
        end = wn - tail
        shift = _shift_of(one[3 * head:3 * end], two, head)
        split.append((y, one, two, head, end, shift if 0 < shift < total else 0))
    # the columns of a layout all move alike: the commonest shift goes first
    common_shifts = [s for s, _ in Counter(r[5] for r in split if r[5]).most_common(2)]
    for y, one, two, head, end, own in split:
        for first in common_shifts + [own]:
            shift = 3 * first
            if first and one[3 * head:3 * end] == two[3 * head + shift:3 * end + shift]:
                low = head - _common(one[:3 * head], two[shift:3 * head + shift], True)
                high = end + _common(one[3 * end:], two[3 * end + shift:row_a + shift])
                found[y] = ((low, head, first), (end, high, total - first))
                break
    columns = {}
    for count in (1, 2):
        rows = [r for r in found if r is not None and len(r) == count]
        columns[count] = [_preferred([(r[i][0], r[i][1]) for r in rows], wn)
                          for i in range(count)]
    # a row the shared column does not fit is cut as far right as it can be, so
    # the end of a clipped text comes out alike on all of its pixel rows
    bands: List[Tuple[int, int, Cuts]] = []
    for y, row in enumerate(found):
        cuts = None if row is None else tuple(
            (column if low <= column <= high else high, grows)
            for column, (low, high, grows) in zip(columns[len(row)], row))
        if bands and bands[-1][2] == cuts:
            top, h, _ = bands[-1]
            bands[-1] = (top, h + 1, cuts)
        else:
            bands.append((y, 1, cuts))
    return bands


# ----------------------------------------------------------------------
# GDI surfaces

class _Surface:
    """A 32 bit top-down bitmap with its own device context."""

    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), width, -height, 1, 32)
        self._bits = ctypes.c_void_p()
        self.dc = _gdi.CreateCompatibleDC(None)
        self._bitmap = _gdi.CreateDIBSection(self.dc, ctypes.byref(header), 0,
                                             ctypes.byref(self._bits), None, 0)
        if not (self.dc and self._bitmap):
            self.close()
            raise OSError("cannot create the bitmap of the transition")
        self._old = _gdi.SelectObject(self.dc, self._bitmap)

    def image(self) -> Image.Image:
        _gdi.GdiFlush()
        raw = ctypes.string_at(self._bits, self.width * self.height * 4)
        return Image.frombuffer("RGB", (self.width, self.height), raw, "raw", "BGRX", 0, 1)

    def close(self) -> None:
        if getattr(self, "_old", None):
            _gdi.SelectObject(self.dc, self._old)
            self._old = None
        if self._bitmap:
            _gdi.DeleteObject(self._bitmap)
            self._bitmap = None
        if self.dc:
            _gdi.DeleteDC(self.dc)
            self.dc = None


def _photograph(hwnd: int, width: int, height: int) -> _Surface:
    """The client area of a window, also when another window covers it: its own
    DWM surface, read without clipping the children out. Some ten times faster
    than PrintWindow."""
    shot = _Surface(width, height)
    _dwm.DwmFlush()                       # what was just painted is composed
    source = _user.GetDCEx(hwnd, None, 0x2)               # DCX_CACHE, no clipping
    done = source and _gdi.BitBlt(shot.dc, 0, 0, width, height, source, 0, 0, _SRCCOPY)
    if source:
        _user.ReleaseDC(hwnd, source)
    if not done:
        shot.close()
        raise OSError("cannot photograph the window")
    return shot


class _Pane:
    """One pane, known at its narrowest and at its widest."""

    def __init__(self, narrow: _Surface, narrow_x: int, narrow_width: int,
                 wide: _Surface, wide_x: int, wide_width: int):
        self.narrow, self.wide = narrow, wide
        self.nx, self.wx = narrow_x, wide_x
        self.wn, self.wd = narrow_width, wide_width
        h = narrow.height
        self.bands = seams(narrow.image().crop((narrow_x, 0, narrow_x + narrow_width, h)),
                           wide.image().crop((wide_x, 0, wide_x + wide_width, h)))

    def draw(self, target: _Surface, x: int, width: int) -> None:
        extra, total = width - self.wn, self.wd - self.wn
        fade = _BLENDFUNCTION(0, 0, round(255 * (1 - extra / total)), 0)
        narrow, wide, out = self.narrow.dc, self.wide.dc, target.dc
        for y, h, cuts in self.bands:
            if cuts is None:
                _gdi.BitBlt(out, x, y, width, h, wide, self.wx, y, _SRCCOPY)
                _msimg.AlphaBlend(out, x, y, self.wn, h, narrow, self.nx, y, self.wn, h, fade)
                continue
            done = put = grown = shown = 0   # narrow used, frame filled, wide gaps, frame gaps
            for k, grows in cuts:
                _gdi.BitBlt(out, x + put, y, k - done, h, narrow, self.nx + done, y, _SRCCOPY)
                put += k - done
                gap = round(extra * (grown + grows) / total) - shown
                _gdi.BitBlt(out, x + put, y, gap, h, wide, self.wx + k + grown, y, _SRCCOPY)
                put, shown, grown, done = put + gap, shown + gap, grown + grows, k
            _gdi.BitBlt(out, x + put, y, self.wn - done, h, narrow, self.nx + done, y, _SRCCOPY)


class _Cover:
    """A borderless window over the client area of `owner`, showing bitmaps."""

    def __init__(self, owner: int, width: int, height: int, radius: int):
        origin = wt.POINT(0, 0)
        _user.ClientToScreen(owner, ctypes.byref(origin))
        self._size = wt.SIZE(width, height)
        # LAYERED, TOOLWINDOW, NOACTIVATE, TRANSPARENT (the mouse stays "over" the
        # button that was clicked: no hover change between the photographs); WS_POPUP
        self.hwnd = _user.CreateWindowExW(0x00080000 | 0x80 | 0x08000000 | 0x20, "Static", None,
                                          0x80000000, origin.x, origin.y, width, height,
                                          owner, None, None, None)
        if not self.hwnd:
            raise OSError("cannot create the transition window")
        if radius:                        # like the window: rounded at the bottom only
            _user.SetWindowRgn(self.hwnd, _gdi.CreateRoundRectRgn(
                0, -2 * radius, width + 1, height + 1, 2 * radius, 2 * radius), False)

    def present(self, surface: _Surface) -> None:
        source = wt.POINT(0, 0)
        blend = _BLENDFUNCTION(0, 0, 255, 0)
        if not _user.UpdateLayeredWindow(self.hwnd, None, None, ctypes.byref(self._size),
                                         surface.dc, ctypes.byref(source), 0,
                                         ctypes.byref(blend), 2):         # ULW_ALPHA
            raise OSError("UpdateLayeredWindow failed")

    def show(self) -> None:
        _user.ShowWindow(self.hwnd, 4)                      # SW_SHOWNOACTIVATE

    def close(self) -> None:
        _user.DestroyWindow(self.hwnd)


# ----------------------------------------------------------------------

def _animations_on() -> bool:
    """Windows "Effetti di animazione" (SPI_GETCLIENTAREAANIMATION)."""
    on = wt.BOOL(True)
    _user.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return bool(on.value)


@contextlib.contextmanager
def _painting_held(win):
    """Nothing of `win` reaches the screen inside the block; then all of it is
    repainted at once."""
    hwnd = win.winfo_id()
    _user.SendMessageW(hwnd, _WM_SETREDRAW, 0, 0)
    try:
        yield
    finally:
        _user.SendMessageW(hwnd, _WM_SETREDRAW, 1, 0)
        _user.RedrawWindow(hwnd, None, None, _RDW_REPAINT_ALL)


def _animate(top, apply: Callable[[], None], start: int, end: int, radius: int) -> None:
    hwnd = int(top.wm_frame(), 16)
    rect = wt.RECT()
    _user.GetClientRect(hwnd, ctypes.byref(rect))
    width, height = rect.right, rect.bottom
    opened = []
    try:
        before = _photograph(hwnd, width, height)
        opened.append(before)
        cover = _Cover(hwnd, width, height, 0 if top.state() == "zoomed" else radius)
        opened.append(cover)
        cover.present(before)
        cover.show()
        _dwm.DwmFlush()                   # the cover is on screen before anything moves
        with _painting_held(top):         # one repaint instead of one per widget
            apply()
            top.update_idletasks()
        top.update()                      # the real widgets have painted, unseen
        after = _photograph(hwnd, width, height)
        opened.append(after)
        frame = _Surface(width, height)
        opened.append(frame)

        # which photograph shows the panes' narrow state, which their wide one
        narrow, wide = min(start, end), max(start, end)
        slim, broad = (after, before) if end < start else (before, after)
        nav = _Pane(slim, 0, narrow, broad, 0, wide)
        content = _Pane(broad, wide, width - wide, slim, narrow, width - narrow)

        began = time.perf_counter()
        while True:
            t = min(1.0, (time.perf_counter() - began) / DURATION)
            if t >= 1.0:
                break
            split = round(start + (end - start) * (1 - (1 - t) ** 3))      # ease out
            nav.draw(frame, 0, split)
            content.draw(frame, split, width - split)
            cover.present(frame)
            _dwm.DwmFlush()               # one frame per screen refresh
        cover.present(after)
        _dwm.DwmFlush()
    finally:
        for thing in reversed(opened):
            thing.close()


def slide_panes(top, apply: Callable[[], None], start: int, end: int, radius: int = 0) -> None:
    """Call `apply` (which moves the split between the left and the right pane of
    the Toplevel `top` from `start` to `end` pixels) with a smooth animation.
    Without one (hidden window, animations off in Windows, any failure) the
    change is made in one go."""
    applied = []

    def once() -> None:
        if not applied:
            applied.append(True)
            apply()

    try:
        if top.winfo_viewable() and start != end and _animations_on():
            _animate(top, once, start, end, radius)
    except Exception as e:
        logging.warning(f"Pane animation failed: {e}", exc_info=True)
    if not applied:
        with _painting_held(top):
            once()
            top.update_idletasks()
