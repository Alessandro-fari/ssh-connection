"""
Dialogs of the file window for writing to a server and for bulk transfers.
All of them are Toplevels of the app's Tk thread, themed like the rest.

- `UploadReview`   — modal: the diff of an edited copy against the file that is
                     on the server now, with the warnings (the file changed on
                     the server since the download, line endings changed...) and
                     the confirmation. On PROD the host name must be typed.
- `ConflictDialog` — modal: files that already exist at the destination
                     (overwrite / skip / rename).
- `HostConfirm`    — modal: typed confirmation of a bulk write on PROD.
- `EditsDialog`    — modal: the edited copies waiting to be uploaded.
- `ProgressWindow` — non-modal: overall and per-file progress of a bulk
                     transfer, Annulla, and the summary of the errors.

Nothing here talks to the network: the callers pass what to show and get the
user's decision back. Each class builds its widgets in `_build()` (so tests can
drive them) and `ask()` / `show()` wrap it with the modal loop.
"""

import shutil
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable, List, Optional, Sequence, Tuple

from ..ssh.remote_files import EditRecord, TransferProgress, TransferResult, confirmation_matches
from . import theme, widgets as w
from .theme import px


def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return str(n)


def mono_font(size: int = 10):
    from tkinter import font as tkfont
    return tkfont.Font(family="Consolas", size=size)


def _place(top, parent) -> None:
    """Centre `top` over `parent` (or the screen), then make it visible: a
    window made by `_window` is fully transparent until it has its place, so
    it never shows up at the default position and jumps."""
    top.update_idletasks()
    if parent is not None and parent.winfo_viewable():
        ref = parent.winfo_toplevel()
        x = ref.winfo_rootx() + (ref.winfo_width() - top.winfo_reqwidth()) // 2
        y = ref.winfo_rooty() + max(0, (ref.winfo_height() - top.winfo_reqheight()) // 3)
    else:
        x = (top.winfo_screenwidth() - top.winfo_reqwidth()) // 2
        y = (top.winfo_screenheight() - top.winfo_reqheight()) // 3
    top.geometry(f"+{max(0, x)}+{max(0, y)}")
    theme.reveal(top)


def _window(parent, title: str, modal: bool = True):
    top = tk.Toplevel(parent)
    theme.hide_until_placed(top)          # transparent until _place() has positioned it
    top.title(title)
    theme.toplevel(top)
    if parent is not None:
        top.transient(parent.winfo_toplevel())
    body = theme.style(tk.Frame(top, padx=px(22), pady=px(18)), "window")
    body.pack(fill="both", expand=True)
    return top, body


def _frame(parent, **kw):
    return theme.style(tk.Frame(parent, **kw), "window")


def _run_modal(top, parent, focus=None) -> None:
    _place(top, parent)
    top.lift()
    top.grab_set()
    if focus is not None:
        focus.focus_set()
    top.wait_window()


def add_host_confirm(body, host: str, on_change: Callable[[], None]) -> tk.StringVar:
    """PROD guard: a field where the host name has to be typed."""
    var = tk.StringVar()
    w.label(body, f"Questo è un host di PRODUZIONE. Per confermare scrivi il suo nome: {host}",
            "error", size=10, anchor="w", justify="left", wraplength=px(560)).pack(
                fill="x", pady=(px(10), px(4)))
    box = w.SearchEntry(body, var, host, icon=False)
    box.pack(fill="x")
    var.trace_add("write", lambda *_: on_change())
    return var


class UploadReview:
    """Diff of an edited copy against the server file, and the go-ahead."""

    def __init__(self, parent, host: str, env: Optional[str], remote_path: str,
                 diff_text: str, added: int, removed: int,
                 warnings: Sequence[str] = (), remote_changed: bool = False,
                 note: str = ""):
        self._parent = parent
        self.host, self.env, self.remote_path = host, env, remote_path
        self.diff_text, self.added, self.removed = diff_text, added, removed
        self.warnings, self.remote_changed, self.note = list(warnings), remote_changed, note
        self.result = False
        self.top = None

    def ask(self) -> bool:
        self._build()
        _run_modal(self.top, self._parent, self.upload_btn)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, "Carica sul server")
        self.top = top
        top.minsize(px(760), px(480))
        w.page_title(body, "Carica le modifiche sul server").pack(fill="x")
        head = _frame(body)
        head.pack(fill="x", pady=(px(2), px(8)))
        w.label(head, f"{self.host}:{self.remote_path}", "hint", size=9, anchor="w").pack(
            side="left")
        if self.env:
            chip = theme.style(tk.Label(head, text=self.env, font=theme.font(8, "semibold"),
                                        padx=px(8), pady=px(1)),
                               "env_prod" if self.env == "PROD" else "env_test")
            chip.pack(side="left", padx=px(10))
        for text in self.warnings:
            w.label(body, "⚠ " + text, "error", size=10, anchor="w", justify="left",
                    wraplength=px(700)).pack(fill="x", pady=(0, px(2)))
        summary = (self.note or f"+{self.added} righe, −{self.removed} righe. "
                   f"Prima di scrivere sul server il file viene copiato in .bak.<data>.")
        w.label(body, summary, "hint", size=9, anchor="w", justify="left",
                wraplength=px(700)).pack(fill="x", pady=(px(2), px(6)))

        frame = theme.style(tk.Frame(body), "field_frame")
        frame.pack(fill="both", expand=True)
        text = theme.style(tk.Text(frame, wrap="none", height=18, width=90, font=mono_font(),
                                   padx=px(8), pady=px(6)), "entry_bare")
        sb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        sbx = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=sb.set, xscrollcommand=sbx.set)
        sb.pack(side="right", fill="y")
        sbx.pack(side="bottom", fill="x")
        text.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self._text = text
        self._paint_diff()
        theme.on_change(self._paint_diff_tags)

        self._var_force = tk.BooleanVar(value=False)
        if self.remote_changed:
            theme.style(tk.Checkbutton(
                body, text="Il file sul server è cambiato: sovrascrivi comunque "
                           "(il backup resta sul server)", variable=self._var_force,
                font=theme.font(10), cursor="hand2",
                command=self._validate), "check").pack(anchor="w", pady=(px(8), 0))
        self._var_host = None
        if self.env == "PROD":
            self._var_host = add_host_confirm(body, self.host, self._validate)

        btns = _frame(body)
        btns.pack(fill="x", pady=(px(14), 0))
        self.upload_btn = w.Button(btns, "Carica", self._accept, "primary", width=12)
        self.upload_btn.pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        self._validate()

    def _paint_diff_tags(self) -> None:
        p = theme.palette()
        t = self._text
        t.tag_configure("add", foreground=p["test"], background=p["test_bg"])
        t.tag_configure("del", foreground=p["error"])
        t.tag_configure("hunk", foreground=p["accent"])
        t.tag_configure("meta", foreground=p["muted"])

    def _paint_diff(self) -> None:
        t = self._text
        self._paint_diff_tags()
        if not self.diff_text:
            t.insert("end", "(nessuna differenza di testo)\n", "meta")
        for line in self.diff_text.splitlines():
            tag = ("meta" if line.startswith(("+++", "---")) else
                   "add" if line.startswith("+") else "del" if line.startswith("-") else
                   "hunk" if line.startswith("@@") else "")
            t.insert("end", line + "\n", tag)
        t.configure(state="disabled")

    def _validate(self) -> None:
        ok = (not self.remote_changed or self._var_force.get()) and (
            self._var_host is None or confirmation_matches(self.host, self._var_host.get()))
        self.upload_btn.configure(state="normal" if ok else "disabled")

    def _accept(self) -> None:
        if str(self.upload_btn.cget("state")) == "disabled":
            return
        self.result = True
        self.top.destroy()


class ConflictDialog:
    """Existing files at the destination: 'overwrite' / 'skip' / 'rename' / None."""

    def __init__(self, parent, names: Sequence[str], upload: bool):
        self._parent, self.names, self.upload = parent, list(names), upload
        self.result: Optional[str] = None
        self.top = None

    def ask(self) -> Optional[str]:
        self._build()
        _run_modal(self.top, self._parent)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, "File già esistenti")
        self.top = top
        top.resizable(False, False)
        n = len(self.names)
        where = "sul server" if self.upload else "nella cartella di destinazione"
        w.page_title(body, f"{n} file esistono già {where}").pack(fill="x")
        shown = "\n".join(self.names[:8]) + (f"\n... e altri {n - 8}" if n > 8 else "")
        w.label(body, shown, "hint", size=9, anchor="w", justify="left",
                wraplength=px(480)).pack(fill="x", pady=(px(4), px(8)))
        if self.upload:
            w.label(body, "Sovrascrivendo, ogni file viene prima copiato in .bak.<data> sul "
                          "server.", "hint", size=9, anchor="w", justify="left",
                    wraplength=px(480)).pack(fill="x")
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(16), 0))
        self.buttons = {}
        for key, text, kind in (("overwrite", "Sovrascrivi", "primary"),
                                ("skip", "Salta esistenti", "button"),
                                ("rename", "Rinomina nuovi", "button")):
            b = w.Button(btns, text, lambda k=key: self._pick(k), kind)
            b.pack(side="left", padx=(0, px(8)))
            self.buttons[key] = b
        w.Button(btns, "Annulla", top.destroy).pack(side="right")
        top.bind("<Escape>", lambda e: top.destroy())

    def _pick(self, policy: str) -> None:
        self.result = policy
        self.top.destroy()


class HostConfirm:
    """Typed confirmation of a bulk write to a PROD host."""

    def __init__(self, parent, host: str, what: str):
        self._parent, self.host, self.what = parent, host, what
        self.result = False
        self.top = None

    def ask(self) -> bool:
        self._build()
        _run_modal(self.top, self._parent)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, "Conferma su PRODUZIONE")
        self.top = top
        top.resizable(False, False)
        w.page_title(body, self.what).pack(fill="x")
        self.var = add_host_confirm(body, self.host, self._validate)
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(14), 0))
        self.ok_btn = w.Button(btns, "Conferma", self._accept, "primary", width=12)
        self.ok_btn.pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        self._validate()

    def _validate(self) -> None:
        self.ok_btn.configure(
            state="normal" if confirmation_matches(self.host, self.var.get()) else "disabled")

    def _accept(self) -> None:
        if str(self.ok_btn.cget("state")) != "disabled":
            self.result = True
            self.top.destroy()


class NameDialog:
    """Ask for one name (a new folder). `check(name)` returns the reason a name
    is not acceptable, or None; the button stays off until it is."""

    def __init__(self, parent, title: str, prompt: str,
                 check: Callable[[str], Optional[str]], ok_text: str = "Crea",
                 placeholder: str = "Nome"):
        self._parent, self.title, self.prompt = parent, title, prompt
        self._check, self._ok_text, self._placeholder = check, ok_text, placeholder
        self.result: Optional[str] = None
        self.top = None

    def ask(self) -> Optional[str]:
        self._build()
        _run_modal(self.top, self._parent, self._entry.entry)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, self.title)
        self.top = top
        top.resizable(False, False)
        w.page_title(body, self.prompt).pack(fill="x")
        self.var = tk.StringVar()
        self._entry = w.SearchEntry(body, self.var, self._placeholder, icon=False)
        self._entry.pack(fill="x", pady=(px(12), 0))
        self.var_msg = tk.StringVar()
        w.label(body, "", "error", size=9, anchor="w", justify="left", wraplength=px(420),
                textvariable=self.var_msg).pack(fill="x", pady=(px(6), 0))
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(12), 0))
        self.ok_btn = w.Button(btns, self._ok_text, self._accept, "primary", width=10)
        self.ok_btn.pack(side="right")
        w.Button(btns, "Annulla", top.destroy, width=10).pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Return>", lambda e: self._accept())
        self.var.trace_add("write", lambda *_: self._validate())
        self._validate()

    def _validate(self) -> None:
        text = self.var.get()
        error = self._check(text) if text.strip() else None
        self.var_msg.set(error or "")
        ok = bool(text.strip()) and error is None
        self.ok_btn.configure(state="normal" if ok else "disabled")

    def _accept(self) -> None:
        if str(self.ok_btn.cget("state")) != "disabled":
            self.result = self.var.get().strip()
            self.top.destroy()


class DeleteConfirm:
    """Confirmation before deleting from a server: the list of what goes, a
    warning that there is no undo, and on PROD the host name typed in."""

    MAX_LISTED = 200

    def __init__(self, parent, host: str, folder: str, labels: Sequence[str], prod: bool):
        self._parent, self.host, self.folder = parent, host, folder
        self.labels, self.prod = list(labels), prod
        self.result = False
        self.top = None

    def ask(self) -> bool:
        self._build()
        _run_modal(self.top, self._parent, self.cancel_btn)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, "Elimina dal server")
        self.top = top
        top.resizable(False, False)
        n = len(self.labels)
        what = "1 elemento" if n == 1 else f"{n} elementi"
        w.page_title(body, f"Eliminare {what} da {self.host}?").pack(fill="x")
        w.label(body, "L'eliminazione è definitiva: sul server non c'è un cestino e non si "
                      "può annullare. Le cartelle si eliminano solo se sono vuote; di un "
                      "collegamento si elimina il collegamento, non ciò a cui punta.",
                "error", size=9, anchor="w", justify="left", wraplength=px(520)).pack(
                    fill="x", pady=(px(6), px(10)))
        frame = theme.style(tk.Frame(body), "field_frame")
        frame.pack(fill="x")
        tree = theme.style(ttk.Treeview(frame, show="tree", selectmode="none",
                                        height=max(2, min(n, 10))), "tree")
        tree.column("#0", width=px(520), stretch=True)
        for label in self.labels[:self.MAX_LISTED]:
            tree.insert("", "end", text=f"  {label}")
        if n > self.MAX_LISTED:
            tree.insert("", "end", text=f"  ... e altri {n - self.MAX_LISTED}")
        tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        sb.pack(side="right", fill="y", pady=1)
        tree.configure(yscrollcommand=sb.set)
        w.label(body, f"In {self.folder}", "hint", size=9, anchor="w").pack(
            fill="x", pady=(px(6), 0))
        self.var = None
        if self.prod:
            self.var = add_host_confirm(body, self.host, self._validate)
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(14), 0))
        self.ok_btn = w.Button(btns, "Elimina", self._accept, "danger", width=12)
        self.ok_btn.pack(side="right")
        self.cancel_btn = w.Button(btns, "Annulla", top.destroy, width=10)
        self.cancel_btn.pack(side="right", padx=(0, px(8)))
        top.bind("<Escape>", lambda e: top.destroy())
        self._validate()

    def _validate(self) -> None:
        ok = self.var is None or confirmation_matches(self.host, self.var.get())
        self.ok_btn.configure(state="normal" if ok else "disabled")

    def _accept(self) -> None:
        if str(self.ok_btn.cget("state")) != "disabled":
            self.result = True
            self.top.destroy()


class EditsDialog:
    """Pick one of the edited copies waiting to be uploaded."""

    def __init__(self, parent, records: Sequence[EditRecord],
                 discard: Callable[[EditRecord], None]):
        self._parent, self.records, self._discard = parent, list(records), discard
        self.result: Optional[EditRecord] = None
        self.top = None

    def ask(self) -> Optional[EditRecord]:
        self._build()
        _run_modal(self.top, self._parent, self.tree)
        return self.result

    def _build(self) -> None:
        top, body = _window(self._parent, "Modifiche da caricare")
        self.top = top
        top.minsize(px(640), px(300))
        w.page_title(body, "Copie modificate non ancora caricate").pack(fill="x")
        w.label(body, "Sono copie locali di file del server che hai modificato. Scegline una "
                      "per rivedere le differenze e caricarla.", "hint", size=9, anchor="w",
                justify="left", wraplength=px(600)).pack(fill="x", pady=(px(2), px(8)))
        frame = theme.style(tk.Frame(body), "field_frame")
        frame.pack(fill="both", expand=True)
        self.tree = theme.style(ttk.Treeview(frame, columns=("remote",), show="headings",
                                             selectmode="browse", height=8), "tree")
        self.tree.heading("remote", text="File sul server", anchor="w")
        self.tree.column("remote", width=px(560), stretch=True)
        self.tree.pack(fill="both", expand=True, padx=1, pady=1)
        self.tree.bind("<Double-Button-1>", lambda e: self._pick())
        self.tree.bind("<Return>", lambda e: self._pick())
        self._fill()
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(14), 0))
        w.Button(btns, "Rivedi e carica...", self._pick, "primary").pack(side="right")
        w.Button(btns, "Chiudi", top.destroy).pack(side="right", padx=(0, px(8)))
        w.Button(btns, "Scarta copia", self._drop).pack(side="left")
        top.bind("<Escape>", lambda e: top.destroy())

    def _fill(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.records):
            self.tree.insert("", "end", iid=str(i), values=(f"{r.host}:{r.remote_path}",))
        if self.records:
            self.tree.selection_set("0")
            self.tree.focus("0")

    def _current(self) -> Optional[EditRecord]:
        sel = self.tree.selection()
        return self.records[int(sel[0])] if sel else None

    def _pick(self) -> None:
        rec = self._current()
        if rec is not None:
            self.result = rec
            self.top.destroy()

    def _drop(self) -> None:
        from tkinter import messagebox
        rec = self._current()
        if rec is None or not messagebox.askyesno(
                "Scarta copia", f"Eliminare la copia locale modificata di {rec.name}?\n"
                                f"Le modifiche non caricate andranno perse.", parent=self.top):
            return
        self._discard(rec)
        self.records.remove(rec)
        self._fill()
        if not self.records:
            self.top.destroy()


class ProgressWindow:
    """Progress of a bulk transfer: whole job and current file, Annulla, errors."""

    def __init__(self, parent, title: str, on_cancel: Callable[[], None]):
        self._parent, self._title, self._on_cancel = parent, title, on_cancel
        self.top = None
        self.finished = False
        self.closed = False

    def show(self) -> None:
        top, body = _window(self._parent, self._title, modal=False)
        self.top = top
        top.minsize(px(520), px(220))
        top.protocol("WM_DELETE_WINDOW", self._close)
        self._var_title = tk.StringVar(value="Preparazione...")
        theme.style(tk.Label(body, textvariable=self._var_title, font=theme.font(11, "semibold"),
                             anchor="w"), "title").pack(fill="x")
        self._var_file = tk.StringVar()
        theme.style(tk.Label(body, textvariable=self._var_file, font=theme.font(9), anchor="w",
                             justify="left", wraplength=px(480)), "hint").pack(
                                 fill="x", pady=(px(8), px(2)))
        self.file_bar = ttk.Progressbar(body, maximum=100, mode="determinate")
        self.file_bar.pack(fill="x")
        self._var_total = tk.StringVar()
        theme.style(tk.Label(body, textvariable=self._var_total, font=theme.font(9),
                             anchor="w"), "hint").pack(fill="x", pady=(px(10), px(2)))
        self.total_bar = ttk.Progressbar(body, maximum=100, mode="determinate")
        self.total_bar.pack(fill="x")
        self._errors = None
        self._body = body
        btns = _frame(body)
        btns.pack(fill="x", pady=(px(14), 0), side="bottom")
        self._btns = btns
        self.cancel_btn = w.Button(btns, "Annulla", self._close, width=10)
        self.cancel_btn.pack(side="right")
        _place(top, self._parent)
        top.lift()

    def update(self, p: TransferProgress) -> None:
        if self.closed:
            return
        self._var_title.set(f"File {p.index} di {p.count}")
        self._var_file.set(p.name)
        self.file_bar["value"] = (p.file_done * 100 / p.file_total) if p.file_total else 0
        self._var_total.set(f"{format_bytes(p.total_done)} di {format_bytes(p.total)}")
        self.total_bar["value"] = (p.total_done * 100 / p.total) if p.total else (
            p.index * 100 / p.count)

    def finish(self, result: TransferResult, verb: str) -> None:
        """Show the outcome; Annulla becomes Chiudi and errors are listed."""
        if self.closed:
            return
        self.finished = True
        ok = result.done
        if result.cancelled:
            head = f"Annullato: {ok} file {verb}"
        elif result.failed:
            head = f"{ok} file {verb}, {len(result.failed)} errori"
        else:
            head = f"{ok} file {verb} ({format_bytes(result.bytes)})"
        self._var_title.set(head)
        self._var_file.set("")
        if not result.cancelled and not result.failed:
            self.total_bar["value"] = self.file_bar["value"] = 100
        self.cancel_btn.configure(text="Chiudi")
        if result.failed:
            frame = theme.style(tk.Frame(self._body), "field_frame")
            frame.pack(fill="both", expand=True, pady=(px(10), 0), before=self._btns)
            text = theme.style(tk.Text(frame, height=8, wrap="word", font=theme.font(9),
                                       padx=px(6), pady=px(4)), "entry_bare")
            text.pack(fill="both", expand=True, padx=1, pady=1)
            for path, err in result.failed:
                text.insert("end", (f"{path}: " if path else "") + err + "\n")
            text.configure(state="disabled")
            self._errors = text
            self.top.geometry("")

    def _close(self) -> None:
        if not self.finished:
            self._on_cancel()
            self.cancel_btn.configure(state="disabled", text="Annullo...")
            return
        self.closed = True
        self.top.destroy()

    def destroy(self) -> None:
        self.closed = True
        if self.top is not None:
            try:
                self.top.destroy()
            except tk.TclError:
                pass


def discard_edit(rec: EditRecord) -> None:
    """Delete an edited copy (its whole folder: copy and marker)."""
    shutil.rmtree(rec.local.parent, ignore_errors=True)
    try:
        rec.local.parent.parent.rmdir()
    except OSError:
        pass
