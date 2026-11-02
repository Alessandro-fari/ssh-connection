"""
"Segui file": a remote log followed live (`tail -F`), in a window of its own.

Same Tk thread as the other windows (a Toplevel built through
`SearchPopup.run_on_ui`). The stream runs on a worker thread over a
`RemoteSession` that belongs to this window alone: the stream occupies an SSH
channel for as long as it lasts and the browser's session serializes its
operations with a lock, so sharing it would freeze the file list. Several logs
can be followed at once, one window each.

The worker only puts byte chunks on a queue; the Tk thread drains it every
100 ms into a `LineBuffer` (UTF-8, last 20000 lines kept) and renders the new
lines: highlighted ERROR / WARN / Exception lines (tags in the palette colours,
repainted on theme change), a live text filter, Pausa (the stream keeps being
read and kept, the window stops moving, Riprendi catches up) and automatic
scrolling that switches off when the user scrolls up and back on at the bottom.
Closing the window closes the channel and the connection.
"""

import logging
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from ..ssh.remote_files import (TAIL_LINES, TAIL_MAX_LINES, LineBuffer, RemoteError,
                                RemoteSession, line_level, line_matches)
from . import theme, widgets as w
from .theme import px
from .transfer_dialog import mono_font

DRAIN_MS = 100
# lines inserted per drain: a burst never freezes the UI, the rest follows
MAX_BATCH = 2000


class TailWindow:
    def __init__(self, ui_host, host: str, remote_path: str, env: Optional[str] = None,
                 session_factory: Callable[[str], RemoteSession] = RemoteSession):
        self._ui = ui_host
        self.host, self.path, self.env = host, remote_path, env or ""
        self._session = session_factory(host)
        self._buffer = LineBuffer(TAIL_MAX_LINES)
        self._queue: "queue.Queue[object]" = queue.Queue()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._pending = []                  # lines kept while paused
        self._backlog = []                  # read but not yet rendered (burst)
        self._ended: Optional[str] = None   # end note, shown once the backlog is drawn
        self._filter_job = None
        self._shown = 0                     # lines currently in the Text widget
        self._autoscroll = True
        self._programmatic = False
        self._paused = False
        self._drain_job = None
        self._generation = 0                # discards output of a stopped stream
        self.top = None

    # ------------------------------------------------------------------
    # Public API (any thread)

    def open(self) -> None:
        self._ui.run_on_ui(self._open)

    # ------------------------------------------------------------------
    # Build (Tk thread)

    def _open(self) -> None:
        self._build()
        self._start()

    def _build(self) -> None:
        top = tk.Toplevel(self._ui.root)
        self.top = top
        top.title(f"Segui - {self.host}:{self.path}")
        theme.toplevel(top)
        top.minsize(px(640), px(360))
        top.geometry(f"{px(980)}x{px(620)}")
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda e: self.close())

        body = theme.style(tk.Frame(top, padx=px(14), pady=px(12)), "window")
        body.pack(fill="both", expand=True)
        head = theme.style(tk.Frame(body), "window")
        head.pack(fill="x")
        w.label(head, self.path, "title", size=12, weight="semibold", anchor="w").pack(side="left")
        if self.env:
            theme.style(tk.Label(head, text=f"{self.host}  {self.env}",
                                 font=theme.font(8, "semibold"), padx=px(8), pady=px(1)),
                        "env_prod" if self.env == "PROD" else "env_test").pack(
                            side="left", padx=px(10))

        bar = theme.style(tk.Frame(body), "window")
        bar.pack(fill="x", pady=(px(8), px(6)))
        self._var_filter = tk.StringVar()
        box = w.SearchEntry(bar, self._var_filter, "Filtra le righe (mostra solo quelle che "
                                                   "contengono...)")
        box.pack(side="left", fill="x", expand=True)
        self._var_filter.trace_add("write", lambda *_: self._refilter_soon())
        self.pause_btn = w.Button(bar, "Pausa", self._toggle_pause, width=9)
        self.pause_btn.pack(side="left", padx=(px(8), 0))
        self.clear_btn = w.Button(bar, "Pulisci", self._clear, width=8)
        self.clear_btn.pack(side="left", padx=(px(6), 0))
        self.stop_btn = w.Button(bar, "Ferma", self._stop_or_restart, "danger", width=9)
        self.stop_btn.pack(side="left", padx=(px(6), 0))

        frame = theme.style(tk.Frame(body), "field_frame")
        frame.pack(fill="both", expand=True)
        text = theme.style(tk.Text(frame, wrap="none", font=mono_font(), padx=px(8),
                                   pady=px(6), undo=False), "entry_bare")
        sb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        sbx = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=self._on_yscroll(sb), xscrollcommand=sbx.set,
                       state="disabled")
        sb.pack(side="right", fill="y")
        sbx.pack(side="bottom", fill="x")
        text.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self._text = text
        self._sb = sb
        self._paint_tags()
        theme.on_change(self._paint_tags)
        for seq in ("<MouseWheel>", "<Prior>", "<Up>", "<Home>", "<Button-1>"):
            text.bind(seq, lambda e: top.after_idle(self._check_scroll), add="+")
        sb.bind("<B1-Motion>", lambda e: top.after_idle(self._check_scroll), add="+")

        self._var_status = tk.StringVar()
        self._status_label = theme.style(
            tk.Label(body, textvariable=self._var_status, font=theme.font(9), anchor="w"), "hint")
        self._status_label.pack(fill="x", pady=(px(6), 0))
        top.update_idletasks()

    def _paint_tags(self) -> None:
        p = theme.palette()
        t = self._text
        t.tag_configure("error", foreground=p["error"])
        t.tag_configure("warn", foreground=p["prod"])
        t.tag_configure("info", foreground=p["muted"])

    # ------------------------------------------------------------------
    # Stream (worker thread -> queue -> Tk thread)

    def _start(self) -> None:
        self._stop.clear()
        self._generation += 1
        gen = self._generation
        self._buffer = LineBuffer(TAIL_MAX_LINES)
        self._backlog.clear()
        self._ended = None
        self._clear_text()
        self._status(f"Connessione a {self.host}...")
        self.stop_btn.configure(text="Ferma")
        theme.set_role(self.stop_btn, "danger")

        def work():
            note = ""
            try:
                self._session.connect(lambda s: self._queue.put((gen, "status", s)))
                self._queue.put((gen, "status", f"In ascolto su {self.path}"))
                self._session.follow(self.path, lambda data: self._queue.put((gen, "data", data)),
                                     TAIL_LINES, self._stop.is_set)
                note = "Flusso terminato." if not self._stop.is_set() else "Fermato."
            except RemoteError as e:
                note = str(e)
            except Exception as e:
                logging.error(f"Tail of {self.path} failed: {e}", exc_info=True)
                note = f"Errore: {e}"
            self._queue.put((gen, "end", note))

        self._worker = threading.Thread(target=work, daemon=True, name="Tail")
        self._worker.start()
        self._schedule_drain()

    def _schedule_drain(self, delay: int = DRAIN_MS) -> None:
        if self.top is not None and self._drain_job is None:
            self._drain_job = self.top.after(delay, self._drain)

    def _drain(self) -> None:
        self._drain_job = None
        if self.top is None:
            return
        new: list = []
        try:
            while True:
                gen, kind, payload = self._queue.get_nowait()
                if gen != self._generation:
                    continue
                if kind == "data":
                    new.extend(self._buffer.feed(payload))
                elif kind == "status":
                    self._status(payload)
                else:
                    new.extend(self._buffer.flush())
                    self._ended = payload
        except queue.Empty:
            pass
        if self._paused:
            self._pending.extend(new)
            if new:
                self._status(f"In pausa: {len(self._pending)} nuove righe in attesa")
        else:
            self._backlog.extend(new)
            chunk, self._backlog = self._backlog[:MAX_BATCH], self._backlog[MAX_BATCH:]
            self._append(chunk)
        if self._ended is not None and not self._backlog:
            ended, self._ended = self._ended, None
            self._status(ended, error=ended not in ("Fermato.", "Flusso terminato."))
            self.stop_btn.configure(text="Riavvia")
            theme.set_role(self.stop_btn, "primary")
            return
        self._schedule_drain(0 if self._backlog else DRAIN_MS)

    # ------------------------------------------------------------------
    # Rendering

    def _visible(self, line: str) -> bool:
        return line_matches(line, self._var_filter.get())

    def _append(self, lines) -> None:
        """Insert the lines that pass the filter; trim the widget to the
        buffer size; follow the end when automatic scrolling is on."""
        lines = [l for l in lines if self._visible(l)]
        if not lines:
            return
        t = self._text
        self._programmatic = True
        try:
            t.configure(state="normal")
            for l in lines:
                t.insert("end", l + "\n", line_level(l) or "")
            self._shown += len(lines)
            extra = self._shown - TAIL_MAX_LINES
            if extra > 0:
                t.delete("1.0", f"{extra + 1}.0")
                self._shown -= extra
            t.configure(state="disabled")
            if self._autoscroll:
                t.see("end")
        finally:
            self._programmatic = False

    def _clear_text(self) -> None:
        self._programmatic = True
        try:
            self._text.configure(state="normal")
            self._text.delete("1.0", "end")
            self._text.configure(state="disabled")
        finally:
            self._programmatic = False
        self._shown = 0
        self._pending.clear()

    def _refilter_soon(self) -> None:
        if self.top is None:
            return
        if self._filter_job is not None:
            self.top.after_cancel(self._filter_job)
        self._filter_job = self.top.after(250, self._refilter)

    def _refilter(self) -> None:
        """Filter changed: redraw everything kept in the buffer."""
        self._filter_job = None
        if self.top is None:
            return
        self._clear_text()
        self._backlog.clear()
        self._append(list(self._buffer.lines))

    def _clear(self) -> None:
        """Pulisci: empty the window (and the buffer), keep following."""
        self._buffer.lines.clear()
        self._clear_text()

    # ------------------------------------------------------------------
    # Scrolling

    def _on_yscroll(self, scrollbar):
        def handler(first, last):
            scrollbar.set(first, last)
            if not self._programmatic:
                self._autoscroll = float(last) >= 0.999
        return handler

    def _check_scroll(self) -> None:
        if self.top is None:
            return
        _first, last = self._text.yview()
        self._autoscroll = last >= 0.999

    # ------------------------------------------------------------------
    # Buttons

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self.pause_btn.configure(text="Riprendi" if self._paused else "Pausa")
        if not self._paused:
            pending, self._pending = self._pending, []
            self._status(f"In ascolto su {self.path}")
            self._append(pending)

    def _stop_or_restart(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            self._stop.set()
            self._session.cancel()
            self._status("Fermo...")
        else:
            self._session = type(self._session)(self.host) if self._session.__class__ is \
                RemoteSession else self._session
            self._start()

    def _status(self, text: str, error: bool = False) -> None:
        self._var_status.set(text)
        theme.set_role(self._status_label, "error" if error else "hint")

    def close(self) -> None:
        """Close the window, the channel and the connection."""
        self._stop.set()
        self._generation += 1
        session = self._session
        threading.Thread(target=lambda: (session.cancel(), session.close()),
                         daemon=True).start()
        if self._drain_job is not None and self.top is not None:
            try:
                self.top.after_cancel(self._drain_job)
            except Exception:
                pass
        top, self.top = self.top, None
        if top is not None:
            try:
                top.destroy()
            except tk.TclError:
                pass
