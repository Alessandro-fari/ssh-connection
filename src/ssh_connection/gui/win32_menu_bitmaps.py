"""
Native colored bitmaps for Win32 menu items.

Windows draws menu text (and emoji) monochrome, so status glyphs like a
green dot cannot be rendered via text. Menus do support a real per-item
bitmap (MENUITEMINFO.hbmpItem) with alpha — pystray does not expose it,
so this module decorates the HMENU that pystray builds.

Visual language:
  TEST  → circles:  cold-white outline (idle) / solid green (connected)
  PROD  → squares:  warm-amber outline (idle) / solid green (connected)
  Init  → grey ring (off) / amber ring (running) / amber "!" (partial) /
          green check (active)
  group → rounded swatch of the group's colour ("group:#rrggbb")
  other entries → grey Windows glyph ("icon:<name>"), the same as in the windows

Only the icon carries colour: the menu text stays the system one, so it is
readable whatever the colour chosen.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import os

from PIL import Image, ImageDraw, ImageFont

from .widgets import GLYPHS

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

# 64-bit handles get truncated with the default c_int restype
gdi32.CreateDIBSection.restype = wt.HBITMAP
user32.GetSubMenu.restype = wt.HMENU
user32.CreatePopupMenu.restype = wt.HMENU

MIIM_BITMAP = 0x00000080
BI_RGB = 0
SM_CXMENUCHECK = 71

GREEN = (46, 160, 67, 255)          # connected (both environments)
GREEN_EDGE = (24, 110, 44, 255)
TEST_WHITE = (245, 246, 250, 255)   # cold white for TEST
TEST_EDGE = (150, 155, 165, 255)
PROD_WHITE = (255, 244, 214, 255)   # warm white for PROD
PROD_EDGE = (227, 179, 65, 255)     # amber edge: production = caution
AMBER = (245, 166, 35, 255)         # Init running / incomplete
AMBER_EDGE = (150, 95, 0, 255)
OFF_EDGE = (138, 138, 138, 255)     # Init not open
WHITE = (255, 255, 255, 255)
ICON_GREY = (110, 110, 110, 255)    # readable on a light and on a dark menu

# glyphs only the menu uses; the others are widgets.GLYPHS
MENU_GLYPHS = {"history": "\ue81c", "file": "\ue8a5", "power": "\ue7e8"}
ICON_FONT_FILES = ("SegoeIcons.ttf", "segmdl2.ttf")     # Windows 11, Windows 10


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class _MENUITEMINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT), ("fMask", wt.UINT), ("fType", wt.UINT),
        ("fState", wt.UINT), ("wID", wt.UINT), ("hSubMenu", wt.HMENU),
        ("hbmpChecked", wt.HBITMAP), ("hbmpUnchecked", wt.HBITMAP),
        ("dwItemData", ctypes.c_void_p), ("dwTypeData", wt.LPWSTR),
        ("cch", wt.UINT), ("hbmpItem", wt.HBITMAP),
    ]


class MenuBitmaps:
    """Cache of HBITMAPs keyed by status, plus HMENU decoration."""

    def __init__(self):
        self._bitmaps = {}
        self._size = max(16, user32.GetSystemMetrics(SM_CXMENUCHECK))

    # ------------------------------------------------------------------
    # Bitmap generation

    def _draw(self, key: str) -> Image.Image:
        s = self._size
        scale = 4  # draw oversampled, downscale for smooth edges
        big = s * scale
        img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        m = big // 6  # margin
        box = [m, m, big - m, big - m]
        w = max(scale, big // 10)

        if key.startswith("icon:"):
            name = key[5:]
            char = MENU_GLYPHS.get(name) or GLYPHS[name][0]
            d.text((big / 2, big / 2), char, font=self._icon_font(int(big * 0.85)),
                   fill=ICON_GREY, anchor="mm")
        elif key == "test_idle":
            d.ellipse(box, fill=TEST_WHITE, outline=TEST_EDGE, width=w)
        elif key == "test_active":
            d.ellipse(box, fill=GREEN, outline=GREEN_EDGE, width=w)
        elif key == "prod_idle":
            d.rectangle(box, fill=PROD_WHITE, outline=PROD_EDGE, width=w)
        elif key == "prod_active":
            d.rectangle(box, fill=GREEN, outline=GREEN_EDGE, width=w)
        elif key == "init_off":
            d.ellipse(box, outline=OFF_EDGE, width=w)
        elif key == "init_running":
            d.ellipse(box, outline=AMBER, width=w * 2)
        elif key == "init_partial":
            d.ellipse(box, fill=AMBER, outline=AMBER_EDGE, width=w)
            mid = big // 2
            d.line([(mid, big * 0.30), (mid, big * 0.55)], fill=(40, 30, 0, 255), width=w)
            d.line([(mid, big * 0.66), (mid, big * 0.73)], fill=(40, 30, 0, 255), width=w)
        elif key == "init_active":
            d.ellipse([m // 2, m // 2, big - m // 2, big - m // 2], fill=GREEN,
                      outline=GREEN_EDGE, width=w)
            d.line([(big * 0.28, big * 0.52), (big * 0.44, big * 0.67),
                    (big * 0.72, big * 0.36)], fill=WHITE, width=w + scale, joint="curve")
        elif key.startswith("group:#"):
            rgb = tuple(int(key[7 + i:9 + i], 16) for i in (0, 2, 4))
            # a darker edge keeps light colours visible on a light menu
            d.rounded_rectangle(box, radius=big // 8, fill=rgb + (255,),
                                outline=tuple(c * 3 // 5 for c in rgb) + (255,), width=w)

        return img.resize((s, s), Image.LANCZOS)

    @staticmethod
    def _icon_font(size: int) -> ImageFont.FreeTypeFont:
        """Raises OSError without an icon font: that entry stays text only."""
        fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        paths = [os.path.join(fonts, name) for name in ICON_FONT_FILES]
        return ImageFont.truetype(next((p for p in paths if os.path.exists(p)), paths[0]),
                                  size)

    def _to_hbitmap(self, img: Image.Image):
        """Create a 32-bit premultiplied-alpha DIB section from a PIL image."""
        w, h = img.size
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0,
                                     ctypes.byref(bits), None, 0)
        if not hbm or not bits:
            return None

        # Menu bitmaps require premultiplied BGRA
        rgba = img.tobytes()
        buf = bytearray(w * h * 4)
        for i in range(w * h):
            r, g, b, a = rgba[i * 4:i * 4 + 4]
            buf[i * 4:i * 4 + 4] = bytes((b * a // 255, g * a // 255, r * a // 255, a))
        ctypes.memmove(bits, bytes(buf), len(buf))
        return hbm

    def get(self, key: str):
        if key not in self._bitmaps:
            try:
                self._bitmaps[key] = self._to_hbitmap(self._draw(key))
            except Exception as e:
                logging.warning(f"Menu bitmap creation failed for {key}: {e}")
                self._bitmaps[key] = None
        return self._bitmaps[key]

    # ------------------------------------------------------------------
    # HMENU decoration

    def _set_item_bitmap(self, hmenu, position: int, key: str) -> None:
        hbm = self.get(key)
        if not hbm:
            return
        mii = _MENUITEMINFO()
        mii.cbSize = ctypes.sizeof(_MENUITEMINFO)
        mii.fMask = MIIM_BITMAP
        mii.hbmpItem = hbm
        user32.SetMenuItemInfoW(hmenu, position, True, ctypes.byref(mii))

    def apply_plan(self, hmenu, plan) -> None:
        """
        Decorate `hmenu` according to `plan`: a list of
        (top_index, key_or_None, child_keys_or_None); child keys apply to
        the submenu at that position (None entries are skipped). A child
        may itself be a `(key_or_None, grandchild_keys)` tuple: a nested
        submenu (the groups menu), decorated the same way.
        """
        for top_index, key, children in plan:
            if key:
                self._set_item_bitmap(hmenu, top_index, key)
            if children:
                sub = user32.GetSubMenu(hmenu, top_index)
                if sub:
                    self.apply_plan(sub, [(i, *(c if isinstance(c, tuple) else (c, None)))
                                          for i, c in enumerate(children)])
