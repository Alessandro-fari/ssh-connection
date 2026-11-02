"""
Files dropped from Windows Explorer onto a Tk window (native, via ctypes).

Tk has no drag & drop of files and `tkinterdnd2` is not a dependency, so this
uses the old shell mechanism: `DragAcceptFiles` marks a window as a target and
Windows sends it `WM_DROPFILES`, which Tk ignores; the window procedure of each
registered window is therefore subclassed (`SetWindowLongPtrW`) to catch the
message, read the paths (`DragQueryFileW`) and pass the rest on to Tk's own
procedure. The message arrives on the Tk thread *inside* Tk's own event loop, so
the callback must NOT call Tk (not even `after`): tkinter keeps the interpreter's
thread state in a global that a nested Tcl call from a foreign callback leaves
NULL, and the next Tk callback then aborts the whole process. The callback just
hands the paths over (a queue, like `SearchPopup.run_on_ui`) and returns.

Only the dropping *into* the window is supported. Dragging files out to
Explorer would need an OLE data object with virtual files (`IDataObject`,
`CFSTR_FILEDESCRIPTOR` / `FILECONTENTS`, `IDropSource`): too much COM through
ctypes, "Scarica selezione..." covers that need.

Every window registered with `DragAcceptFiles` MUST be subclassed here, or a
drop on it would be swallowed (Tk ignores the message and the HDROP leaks).
"""

import ctypes
import ctypes.wintypes as wt
import logging
from typing import Callable, Dict, List, Optional, Tuple

WM_DROPFILES = 0x0233
WM_COPYGLOBALDATA = 0x0049
GWLP_WNDPROC = -4
MSGFLT_ALLOW = 1

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
user32.CallWindowProcW.restype = ctypes.c_ssize_t
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.ChangeWindowMessageFilterEx.argtypes = [wt.HWND, wt.UINT, wt.DWORD, ctypes.c_void_p]
shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
shell32.DragQueryFileW.restype = wt.UINT
shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wt.UINT, wt.LPWSTR, wt.UINT]
shell32.DragFinish.argtypes = [ctypes.c_void_p]


def dropped_paths(hdrop) -> List[str]:
    """Paths carried by a WM_DROPFILES handle (the handle is released)."""
    try:
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths = []
        for i in range(count):
            n = shell32.DragQueryFileW(hdrop, i, None, 0)
            buf = ctypes.create_unicode_buffer(n + 1)
            shell32.DragQueryFileW(hdrop, i, buf, n + 1)
            paths.append(buf.value)
        return paths
    finally:
        shell32.DragFinish(hdrop)


class DropTarget:
    """Makes windows (HWNDs) accept files dropped from Explorer and reports
    them to `on_drop(paths)` on the thread that owns the windows (see the
    module docstring: `on_drop` must not touch Tk)."""

    def __init__(self, on_drop: Callable[[List[str]], None]):
        self._on_drop = on_drop
        self._subclassed: Dict[int, Tuple[int, object]] = {}   # hwnd -> (old proc, callback)

    def attach(self, hwnd: int) -> bool:
        if not hwnd or hwnd in self._subclassed:
            return bool(hwnd)

        def proc(h, msg, wparam, lparam, hwnd=hwnd):
            if msg == WM_DROPFILES:
                try:
                    paths = dropped_paths(wparam)
                    if paths:
                        self._on_drop(paths)
                except Exception as e:
                    logging.error(f"Drop handler failed: {e}", exc_info=True)
                return 0
            return user32.CallWindowProcW(self._subclassed[hwnd][0], h, msg, wparam, lparam)

        callback = WNDPROC(proc)
        old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
        if not old:
            logging.warning(f"Could not subclass window {hwnd:#x} for file drops")
            return False
        self._subclassed[hwnd] = (old, callback)       # keeps the callback alive
        try:
            # an elevated app still accepts drops from a normal Explorer
            for msg in (WM_DROPFILES, WM_COPYGLOBALDATA):
                user32.ChangeWindowMessageFilterEx(hwnd, msg, MSGFLT_ALLOW, None)
        except (AttributeError, OSError):
            pass
        shell32.DragAcceptFiles(hwnd, True)
        return True

    def attach_widget(self, widget, *, frame: bool = False) -> bool:
        """A Tk widget (its own HWND); `frame=True`: the outer window frame
        of a Toplevel as well."""
        ok = self.attach(widget.winfo_id())
        if frame:
            try:
                ok = self.attach(int(widget.wm_frame(), 16)) and ok
            except Exception:
                pass
        return ok


def _selftest_hdrop(paths: List[str]) -> Optional[int]:
    """Build the HGLOBAL a WM_DROPFILES carries (used by the tests)."""
    import struct
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    body = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    data = struct.pack("<IiiII", 20, 0, 0, 0, 1) + body      # pFiles, pt.x, pt.y, fNC, fWide
    h = kernel32.GlobalAlloc(0x0002, len(data))              # GMEM_MOVEABLE
    ptr = kernel32.GlobalLock(h)
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(h)
    return h
