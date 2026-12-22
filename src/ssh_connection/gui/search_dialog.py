"""
Host search popup (tkinter, pre-warmed on a dedicated thread).

Why not the old design: the first version spawned a PowerShell STA process
that ran `Add-Type -AssemblyName System.Windows.Forms`. Starting powershell.exe
plus loading the WinForms/Drawing assemblies costs ~1.5-3 s on every press of
the hotkey — unusable for a "type to jump to a host" popup — and the dialog's
owner-drawn ListBox broke as soon as PowerShell unwrapped the hashtable rows
differently than expected.

New design: one hidden Tk root is built ONCE at application start on its own
thread, running its own `mainloop`. Opening the popup is just `deiconify()` +
`SetForegroundWindow()`, i.e. instantaneous (no process spawn, no assembly
load, no widget construction). Closing only hides it again, so every
subsequent open is just as fast.

Threading contract:
- Everything that touches Tk happens on the popup thread. Other threads
  (tray menu callbacks, the Win32 hotkey thread) never call Tk directly:
  they push a request on a `queue.Queue`, which the Tk thread drains from a
  50 ms `after()` poll. Tcl is not thread-safe, and this keeps every Tcl call
  on the thread that created the interpreter.
- The chosen host is delivered through the `on_select` callback, invoked on
  the popup thread; the caller offloads the (blocking) SSH launch itself.
- `run_on_ui(fn)` runs any callable on this same Tk thread. The settings
  dialog uses it to live as a Toplevel of this root: ONE Tcl interpreter,
  ONE thread, instead of a second Tk() in another thread.

Favorites / recents (AppSettings): with an empty filter the list starts with
a "Preferiti" and a "Recenti" section; while filtering, favorites sort first
inside each environment. Ctrl+D toggles the selected host as favorite.
Ctrl+F opens the "Cerca file" window on the selected host (`on_file_search`).

Groups (AppSettings 'host_groups'): a free-form axis next to TEST/PROD. When
groups exist a combo "Tutti i gruppi" narrows the list to one group (Ctrl+G
cycles it) and the typed text also matches group names, ranked below host
names. The last group chosen explicitly is remembered (AppSettings
'search_group', shared with "Cerca file") and restored at the next open while
it still exists; like the environment, it is saved only on a deliberate
change plus a confirmed host.

Foreground: a process that is not in the foreground cannot normally raise a
window. Windows grants foreground rights to the process that received a
WM_HOTKEY, so the hotkey path works directly; for the tray-menu path we also
use the AttachThreadInput trick before SetForegroundWindow.
"""

import ctypes
import logging
import queue
import threading
from typing import Callable, List, Mapping, Optional, Sequence, Tuple

from ..config.app_settings import AppSettings
from . import theme
from .theme import px

_ENVS = ("Tutti", "TEST", "PROD")

_STAR = "★"

ALL_GROUPS = "Tutti i gruppi"


def load_prefs_env() -> str:
    """Return the saved environment filter ('Tutti'/'TEST'/'PROD'), default 'Tutti'."""
    return AppSettings.get("search_env")


def save_prefs_env(env: str) -> None:
    # Merged into the shared prefs file: the old version rewrote the whole
    # file with only this key.
    AppSettings.update(search_env=env)


def _force_foreground(hwnd: int) -> None:
    """Raise `hwnd` above everything and give it the keyboard focus.

    SetForegroundWindow alone is refused when our process does not own the
    foreground; attaching our input queue to the current foreground thread
    lifts that restriction for the duration of the call.
    """
    try:
        u32 = ctypes.windll.user32
        fg = u32.GetForegroundWindow()
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(u32.AttachThreadInput(fg_tid, cur_tid, True))
        u32.ShowWindow(hwnd, 9)          # SW_RESTORE
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        u32.SetActiveWindow(hwnd)
        if attached:
            u32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception as e:
        logging.debug(f"Foreground forcing failed: {e}")


def _rank(host: str, needle: str) -> int:
    """Lower is better: exact < prefix < word-boundary < plain substring."""
    h = host.lower()
    if h == needle:
        return 0
    if h.startswith(needle):
        return 1
    for sep in ("_", "-", "."):
        if (sep + needle) in h:
            return 2
    return 3


def _match_rank(host: str, needle: str, groups: Sequence[str] = ()) -> Optional[int]:
    """Rank of `host` for `needle` (see _rank), or None when it does not
    match. A match on the name of one of the host's groups ranks below every
    match on the host name."""
    if needle in host.lower():
        return _rank(host, needle)
    if any(needle in g.lower() for g in groups):
        return 4
    return None


def group_label(groups: Sequence[str]) -> str:
    """Secondary text of a host row: its first group, '+n' for the others."""
    if not groups:
        return ""
    return groups[0] if len(groups) == 1 else f"{groups[0]} +{len(groups) - 1}"


# --- host list shared with the "Cerca file" window -----------------------

def build_host_rows(envs: Sequence[Tuple[str, List[str]]], favorites: Sequence[str],
                    recents: Sequence[str], needle: str, sel_env: str,
                    groups: Optional[Mapping[str, Sequence[str]]] = None,
                    sel_group: str = "") -> List[dict]:
    """Rows of a host list: {'type': 'sep', 'label'} separators and
    {'type': 'host', 'env', 'host', 'tagged', 'groups'} hosts.

    With an empty filter the list starts with "★ Preferiti" (user order) and
    "Recenti" (not already pinned), then one section per environment; while
    filtering, only the environment sections remain, best match first
    (favorites before the others). `sel_env` 'TEST'/'PROD' narrows it.

    `groups` ({group: [host]}) adds the group axis: `sel_group` (a group
    name; '' or ALL_GROUPS = no narrowing) keeps only that group's hosts, and
    the typed text also matches group names. Without `groups` nothing
    changes."""
    needle = (needle or "").strip().lower()
    sel_env = sel_env or "Tutti"
    favs = set(favorites)
    env_of = {h: name for name, hosts in envs for h in hosts}
    groups = groups or {}
    groups_of: dict = {}
    for g, members in groups.items():
        for h in members:
            groups_of.setdefault(h, []).append(g)
    in_group = None
    if sel_group and sel_group != ALL_GROUPS:
        in_group = set(groups.get(sel_group, ()))

    def visible(h):
        return (h in env_of and (sel_env == "Tutti" or env_of[h] == sel_env)
                and (in_group is None or h in in_group))

    rows: List[dict] = []

    def section(label, hosts, tagged):
        if hosts:
            rows.append({"type": "sep", "label": label, "host": None})
            rows.extend({"type": "host", "env": env_of[h], "host": h,
                         "tagged": tagged, "groups": groups_of.get(h, [])}
                        for h in hosts)

    if not needle:
        section(_STAR + " Preferiti", [h for h in favorites if visible(h)], True)
        section("Recenti", [h for h in recents if visible(h) and h not in favs], True)

    for name, hosts in envs:
        if sel_env != "Tutti" and sel_env != name:
            continue
        hosts = [h for h in hosts if visible(h)]
        if needle:
            ranked = [(h, _match_rank(h, needle, groups_of.get(h, ()))) for h in hosts]
            matching = [h for h, r in sorted(
                (x for x in ranked if x[1] is not None),
                key=lambda x: (x[0] not in favs, x[1], x[0].lower()))]
        else:
            matching = hosts
        section(name, matching, False)
    return rows


def fill_host_listbox(listbox, rows: List[dict], favorites: Sequence[str],
                      active: Sequence[str] = ()) -> None:
    """Show `rows` in a widgets.ListView: separators as small section
    titles, each host with its status icon (TEST circle / PROD square, green
    when connected), favorites starred, quick-access rows with the env; the
    other rows show the host's group (rows built with `groups`) in the detail
    column, when the list has one."""
    from .widgets import status_image
    favs, active = set(favorites), set(active)
    listbox.delete(0, "end")
    for r in rows:
        if r["type"] == "sep":
            listbox.insert("end", "  " + r["label"].upper(), tags=("sep",))
        else:
            mark = _STAR + "  " if r["host"] in favs else ""
            listbox.insert("end", "  " + mark + r["host"],
                           image=status_image(r["env"], r["host"] in active),
                           detail=(r["env"] if r["tagged"]
                                   else group_label(r.get("groups", ()))))


def next_host_row(rows: List[dict], start: int, step: int) -> int:
    """First host row from `start`+step in direction `step` (-1 if none)."""
    i = start + step
    while 0 <= i < len(rows):
        if rows[i]["type"] == "host":
            return i
        i += step
    return -1


class SearchPopup:
    """Pre-warmed host search popup.

    Usage:
        popup = SearchPopup(host_provider=..., on_select=...)
        popup.start()                 # once, at application start
        popup.show(initial_env=None)  # from any thread, instantaneous
        popup.stop()                  # on quit

    `host_provider` is called (on the popup thread) every time the popup is
    shown, so a `~/.ssh/config` edited while the app runs is picked up without
    restarting.
    """

    def __init__(self,
                 host_provider: Callable[[], Sequence[Tuple[str, List[str]]]],
                 on_select: Callable[[str], None],
                 on_file_search: Optional[Callable[[str], None]] = None,
                 status_provider: Optional[Callable[[], Sequence[str]]] = None):
        self._host_provider = host_provider
        self._status_provider = status_provider
        self._on_select = on_select
        self._on_file_search = on_file_search
        self._requests: "queue.Queue[tuple]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._root = None
        self._envs: List[Tuple[str, List[str]]] = []
        self._rows: List[dict] = []   # [{'type':'sep'|'host', 'env':..., 'host':...}]
        self._initial_env = "Tutti"
        self._env_touched = False
        self._favs: List[str] = []
        self._recents: List[str] = []
        self._active: set = set()
        self._groups: dict = {}       # {group: [host]}, read at every show()
        self._group_touched = False
        self._had_focus = False

    # ------------------------------------------------------------------
    # Public API (callable from any thread)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="SearchPopup")
        self._thread.start()
        # Wait so the first show() after startup is already warm; never block
        # the tray forever if Tk fails to initialise.
        self._ready.wait(timeout=5.0)

    def show(self, initial_env: Optional[str] = None) -> None:
        """Ask the popup thread to display the window. Returns immediately."""
        if not (self._thread and self._thread.is_alive()):
            logging.warning("Search popup not running; starting it now")
            self.start()
        self._requests.put(("show", initial_env))

    def run_on_ui(self, fn: Callable[[], None]) -> None:
        """Run `fn` on the Tk thread (asynchronously). Returns immediately."""
        if not (self._thread and self._thread.is_alive()):
            self.start()
        self._requests.put(("call", fn))

    def active_hosts(self) -> set:
        """Hosts connected right now (status icons of the host lists)."""
        try:
            return set(self._status_provider()) if self._status_provider else set()
        except Exception as e:
            logging.debug(f"Status provider failed: {e}")
            return set()

    @property
    def root(self):
        """The Tk root — only to be used from inside run_on_ui callbacks."""
        return self._root

    def stop(self) -> None:
        if self._thread and self._thread.is_alive():
            self._requests.put(("quit", None))
            self._thread.join(timeout=2.0)
        self._thread = None

    # ------------------------------------------------------------------
    # Popup thread

    def _run(self) -> None:
        try:
            import tkinter as tk
            from tkinter import ttk

            from . import widgets as w

            root = tk.Tk()
            self._root = root
            root.title("SSH Connection Manager - Cerca host")
            theme.init(root, dark=AppSettings.get("dark_theme"))
            theme.translucent(root, theme.POPUP_ALPHA)
            # a launcher (as Ueli): no title bar, fixed in place, Esc or a click
            # elsewhere dismisses it
            root.overrideredirect(True)
            root.resizable(False, False)
            root.attributes("-topmost", True)
            root.withdraw()                      # stay hidden until show()
            # Closing the window only hides it: the interpreter must survive
            # so the next open stays instantaneous.
            root.protocol("WM_DELETE_WINDOW", self._hide)

            edge = theme.style(tk.Frame(root, padx=1, pady=1), "btn_border")
            edge.pack(fill="both", expand=True)
            body = theme.style(tk.Frame(edge, padx=px(16), pady=px(14)), "window")
            body.pack(fill="both", expand=True)

            # --- search field + environment ------------------------------
            row = theme.style(tk.Frame(body), "window")
            row.pack(fill="x")
            self._var_filter = tk.StringVar()
            search = w.SearchEntry(row, self._var_filter, "Cerca un host...", size=16)
            search.pack(side="left", fill="x", expand=True)
            entry = search.entry
            self._entry = entry
            self._var_env = tk.StringVar(value="Tutti")
            self._segmented = w.Segmented(row, _ENVS, self._var_env,
                                          command=self._on_env_changed)
            self._segmented.pack(side="left", padx=(px(10), 0), fill="y")

            # --- group filter, inside the search bar (only with groups) ---
            self._group_row = theme.style(tk.Frame(search), "field_icon", "field")
            theme.style(tk.Frame(self._group_row, width=1), "divider").pack(
                side="left", fill="y", pady=px(4), padx=(0, px(6)))
            self._var_group = tk.StringVar(value=ALL_GROUPS)
            self._group_combo = theme.style(
                ttk.Combobox(self._group_row, textvariable=self._var_group, width=15,
                             state="readonly", style="Bare.TCombobox",
                             font=theme.font(10)), "combo")
            self._group_combo.pack(side="left")
            self._group_combo.bind("<<ComboboxSelected>>", lambda e: self._on_group_changed())

            # --- results -------------------------------------------------
            listbox = w.ListView(body, height=12, detail_width=90)
            listbox.pack(fill="both", expand=True, pady=(px(12), 0))
            self._list = listbox

            # --- note shown only when nothing matches ----------------------
            self._var_status = tk.StringVar(value="")
            self._status_label = w.label(body, role="label", size=9, weight="semibold",
                                         anchor="w", textvariable=self._var_status)

            # --- bindings ----------------------------------------------
            # Typing filters live; arrows/Enter/Esc work from the entry so the
            # user never has to leave the keyboard or click the list.
            self._var_filter.trace_add("write", lambda *_: self._refresh())
            for wd in (root, entry, listbox):
                wd.bind("<Escape>", lambda e: self._hide())
                wd.bind("<Return>", lambda e: self._confirm())
                wd.bind("<Down>", lambda e: self._move(1))
                wd.bind("<Up>", lambda e: self._move(-1))
                wd.bind("<Next>", lambda e: self._move(10))
                wd.bind("<Prior>", lambda e: self._move(-10))
                wd.bind("<Control-d>", lambda e: self._toggle_favorite())
                wd.bind("<Control-D>", lambda e: self._toggle_favorite())
                wd.bind("<Control-f>", lambda e: self._file_search())
                wd.bind("<Control-F>", lambda e: self._file_search())
                wd.bind("<Control-g>", lambda e: self._cycle_group())
                wd.bind("<Control-G>", lambda e: self._cycle_group())
            listbox.bind("<Double-Button-1>", lambda e: self._confirm())
            listbox.bind("<<ListboxSelect>>", self._on_click_select)
            root.bind("<FocusIn>", lambda e: setattr(self, "_had_focus", True), add="+")
            root.bind("<FocusOut>", lambda e: root.after(120, self._dismiss_if_left), add="+")
            # Row images (status, file icons) depend on the theme.
            theme.on_change(lambda: self._refresh(keep_host=self._current_host()))

            root.update_idletasks()
            self._ready.set()
            root.after(50, self._poll)
            root.mainloop()
            # quit() only leaves the loop. Destroy the root on its own thread so tkinter
            # forgets it as the default root: a stopped popup would otherwise be picked
            # by `tk.StringVar()` (no master) of the next popup, whose Tk lives elsewhere.
            try:
                root.destroy()
            except Exception as e:
                logging.debug(f"Search popup root destroy failed: {e}")
        except Exception as e:
            logging.error(f"Search popup thread failed: {e}", exc_info=True)
            self._ready.set()

    # ------------------------------------------------------------------
    # Request pump (bridges other threads -> Tk thread)

    def _poll(self) -> None:
        try:
            while True:
                try:
                    kind, arg = self._requests.get_nowait()
                except queue.Empty:
                    break
                if kind == "show":
                    self._do_show(arg)
                elif kind == "call":
                    try:
                        arg()
                    except Exception as e:
                        logging.error(f"UI call failed: {e}", exc_info=True)
                elif kind == "quit":
                    self._root.quit()
                    return
        except Exception as e:
            logging.error(f"Search popup poll failed: {e}", exc_info=True)
        self._root.after(50, self._poll)

    # ------------------------------------------------------------------
    # Show / hide

    def _do_show(self, initial_env: Optional[str]) -> None:
        try:
            self._envs = [(n, list(h)) for n, h in (self._host_provider() or [])]
        except Exception as e:
            logging.error(f"Host provider failed: {e}", exc_info=True)
            self._envs = []

        env = initial_env or load_prefs_env()
        if env not in _ENVS:
            env = "Tutti"
        self._initial_env = env
        self._env_touched = False
        self._favs = AppSettings.favorites()
        self._recents = AppSettings.recents()
        self._active = self.active_hosts()
        self._groups = AppSettings.groups()
        self._sync_group_filter()
        self._var_env.set(env)
        self._var_filter.set("")     # also triggers _refresh() via the trace
        self._refresh()

        root = self._root
        self._had_focus = False
        self._center()
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.update_idletasks()
        self._round_corners()
        _force_foreground(self._hwnd())
        self._entry.focus_force()
        self._entry.selection_range(0, "end")

    def _hide(self) -> str:
        try:
            self._root.withdraw()
        except Exception as e:
            logging.debug(f"Hide failed: {e}")
        return "break"

    def _dismiss_if_left(self) -> None:
        """Hide when the focus went to another window (light dismiss). Only after
        the popup really had it: a refused foreground must not hide it at once."""
        root = self._root
        if not self._had_focus or root.state() != "normal":
            return
        try:
            focus = root.focus_get()
        except KeyError:
            return                      # the combobox drop-down list: still ours
        if focus is None or focus.winfo_toplevel() is not root:
            self._hide()

    def _round_corners(self) -> None:
        """Rounded corners like Windows 11 flyouts (ignored on Windows 10)."""
        try:
            value = ctypes.c_int(2)     # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                self._hwnd(), 33, ctypes.byref(value), ctypes.sizeof(value))
        except Exception as e:
            logging.debug(f"Rounded corners failed: {e}")

    def _hwnd(self) -> int:
        """Top-level window handle (winfo_id returns the Tk child window)."""
        try:
            return int(self._root.wm_frame(), 16)
        except Exception:
            return self._root.winfo_id()

    def _center(self) -> None:
        root = self._root
        w, h = px(700), px(560)
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = (sw - w) // 2
        y = max(60, (sh - h) // 3)   # slightly above centre, launcher style
        root.geometry(f"{w}x{h}+{x}+{y}")

    # ------------------------------------------------------------------
    # List content

    def _refresh(self, keep_host: Optional[str] = None) -> None:
        rows = build_host_rows(self._envs, self._favs, self._recents,
                               self._var_filter.get(), self._var_env.get(),
                               self._groups, self._var_group.get())
        self._rows = rows
        fill_host_listbox(self._list, rows, self._favs, self._active)

        n_hosts = len({r["host"] for r in rows if r["type"] == "host"})
        self._var_status.set("" if n_hosts else "Nessun host trovato")
        if n_hosts:
            self._status_label.pack_forget()
        else:
            self._status_label.pack(side="bottom", fill="x", pady=(px(8), 0),
                                    before=self._list)
        target = -1
        if keep_host:
            target = next((i for i, r in enumerate(rows)
                           if r["type"] == "host" and r["host"] == keep_host), -1)
        self._select(target if target >= 0 else self._next_host(-1, 1))

    def _toggle_favorite(self) -> str:
        idx = self._current()
        if not (0 <= idx < len(self._rows)) or self._rows[idx]["type"] != "host":
            return "break"
        host = self._rows[idx]["host"]
        AppSettings.toggle_favorite(host)
        self._favs = AppSettings.favorites()
        self._refresh(keep_host=host)
        return "break"

    def _file_search(self) -> str:
        """Ctrl+F: open the file search window on the selected host."""
        idx = self._current()
        if (self._on_file_search is None or not (0 <= idx < len(self._rows))
                or self._rows[idx]["type"] != "host"):
            return "break"
        host = self._rows[idx]["host"]
        self._hide()
        try:
            self._on_file_search(host)
        except Exception as e:
            logging.error(f"Search on_file_search failed: {e}", exc_info=True)
        return "break"

    def _next_host(self, start: int, step: int) -> int:
        return next_host_row(self._rows, start, step)

    def _select(self, idx: int) -> None:
        lb = self._list
        lb.selection_clear(0, "end")
        if idx >= 0:
            lb.selection_set(idx)
            lb.activate(idx)
            lb.see(idx)

    def _current(self) -> int:
        sel = self._list.curselection()
        return sel[0] if sel else -1

    def _current_host(self) -> Optional[str]:
        idx = self._current()
        return self._rows[idx]["host"] if 0 <= idx < len(self._rows) else None

    def _move(self, delta: int) -> str:
        """Move the selection by `delta` host rows, skipping separators."""
        if not self._rows:
            return "break"
        cur = self._current()
        step = 1 if delta > 0 else -1
        idx = cur
        for _ in range(abs(delta)):
            nxt = self._next_host(idx, step)
            if nxt < 0:
                break
            idx = nxt
        if idx >= 0 and idx != cur:
            self._select(idx)
        return "break"

    def _on_click_select(self, _event) -> None:
        # A click can land on a separator row: bounce it to the next host.
        idx = self._current()
        if 0 <= idx < len(self._rows) and self._rows[idx]["type"] == "sep":
            self._select(self._next_host(idx, 1))

    def _sync_group_filter(self) -> None:
        """Fill the group combo from the current groups and show it only when
        there are any. The saved choice is restored when that group still exists."""
        names = list(self._groups)
        self._group_combo.configure(values=[ALL_GROUPS] + names)
        saved = AppSettings.get("search_group")
        self._var_group.set(saved if saved in names else ALL_GROUPS)
        self._group_touched = False
        if names:
            if not self._group_row.winfo_manager():
                # before the entry: it gets its width first, the entry takes the rest
                self._group_row.pack(side="right", fill="y", padx=(0, px(6)), pady=px(3),
                                     before=self._entry)
        else:
            self._group_row.pack_forget()

    def _on_group_changed(self) -> None:
        self._group_touched = True
        self._refresh()
        self._entry.focus_set()

    def _cycle_group(self) -> str:
        """Ctrl+G: next group in the filter (after the last, all of them)."""
        if not self._groups:
            return "break"
        choices = [ALL_GROUPS] + list(self._groups)
        cur = self._var_group.get()
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if cur in choices else ALL_GROUPS
        self._var_group.set(nxt)
        self._group_touched = True
        self._refresh()
        return "break"

    def _on_env_changed(self, _event=None) -> None:
        self._env_touched = True
        self._refresh()
        self._entry.focus_set()

    # ------------------------------------------------------------------
    # Confirm

    def _confirm(self) -> str:
        idx = self._current()
        if not (0 <= idx < len(self._rows)) or self._rows[idx]["type"] != "host":
            return "break"
        host = self._rows[idx]["host"]

        # Persist the env only when the user explicitly changed the combo: an
        # env forced by a section submenu must not clobber the hotkey pref.
        if self._env_touched:
            env = self._var_env.get()
            if env in _ENVS and env != self._initial_env:
                save_prefs_env(env)

        if self._group_touched:
            group = self._var_group.get()
            AppSettings.update(search_group="" if group == ALL_GROUPS else group)

        self._hide()
        logging.info("Search selected host: %s", host)
        try:
            self._on_select(host)
        except Exception as e:
            logging.error(f"Search on_select failed: {e}", exc_info=True)
        return "break"


# ----------------------------------------------------------------------
# Manual smoke test:  py -m ssh_connection.gui.search_dialog
if __name__ == "__main__":  # pragma: no cover
    import time

    logging.basicConfig(level=logging.DEBUG)
    theme.enable_dpi_awareness()
    _demo = [("TEST", ["login_test", "stlit1tf01", "stlit1tf02", "app_test"]),
             ("PROD", ["login_prod", "stlit1pf01", "db_prod", "app_prod"])]
    _p = SearchPopup(host_provider=lambda: _demo,
                     on_select=lambda h: print("SELECTED:", h))
    _p.start()
    _p.show()
    while _p._thread and _p._thread.is_alive():
        time.sleep(0.2)
