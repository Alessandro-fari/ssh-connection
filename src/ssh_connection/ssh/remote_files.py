"""
Remote folder browsing, file search and download on a configured host
(backs the "Cerca file" window).

Why paramiko and not ssh.exe: the terminals opened by the launcher are
interactive (the password is typed into their console), while here the app
needs the *output* of a command (`find`), folder listings and file
transfers. Windows
OpenSSH has no ControlMaster to piggyback on the open sessions, and
SSH_ASKPASS would mean handing the password to a helper process. paramiko
gives one authenticated connection per window, reused for every listing,
search and download (SFTP).

Browsing keeps the *logical* path the user typed or clicked through
(/app/nets/batchcommon/files/clear), like WinSCP, instead of the physical one
the symbolic links resolve to; links to folders are listed as folders.

Routing is the same as the terminals: `SshLauncher.ensure_route()` opens the
jump host if needed and waits for the LocalForward tunnel, then the
endpoint comes from `ssh -G host` (HostName/Port as OpenSSH resolves them,
e.g. localhost:2222). Credentials come from ConfigLoader, as for the
terminals.

Host keys: ~/.ssh/known_hosts is loaded read-only (never rewritten). A known
host with a different key is refused (BadHostKeyException); an unknown one
is accepted and logged — the same outcome as the launcher, which answers
"yes" to the host-key prompt.

Jump hosts (login_*) are not supported: their login needs a 2FA token.

All methods are blocking and meant for worker threads; a lock serializes
the use of the connection.

Beyond reading, the module holds the pure (Tk-free) logic of three more
features of the file window:
- saving an edited copy back (`make_diff`, `RemoteSession.upload_file`: remote
  backup, `.part` + atomic rename, permissions kept, refusal when the remote
  file changed since it was downloaded; the "pending edit" markers
  `write_edit_marker` / `scan_edits` let the copy outlive the editor),
- following a log (`tail_command`, `LineBuffer`, `RemoteSession.follow`),
- bulk transfers (`plan_downloads` / `plan_uploads`, `TransferRunner`).
Everything is bytes in, bytes out: line endings and encodings are never touched.
"""

import codecs
import difflib
import hashlib
import json
import logging
import os
import posixpath
import re
import shlex
import subprocess
import stat as stat_mod
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple

from ..config.config_loader import ConfigLoader
from .ssh_launcher import SshLauncher

MAX_RESULTS = 2000
SEARCH_TIMEOUT = 180.0

_NODIR = "__SSHCM_NODIR__"
_NOFILE = "__SSHCM_NOFILE__"

TAIL_LINES = 200            # lines shown when a log is first followed
TAIL_MAX_LINES = 20000      # lines kept by the follow window
MAX_BULK_FILES = 20000      # files in one bulk transfer
MAX_WALK_DEPTH = 30
MAX_DIFF_BYTES = 5 * 1024 * 1024   # bigger files are not diffed line by line
EDIT_MARKER = ".sshcm-edit.json"


class RemoteError(Exception):
    """Error meant to be shown to the user as is (Italian message)."""


class RemoteChanged(RemoteError):
    """The remote file is not the one that was downloaded."""


class TransferCancelled(Exception):
    """Raised inside a progress callback to abort a transfer."""


@dataclass
class RemoteFile:
    path: str
    size: int
    mtime: float
    is_dir: bool = False
    is_link: bool = False

    @property
    def name(self) -> str:
        return posixpath.basename(self.path)

    @property
    def folder(self) -> str:
        return posixpath.dirname(self.path)


def is_supported_host(name: str) -> bool:
    return not name.lower().startswith("login")


def route_ready(name: str) -> bool:
    """True when `name` is reachable right now without opening anything:
    its tunnel port already accepts connections (or it needs none). Used to
    list a folder as soon as a host is picked without popping up a jump host
    login just because the user browsed the host list."""
    endpoint = SshLauncher._host_endpoint(name)
    return endpoint is None or SshLauncher._port_open(*endpoint)


def join_path(folder: str, name: str) -> str:
    """Logical child path (no symlink resolution); '..' goes up one level."""
    if name == "..":
        return parent_path(folder)
    return posixpath.join(folder, name) if folder != "/" else "/" + name


def parent_path(folder: str) -> str:
    folder = folder.rstrip("/") or "/"
    return posixpath.dirname(folder) or "/"


def ssh_endpoint(name: str) -> Tuple[str, int, Optional[str], Optional[str]]:
    """(hostname, port, user, proxyjump) of `name` as `ssh -G` resolves it."""
    out = subprocess.run(
        SshLauncher.ssh_base_args() + ["-G", name],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=10, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    values = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        values.setdefault(key.lower(), value.strip())
    hostname = values.get("hostname") or name
    try:
        port = int(values.get("port") or 22)
    except ValueError:
        port = 22
    jump = values.get("proxyjump")
    return hostname, port, values.get("user"), (None if jump in (None, "", "none") else jump)


def glob_for(name_filter: str) -> str:
    """What the user typed -> `find -iname` pattern: plain text means
    'contains', wildcards are used as typed, empty means everything."""
    text = name_filter.strip()
    if not text:
        return "*"
    if any(c in text for c in "*?["):
        return text
    return f"*{text}*"


def shell_path(path: str) -> str:
    """Quote a remote path for sh, keeping a leading ~ expandable."""
    path = path.strip() or "~"
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def find_command(folder: str, name_filter: str, text: str = "",
                 recursive: bool = True, limit: int = MAX_RESULTS) -> str:
    """POSIX sh script listing matching files as 'mtime<TAB>size<TAB>path'.

    GNU find's -printf gives size and mtime in one pass; without it (BusyBox,
    AIX, ...) paths are listed with size/date 0. Permission errors are
    discarded: one unreadable subfolder must not spoil the result.

    `find -L` follows symbolic links: on the servers the application folders
    are chains of links (/app/nets/batchcommon -> BATCHCOMMON_3.2.0.3,
    .../files -> /files/nets/..., .../clear -> ...) and plain `find` would not
    even enter the starting folder. -L also makes -type f / size / mtime
    refer to the link target; GNU find detects link loops and skips them."""
    tests = [] if recursive else ["-maxdepth", "1"]
    tests += ["-type", "f", "-iname", shlex.quote(glob_for(name_filter))]
    if text.strip():
        # -exec as a test: keeps only the files containing the text
        tests += ["-exec", "grep", "-qiF", "-e", shlex.quote(text.strip()), "{}", "\\;"]
    t = " ".join(tests)
    return (
        f"P={shell_path(folder)}; "
        f"[ -d \"$P\" ] || {{ echo {_NODIR}; exit 0; }}; "
        f"if find -L \"$P\" -maxdepth 0 -printf '' >/dev/null 2>&1; then "
        f"find -L \"$P\" {t} -printf '%T@\\t%s\\t%p\\n' 2>/dev/null; "
        f"else find -L \"$P\" {t} -print 2>/dev/null | sed 's/^/0\\t0\\t/'; fi "
        f"| head -n {int(limit) + 1}"
    )


def parse_find_output(out: str) -> List[RemoteFile]:
    files = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        try:
            files.append(RemoteFile(parts[2], int(float(parts[1])), float(parts[0])))
        except ValueError:
            continue
    return files


# ----------------------------------------------------------------------
# PROD safety

def needs_prod_confirmation(env: Optional[str]) -> bool:
    """Writing to a PROD host needs an explicit, typed confirmation."""
    return env == "PROD"


def confirmation_matches(host: str, typed: str) -> bool:
    return bool(host) and typed.strip().lower() == host.strip().lower()


FOLDER_NAME_MAX_BYTES = 255


def folder_name_error(name: str) -> Optional[str]:
    """Why `name` cannot be the name of a new folder (Italian message), or None."""
    name = name.strip()
    if not name:
        return "Scrivi il nome della cartella."
    if name in (".", ".."):
        return f"\"{name}\" non è un nome valido."
    if "/" in name:
        return "Il nome non può contenere \"/\": crea una cartella alla volta."
    if any(ord(c) < 32 for c in name):
        return "Il nome contiene caratteri non validi."
    if len(name.encode("utf-8")) > FOLDER_NAME_MAX_BYTES:
        return f"Nome troppo lungo (massimo {FOLDER_NAME_MAX_BYTES} byte)."
    return None


def delete_refusal(path: str) -> Optional[str]:
    """Why `path` must never be deleted from here, or None. Only absolute
    paths: a relative one would depend on the SFTP working directory."""
    text = (path or "").strip()
    if not text.startswith("/"):
        return f"Percorso non assoluto: {path!r}."
    if any(part in (".", "..") for part in text.split("/")):
        return f"Percorso non valido (contiene \".\" o \"..\"): {path!r}."
    # POSIX keeps a leading "//" apart from "/", but on the server it is the root
    if posixpath.normpath("/" + text.lstrip("/")) == "/":
        return "Non elimino la radice del server."
    return None


@dataclass
class DeleteResult:
    removed: List[str] = field(default_factory=list)
    failed: List[Tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False


# ----------------------------------------------------------------------
# Follow a log (tail -f)

def tail_command(path: str, lines: int = TAIL_LINES) -> str:
    """POSIX sh script streaming the last `lines` lines of `path` and then
    what is appended (`tail -F`: survives log rotation). stderr is merged, so
    errors of tail itself show up in the window."""
    return (f"P={shell_path(path)}; [ -f \"$P\" ] || {{ echo {_NOFILE}; exit 0; }}; "
            f"exec tail -n {max(0, int(lines))} -F -- \"$P\" 2>&1")


class LineBuffer:
    """Turns the byte chunks of a stream into complete lines (UTF-8, bad
    bytes replaced, CRLF accepted) and keeps the last `max_lines`."""

    def __init__(self, max_lines: int = TAIL_MAX_LINES):
        self.lines = deque(maxlen=max_lines)
        self._partial = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def feed(self, data: bytes) -> List[str]:
        """The lines completed by `data` (already stored in `lines`)."""
        parts = (self._partial + self._decoder.decode(data)).split("\n")
        self._partial = parts.pop()
        new = [p.rstrip("\r") for p in parts]
        self.lines.extend(new)
        return new

    def flush(self) -> List[str]:
        """The unfinished last line, when the stream is over."""
        tail = self._partial + self._decoder.decode(b"", final=True)
        self._partial = ""
        if not tail:
            return []
        self.lines.append(tail.rstrip("\r"))
        return [self.lines[-1]]


_ERROR_RE = re.compile(r"\b(ERROR|FATAL|SEVERE|CRITICAL)\b|Exception\b|Caused by:")
_WARN_RE = re.compile(r"\b(WARN|WARNING)\b")


def line_level(line: str) -> Optional[str]:
    """'error' / 'warn' for log lines worth highlighting, else None. Level
    words are matched in capitals (as loggers write them) so ordinary text
    such as "no errors found" stays quiet."""
    if _ERROR_RE.search(line):
        return "error"
    if _WARN_RE.search(line):
        return "warn"
    return None


def line_matches(line: str, text: str) -> bool:
    """Live filter of the follow window: case-insensitive substring."""
    return not text or text.lower() in line.lower()


# ----------------------------------------------------------------------
# Diff of an edited copy

def decode_text(data: bytes) -> str:
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def looks_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def eol_style(data: bytes) -> str:
    """'CRLF', 'LF', 'misto' or 'nessuno' (no line break at all)."""
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and lf:
        return "misto"
    return "CRLF" if crlf else "LF" if lf else "nessuno"


def make_diff(old: bytes, new: bytes, name: str = "file",
              context: int = 3) -> Tuple[str, int, int]:
    """(unified diff text, lines added, lines removed) of `old` -> `new`.
    A CR is shown as the symbol ␍ so a line-ending change is visible instead
    of a mystery of identical-looking lines."""
    def lines(data: bytes) -> List[str]:
        return [l.rstrip("\n").replace("\r", "␍")
                for l in decode_text(data).splitlines(keepends=True)]
    diff = list(difflib.unified_diff(lines(old), lines(new), f"{name} (server)",
                                     f"{name} (copia locale)", n=context, lineterm=""))
    added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    return "\n".join(diff), added, removed


@dataclass
class EditReview:
    diff: str = ""
    added: int = 0
    removed: int = 0
    warnings: List[str] = field(default_factory=list)
    note: str = ""            # replaces the +/- summary when there is no line diff
    identical: bool = False   # the copy equals the server file: nothing to upload


def review_edit(old: bytes, old_truncated: bool, new: bytes, name: str,
                remote_exists: bool = True) -> EditReview:
    """What the user must see before an edited copy replaces the server file:
    the diff (when both sides are reasonable text) and the warnings."""
    rev = EditReview()
    if not remote_exists:
        rev.warnings.append("Il file non esiste più sul server: verrà ricreato.")
    elif not old_truncated and old == new:
        rev.identical = True
        return rev
    if old_truncated or len(new) > MAX_DIFF_BYTES:
        rev.note = (f"File troppo grande per il confronto riga per riga "
                    f"({len(old)}{'+' if old_truncated else ''} byte sul server, {len(new)} byte "
                    f"in locale): nessuna anteprima delle differenze.")
    elif looks_binary(old) or looks_binary(new):
        rev.note = (f"File binario ({len(old)} byte sul server, {len(new)} byte in locale): "
                    f"nessuna anteprima delle differenze.")
    else:
        rev.diff, rev.added, rev.removed = make_diff(old, new, name)
        before, after = eol_style(old), eol_style(new)
        if remote_exists and "nessuno" not in (before, after) and before != after:
            rev.warnings.append(f"Le terminazioni di riga cambiano: {before} → {after}.")
    return rev


def backup_name(path: str, when: Optional[float] = None) -> str:
    return f"{path}.bak.{time.strftime('%Y%m%d-%H%M%S', time.localtime(when))}"


# ----------------------------------------------------------------------
# Pending edits: a downloaded copy remembers where it came from

def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class EditRecord:
    local: Path
    host: str
    remote_path: str
    remote_size: int
    remote_mtime: int
    sha256: str          # of the copy as downloaded

    @property
    def name(self) -> str:
        return self.local.name

    def modified(self) -> bool:
        """The copy no longer matches what was downloaded."""
        try:
            return file_sha256(self.local) != self.sha256
        except OSError:
            return False


def write_edit_marker(local: Path, host: str, remote_path: str,
                      remote_size: int, remote_mtime: float) -> EditRecord:
    """Record, next to the downloaded copy, which remote file it is and in
    which state it was downloaded."""
    rec = EditRecord(Path(local), host, remote_path, int(remote_size), int(remote_mtime),
                     file_sha256(local))
    data = {"host": host, "remote_path": remote_path, "remote_size": rec.remote_size,
            "remote_mtime": rec.remote_mtime, "sha256": rec.sha256, "file": rec.local.name}
    (rec.local.parent / EDIT_MARKER).write_text(json.dumps(data), encoding="utf-8")
    return rec


def read_edit_marker(folder: Path) -> Optional[EditRecord]:
    """The record of a copy folder (None without a valid marker)."""
    try:
        d = json.loads((Path(folder) / EDIT_MARKER).read_text(encoding="utf-8"))
        return EditRecord(Path(folder) / d["file"], d["host"], d["remote_path"],
                          int(d["remote_size"]), int(d["remote_mtime"]), d["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def edit_pending(local: Path) -> bool:
    """True for a copy edited and not yet uploaded: it must not be deleted."""
    rec = read_edit_marker(Path(local).parent)
    return bool(rec and rec.local.name == Path(local).name and rec.modified())


def scan_edits(open_dir: Path, host: Optional[str] = None,
               modified_only: bool = True) -> List[EditRecord]:
    """Copies under `open_dir` (<host>/<id>/<file>) that came with a marker,
    newest edit first."""
    out: List[EditRecord] = []
    if not Path(open_dir).is_dir():
        return out
    for host_dir in Path(open_dir).iterdir():
        if not host_dir.is_dir() or (host and host_dir.name != host):
            continue
        for copy_dir in host_dir.iterdir():
            rec = read_edit_marker(copy_dir) if copy_dir.is_dir() else None
            if rec and rec.local.is_file() and (rec.modified() or not modified_only):
                out.append(rec)
    out.sort(key=lambda r: r.local.stat().st_mtime, reverse=True)
    return out


# ----------------------------------------------------------------------
# Bulk transfers: plans (pure) ...

_WIN_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {"con", "prn", "aux", "nul",
                 *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_local_name(name: str) -> str:
    """A remote file name as a Windows one (no reserved characters or names,
    no trailing dots or spaces, never '..')."""
    out = _WIN_BAD.sub("_", name).rstrip(" .") or "_"
    return "_" + out if out.split(".")[0].lower() in _WIN_RESERVED else out


def unique_name(name: str, taken: Iterable[str]) -> str:
    """'a.txt' -> 'a (1).txt': the first variant not in `taken` (case-insensitive)."""
    used = {t.lower() for t in taken}
    if name.lower() not in used:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    else:
        ext = "." + ext
    n = 1
    while f"{stem} ({n}){ext}".lower() in used:
        n += 1
    return f"{stem} ({n}){ext}"


@dataclass
class TransferItem:
    remote: str
    local: Path
    size: int = 0


def relative_local(base: str, path: str) -> Path:
    """Local relative path of the remote `path` under the remote folder `base`."""
    rel = posixpath.relpath(path, base)
    return Path(*[safe_local_name(p) for p in rel.split("/") if p not in ("", ".")])


def plan_downloads(selection: Sequence[RemoteFile], dest_dir: Path,
                   walk: Callable[[str], Tuple[List[RemoteFile], List[str]]]
                   ) -> Tuple[List[TransferItem], List[Path]]:
    """(files to fetch, local folders to create) for the selected remote
    entries; `walk(folder)` lists a folder recursively as (files, subfolders)."""
    items: List[TransferItem] = []
    dirs: List[Path] = []
    for f in selection:
        if f.is_dir:
            root = Path(dest_dir) / safe_local_name(f.name)
            dirs.append(root)
            files, subdirs = walk(f.path)
            dirs.extend(root / relative_local(f.path, d) for d in subdirs)
            items.extend(TransferItem(x.path, root / relative_local(f.path, x.path), x.size)
                         for x in files)
        else:
            items.append(TransferItem(f.path, Path(dest_dir) / safe_local_name(f.name), f.size))
    if len(items) > MAX_BULK_FILES:
        raise RemoteError(f"Troppi file ({len(items)}): il massimo è {MAX_BULK_FILES}.")
    return items, dirs


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or getattr(os.path, "isjunction", lambda _p: False)(path)


def plan_uploads(paths: Sequence[Path], remote_folder: str
                 ) -> Tuple[List[TransferItem], List[str]]:
    """(files to send, remote folders to create) for local files and folders,
    recursively; symbolic links and junctions are not followed."""
    items: List[TransferItem] = []
    dirs: List[str] = []
    for p in map(Path, paths):
        if p.is_dir():
            root = join_path(remote_folder, p.name)
            dirs.append(root)
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = [d for d in dirnames if not _is_link_or_junction(Path(dirpath) / d)]
                rel = Path(dirpath).relative_to(p).as_posix()
                base = root if rel == "." else join_path(root, rel)
                dirs.extend(join_path(base, d) for d in dirnames)
                for fn in filenames:
                    full = Path(dirpath) / fn
                    try:
                        items.append(TransferItem(join_path(base, fn), full, full.stat().st_size))
                    except OSError:
                        continue
                if len(items) > MAX_BULK_FILES:
                    raise RemoteError(f"Troppi file: il massimo è {MAX_BULK_FILES}.")
        elif p.is_file():
            items.append(TransferItem(join_path(remote_folder, p.name), p, p.stat().st_size))
    return items, dirs


def upload_conflicts(items: Sequence[TransferItem],
                     names_in: Callable[[str], Set[str]]) -> List[TransferItem]:
    """Items whose remote file already exists (one listing per folder)."""
    cache = {}
    out = []
    for it in items:
        folder = posixpath.dirname(it.remote) or "/"
        if folder not in cache:
            cache[folder] = names_in(folder)
        if posixpath.basename(it.remote) in cache[folder]:
            out.append(it)
    return out


def download_conflicts(items: Sequence[TransferItem]) -> List[TransferItem]:
    return [i for i in items if Path(i.local).exists()]


def resolve_conflicts(items: Sequence[TransferItem], conflicts: Sequence[TransferItem],
                      policy: str, *, upload: bool,
                      names_in: Callable[[str], Set[str]] = lambda folder: set()
                      ) -> List[TransferItem]:
    """Apply `policy` to the items that already exist at the destination:
    'overwrite' keeps them as they are, 'skip' drops them, 'rename' gives them
    a free name (' (1)'), also avoiding each other. `names_in(folder)` lists the
    names of a remote folder (uploads only)."""
    if policy == "overwrite" or not conflicts:
        return list(items)
    bad = {id(c) for c in conflicts}
    if policy == "skip":
        return [i for i in items if id(i) not in bad]
    out: List[TransferItem] = []
    taken: dict = {}
    for it in items:
        if id(it) in bad:
            if upload:
                folder, name = posixpath.split(it.remote)
                used = taken.setdefault(folder, set(names_in(folder)))
                new = unique_name(name, used)
                used.add(new)
                it = TransferItem(posixpath.join(folder, new), it.local, it.size)
            else:
                folder = Path(it.local).parent
                used = taken.setdefault(str(folder), {p.name for p in _listdir_local(folder)})
                new = unique_name(Path(it.local).name, used)
                used.add(new)
                it = TransferItem(it.remote, folder / new, it.size)
        out.append(it)
    return out


def _listdir_local(folder: Path) -> List[Path]:
    try:
        return list(Path(folder).iterdir())
    except OSError:
        return []


# ... and their execution

@dataclass
class TransferProgress:
    index: int           # file being transferred, 1-based
    count: int
    name: str
    file_done: int
    file_total: int
    total_done: int      # bytes of the whole job
    total: int


@dataclass
class TransferResult:
    done: int = 0
    failed: List[Tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False
    bytes: int = 0


class TransferRunner:
    """Runs a list of downloads or uploads on a RemoteSession (worker thread),
    reporting progress and collecting per-file errors; `cancel()` aborts."""

    def __init__(self, session: "RemoteSession",
                 progress: Callable[[TransferProgress], None] = lambda p: None):
        self.session = session
        self.progress = progress
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def _run(self, items: Sequence[TransferItem], one: Callable) -> TransferResult:
        res = TransferResult()
        total = sum(i.size for i in items)
        base = 0
        for n, it in enumerate(items, 1):
            if self.cancelled:
                res.cancelled = True
                break

            def cb(done, size, it=it, n=n, base=base):
                if self.cancelled:
                    raise TransferCancelled()
                self.progress(TransferProgress(n, len(items), posixpath.basename(it.remote),
                                               done, size or it.size, base + done, total))
            try:
                cb(0, it.size)
                one(it, cb)
                res.done += 1
                res.bytes += it.size
            except TransferCancelled:
                res.cancelled = True
                break
            except (RemoteError, OSError) as e:
                res.failed.append((it.remote, str(e)))
                if not self.session.alive():
                    res.failed.append(("", "Connessione persa: trasferimento interrotto."))
                    break
            base += it.size
        return res

    def download(self, items: Sequence[TransferItem], local_dirs: Sequence[Path] = ()
                 ) -> TransferResult:
        for d in local_dirs:
            Path(d).mkdir(parents=True, exist_ok=True)
        return self._run(items, lambda it, cb: self.session.download(
            it.remote, Path(it.local), cb))

    def upload(self, items: Sequence[TransferItem], remote_dirs: Sequence[str] = (),
               backup: bool = True) -> TransferResult:
        self.session.ensure_remote_dirs(remote_dirs)
        return self._run(items, lambda it, cb: self.session.upload_file(
            Path(it.local), it.remote, cb, backup=backup))


class _AcceptUnknown:
    """Host key policy: accept unknown hosts (in memory only) and log it."""

    def missing_host_key(self, client, hostname, key):
        logging.warning(f"Host key of {hostname} not in known_hosts, accepted "
                        f"({key.get_name()}); known_hosts is left unchanged")


class RemoteSession:
    """One authenticated SSH connection to `host` (lazy, reused)."""

    def __init__(self, host: str):
        self.host = host
        self._client = None
        self._sftp = None
        self._closed = False   # dropped by the window: never (re)connect
        self._lock = threading.RLock()
        self._channel = None   # running command, closable by cancel()

    # ------------------------------------------------------------------
    # Connection

    def connect(self, status: Callable[[str], None] = lambda s: None) -> None:
        with self._lock:
            if self._client is not None and self._alive():
                return
            if self._closed:
                raise RemoteError("Operazione annullata.")
            self._close_client()      # drop a dead connection, if any
            if not is_supported_host(self.host):
                raise RemoteError(f"{self.host} è un jump host: il suo login richiede "
                                  f"il token, la ricerca file non è disponibile.")
            try:
                import paramiko
            except ImportError:
                raise RemoteError("Modulo 'paramiko' mancante: installarlo con "
                                  "'py -m pip install paramiko'.")

            status(f"Verifico il tunnel per {self.host}...")
            SshLauncher.ensure_route(self.host)
            hostname, port, cfg_user, jump = ssh_endpoint(self.host)
            if jump:
                raise RemoteError(f"{self.host} usa ProxyJump ({jump}): non supportato "
                                  f"dalla ricerca file.")
            config = ConfigLoader.load()
            user = config.get_username() or cfg_user
            password = config.get_password()
            if not user or not password:
                raise RemoteError("Utente o password non configurati "
                                  "(Impostazioni → Info → Apri utente e password).")

            status(f"Connessione a {self.host} ({hostname}:{port})...")
            client = paramiko.SSHClient()
            known = Path.home() / ".ssh" / "known_hosts"
            if known.exists():
                try:
                    # "system" keys: read-only, paramiko never saves them back
                    client.load_system_host_keys(str(known))
                except Exception as e:
                    logging.warning(f"Could not read {known}: {e}")
            client.set_missing_host_key_policy(_AcceptUnknown())
            try:
                client.connect(hostname, port=port, username=user, password=password,
                               look_for_keys=False, allow_agent=False,
                               timeout=15, banner_timeout=30, auth_timeout=30)
            except paramiko.BadHostKeyException:
                client.close()
                raise RemoteError(f"La chiave host di {self.host} non corrisponde a "
                                  f"known_hosts: connessione rifiutata.")
            except paramiko.AuthenticationException:
                client.close()
                raise RemoteError(f"Autenticazione rifiutata da {self.host}: "
                                  f"controlla utente e password.")
            except (OSError, paramiko.SSHException) as e:
                client.close()
                raise RemoteError(f"Connessione a {self.host} non riuscita: {e}. "
                                  f"Il tunnel del jump host è attivo?")
            if self._closed:
                # The window dropped this session while we were connecting
                # (host changed / window closed): don't leak the connection.
                client.close()
                raise RemoteError("Operazione annullata.")
            transport = client.get_transport()
            if transport is not None:
                transport.set_keepalive(30)
            self._client = client
            logging.info(f"File search: connected to {self.host} as {user}")

    def _alive(self) -> bool:
        t = self._client.get_transport() if self._client else None
        return bool(t and t.is_active())

    def close(self) -> None:
        """Final close (window closed / host changed): a connect() still
        running on a worker thread will not keep its connection."""
        self._closed = True
        self._close_client()

    def _close_client(self) -> None:
        with self._lock:
            for obj in (self._sftp, self._client):
                try:
                    if obj is not None:
                        obj.close()
                except Exception:
                    pass
            self._sftp = None
            self._client = None

    def cancel(self) -> None:
        """Abort the running command (callable from any thread)."""
        ch = self._channel
        if ch is not None:
            try:
                ch.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Commands

    def _run(self, command: str, timeout: float) -> str:
        """Run `command` with sh, return stdout. Raises RemoteError."""
        transport = self._client.get_transport()
        ch = transport.open_session()
        self._channel = ch
        try:
            ch.exec_command("sh -c " + shlex.quote(command))
            ch.shutdown_write()
            chunks = []
            deadline = time.monotonic() + timeout
            while True:
                if ch.recv_ready():
                    chunks.append(ch.recv(65536))
                    continue
                if ch.closed or (ch.exit_status_ready() and ch.eof_received
                                 and not ch.recv_ready()):
                    break
                if time.monotonic() > deadline:
                    raise RemoteError("Tempo scaduto: restringi la cartella o il filtro.")
                time.sleep(0.05)
            if ch.closed and not ch.exit_status_ready():
                raise RemoteError("Operazione interrotta.")
            return b"".join(chunks).decode("utf-8", errors="replace")
        finally:
            self._channel = None
            try:
                ch.close()
            except Exception:
                pass

    def find(self, folder: str, name_filter: str, text: str = "",
             recursive: bool = True) -> Tuple[List[RemoteFile], bool]:
        """Matching files, newest first, and whether the list was truncated."""
        with self._lock:
            out = self._run(find_command(folder, name_filter, text, recursive),
                            SEARCH_TIMEOUT)
        if out.strip() == _NODIR:
            raise RemoteError(f"La cartella {folder} non esiste su {self.host}.")
        files = parse_find_output(out)
        truncated = len(files) > MAX_RESULTS
        files = files[:MAX_RESULTS]
        files.sort(key=lambda f: f.mtime, reverse=True)
        return files, truncated

    def _sftp_client(self):
        if self._sftp is None:
            self._sftp = self._client.open_sftp()
        return self._sftp

    def resolve_folder(self, folder: str) -> str:
        """Absolute logical path of `folder`: '~' / '~/x' / relative paths are
        anchored to the remote home, '.' and '..' are collapsed textually
        (symbolic links are NOT resolved, so the path stays the one shown)."""
        folder = (folder or "").strip() or "~"
        with self._lock:
            if folder == "~" or folder.startswith("~/") or not folder.startswith("/"):
                home = self._sftp_client().normalize(".")
                rest = folder[2:] if folder.startswith("~/") else ("" if folder == "~" else folder)
                folder = posixpath.join(home, rest) if rest else home
        return posixpath.normpath(folder) if folder != "/" else "/"

    def listdir(self, folder: str) -> Tuple[str, List[RemoteFile]]:
        """(absolute logical path, entries) of `folder`, folders first.
        Links are followed to tell folders from files; a broken link is
        listed as a 0-byte file."""
        path = self.resolve_folder(folder)
        with self._lock:
            sftp = self._sftp_client()
            try:
                attrs = sftp.listdir_attr(path)
            except PermissionError:
                raise RemoteError(f"Permesso negato su {path}.")
            except FileNotFoundError:
                raise RemoteError(f"La cartella {path} non esiste su {self.host}.")
            except OSError as e:
                raise RemoteError(f"Impossibile leggere {path}: {e}")
            entries = []
            for a in attrs:
                full = join_path(path, a.filename)
                mode = a.st_mode or 0
                is_link = stat_mod.S_ISLNK(mode)
                if is_link:
                    try:
                        a2 = sftp.stat(full)          # follows the link
                        mode, size, mtime = a2.st_mode or 0, a2.st_size, a2.st_mtime
                    except OSError:
                        mode, size, mtime = 0, 0, a.st_mtime   # broken link
                else:
                    size, mtime = a.st_size, a.st_mtime
                entries.append(RemoteFile(full, int(size or 0), float(mtime or 0),
                                          is_dir=stat_mod.S_ISDIR(mode), is_link=is_link))
        entries.sort(key=lambda f: (not f.is_dir, f.name.lower()))
        return path, entries

    def download(self, remote_path: str, local_path: Path,
                 progress: Callable[[int, int], None] = lambda done, total: None) -> None:
        with self._lock:
            sftp = self._sftp_client()
            local_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = local_path.with_name(local_path.name + ".part")
            try:
                sftp.get(remote_path, str(tmp), callback=progress)
                tmp.replace(local_path)
            except OSError as e:
                tmp.unlink(missing_ok=True)
                raise RemoteError(f"Download di {remote_path} non riuscito: {e}")
            except BaseException:          # cancelled from the progress callback
                tmp.unlink(missing_ok=True)
                raise

    # ------------------------------------------------------------------
    # Follow a log

    def alive(self) -> bool:
        return self._client is not None and self._alive()

    def follow(self, path: str, on_data: Callable[[bytes], None], lines: int = TAIL_LINES,
               stopped: Callable[[], bool] = lambda: False) -> None:
        """Stream `tail -F` of `path` to `on_data(bytes)` until `stopped()`,
        `cancel()` / `close()` or the end of the stream. Meant for a session of
        its own (the stream occupies a channel for as long as it runs)."""
        with self._lock:
            ch = self._client.get_transport().open_session()
            self._channel = ch
            ch.exec_command("sh -c " + shlex.quote(tail_command(path, lines)))
            ch.shutdown_write()
        first = True
        try:
            while not stopped():
                if ch.recv_ready():
                    data = ch.recv(65536)
                    if not data:
                        break
                    if first:
                        first = False
                        if data.startswith(_NOFILE.encode()):
                            raise RemoteError(f"Il file {path} non esiste su {self.host}.")
                    on_data(data)
                    continue
                if ch.closed or (ch.eof_received and not ch.recv_ready()):
                    break
                time.sleep(0.05)
        finally:
            self._channel = None
            try:
                ch.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Single files: look, read, save back

    def stat_file(self, path: str) -> Optional[RemoteFile]:
        """Size and mtime of `path` (links followed); None if it does not exist."""
        with self._lock:
            try:
                a = self._sftp_client().stat(path)
            except FileNotFoundError:
                return None
            except OSError as e:
                raise RemoteError(f"Impossibile leggere {path}: {e}")
        return RemoteFile(path, int(a.st_size or 0), float(a.st_mtime or 0),
                          is_dir=stat_mod.S_ISDIR(a.st_mode or 0))

    def read_bytes(self, path: str, limit: int = MAX_DIFF_BYTES) -> Tuple[bytes, bool]:
        """(first `limit` bytes of `path`, whether the file is bigger)."""
        with self._lock:
            try:
                with self._sftp_client().open(path, "rb") as f:
                    data = f.read(limit + 1)
            except OSError as e:
                raise RemoteError(f"Impossibile leggere {path}: {e}")
        return data[:limit], len(data) > limit

    def names_in(self, folder: str) -> Set[str]:
        """Names in a remote folder (empty if it does not exist yet)."""
        with self._lock:
            try:
                return set(self._sftp_client().listdir(folder))
            except OSError:
                return set()

    def ensure_remote_dirs(self, dirs: Sequence[str]) -> None:
        """Create the remote folders (parents first); existing ones are fine."""
        with self._lock:
            sftp = self._sftp_client()
            for d in sorted(set(dirs), key=lambda p: p.count("/")):
                try:
                    sftp.mkdir(d)
                except OSError:
                    try:
                        if stat_mod.S_ISDIR(sftp.stat(d).st_mode or 0):
                            continue
                    except OSError:
                        pass
                    raise RemoteError(f"Impossibile creare la cartella {d} su {self.host}.")

    def make_folder(self, parent: str, name: str) -> str:
        """Create the folder `name` in `parent` (one level). Returns its path."""
        error = folder_name_error(name)
        if error:
            raise RemoteError(error)
        name = name.strip()
        path = join_path(parent, name)
        with self._lock:
            sftp = self._sftp_client()
            try:
                sftp.stat(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                raise RemoteError(f"Impossibile leggere {path}: {e}")
            else:
                raise RemoteError(f"\"{name}\" esiste già in {parent}.")
            try:
                sftp.mkdir(path, 0o755)
            except PermissionError:
                raise RemoteError(f"Permesso negato su {parent}: la cartella non è "
                                  f"scrivibile con questo utente.")
            except OSError as e:
                raise RemoteError(f"Impossibile creare {path}: {e}")
        return path

    def delete(self, paths: Sequence[str],
               progress: Callable[[int, int, str], None] = lambda done, total, path: None,
               cancelled: Callable[[], bool] = lambda: False) -> DeleteResult:
        """Delete files, links and EMPTY folders, one by one; one failure does
        not stop the others (it is collected in `failed`).

        Never recursive: a folder with something inside is refused. A symbolic
        link is removed itself (lstat, never followed), so the folder or file it
        points to is left alone even when the link is shown as a folder."""
        result = DeleteResult()
        total = len(paths)
        with self._lock:
            sftp = self._sftp_client()
            for i, path in enumerate(paths):
                if cancelled():
                    result.cancelled = True
                    break
                progress(i, total, path)
                reason = delete_refusal(path)
                if reason:
                    result.failed.append((path, reason))
                    continue
                try:
                    mode = sftp.lstat(path).st_mode or 0
                    if stat_mod.S_ISDIR(mode):
                        sftp.rmdir(path)
                    else:
                        sftp.remove(path)
                    result.removed.append(path)
                except FileNotFoundError:
                    result.failed.append((path, "non esiste più sul server"))
                except PermissionError:
                    result.failed.append((path, "permesso negato"))
                except OSError as e:
                    result.failed.append((path, self._why_not_removed(sftp, path, e)))
        progress(total, total, "")
        return result

    @staticmethod
    def _why_not_removed(sftp, path: str, error: Exception) -> str:
        """SFTP just says "Failure" for a non-empty folder: tell it apart."""
        try:
            if stat_mod.S_ISDIR(sftp.lstat(path).st_mode or 0) and sftp.listdir(path):
                return "la cartella non è vuota"
        except OSError:
            pass
        return str(error) or "operazione rifiutata dal server"

    def upload_file(self, local: Path, remote_path: str,
                    progress: Callable[[int, int], None] = lambda done, total: None,
                    backup: bool = True,
                    expect: Optional[Tuple[int, int]] = None) -> str:
        """Send `local` to `remote_path`, bytes untouched. Returns the path of
        the remote backup ('' when there was nothing to back up).

        - `expect` = (size, mtime) of the remote file as it was downloaded:
          if it is different now, RemoteChanged is raised and nothing is
          written (someone else edited it meanwhile).
        - An existing file is first copied to `<file>.bak.<timestamp>` and
          then replaced atomically: the data goes to `<file>.sshcm-part-<ts>`
          beside it, gets the permissions of the original and is renamed over
          it (a symbolic link is followed: the file it points to is replaced,
          not the link). A failure removes the temporary file and leaves the
          original untouched."""
        local = Path(local)
        size = local.stat().st_size
        stamp = time.strftime("%Y%m%d-%H%M%S")
        with self._lock:
            sftp = self._sftp_client()
            try:
                st = sftp.stat(remote_path)
            except FileNotFoundError:
                st = None
            except OSError as e:
                raise RemoteError(f"Impossibile leggere {remote_path}: {e}")
            target = remote_path
            if st is not None:
                if stat_mod.S_ISDIR(st.st_mode or 0):
                    raise RemoteError(f"{remote_path} è una cartella.")
                try:
                    target = sftp.normalize(remote_path)       # follow links
                except OSError:
                    pass
                if expect is not None and (int(st.st_size or 0), int(st.st_mtime or 0)) != (
                        int(expect[0]), int(expect[1])):
                    raise RemoteChanged(
                        f"{remote_path} è cambiato sul server dopo il download "
                        f"(qualcuno l'ha modificato): non è stato sovrascritto.")
            bak = ""
            if st is not None and backup:
                bak = backup_name(target)
                self._backup(sftp, target, bak, int(st.st_size or 0))
            part = f"{target}.sshcm-part-{stamp}"
            try:
                sftp.put(str(local), part, callback=progress, confirm=True)
                if st is not None:
                    sftp.chmod(part, stat_mod.S_IMODE(st.st_mode or 0o644))
                    try:
                        sftp.chown(part, st.st_uid, st.st_gid)   # only works as root
                    except OSError:
                        pass
                try:
                    sftp.posix_rename(part, target)
                except (OSError, AttributeError):
                    self._run(f"mv -f -- {shlex.quote(part)} {shlex.quote(target)}", 60)
                    if sftp.stat(target).st_size != size:
                        raise RemoteError("Il file sul server non ha la dimensione attesa.")
            except PermissionError:
                self._drop_remote(sftp, part)
                raise RemoteError(f"Permesso negato su {posixpath.dirname(target)}: la "
                                  f"cartella non è scrivibile con questo utente.")
            except OSError as e:
                self._drop_remote(sftp, part)
                raise RemoteError(f"Caricamento di {local.name} non riuscito: {e}")
            except BaseException:          # cancelled, or a RemoteError above
                self._drop_remote(sftp, part)
                raise
        return bak

    def _backup(self, sftp, target: str, bak: str, size: int) -> None:
        """Copy `target` to `bak` on the server (cp -p, else through SFTP) and
        check the copy is whole."""
        try:
            self._run(f"cp -p -- {shlex.quote(target)} {shlex.quote(bak)}", 300)
            if sftp.stat(bak).st_size == size:
                return
        except (OSError, RemoteError):
            pass
        self._drop_remote(sftp, bak)
        try:
            with sftp.open(target, "rb") as src, sftp.open(bak, "wb") as dst:
                shutil_copy(src, dst)
            if sftp.stat(bak).st_size == size:
                return
        except OSError as e:
            self._drop_remote(sftp, bak)
            raise RemoteError(f"Backup di {target} non riuscito ({e}): file non modificato.")
        self._drop_remote(sftp, bak)
        raise RemoteError(f"Backup di {target} incompleto: file non modificato.")

    @staticmethod
    def _drop_remote(sftp, path: str) -> None:
        try:
            sftp.remove(path)
        except Exception:
            pass

    def walk(self, folder: str, stopped: Callable[[], bool] = lambda: False
             ) -> Tuple[List[RemoteFile], List[str]]:
        """(files, subfolders) under `folder`, recursively and with absolute
        remote paths. Links to folders are not entered (they may loop); links
        to files are listed with the size of their target."""
        files: List[RemoteFile] = []
        dirs: List[str] = []
        stack = [(folder, 0)]
        while stack:
            if stopped():
                raise TransferCancelled()
            cur, depth = stack.pop()
            _path, entries = self.listdir(cur)
            for e in entries:
                if e.is_dir:
                    if e.is_link or depth >= MAX_WALK_DEPTH:
                        continue
                    dirs.append(e.path)
                    stack.append((e.path, depth + 1))
                else:
                    files.append(e)
            if len(files) > MAX_BULK_FILES:
                raise RemoteError(f"Troppi file in {folder}: il massimo è {MAX_BULK_FILES}.")
        return files, dirs


def shutil_copy(src, dst, chunk: int = 1 << 16) -> None:
    while True:
        data = src.read(chunk)
        if not data:
            return
        dst.write(data)
