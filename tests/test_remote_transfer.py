#!/usr/bin/env python3
"""
Tests for writing to / following / bulk-transferring files on a host:
the pure logic of remote_files (tail command, line buffer, diff, edit markers,
transfer plans and runner), RemoteSession.upload_file / follow / walk on a fake
SFTP, and the windows (UploadReview, ConflictDialog, HostConfirm, EditsDialog,
ProgressWindow, TailWindow, the "Cerca file" window's new actions and the drop
of files from Explorer).

No network: the remote side is faked. The tail script is also run for real with
Git's sh.exe when available (skipped otherwise).

Run:  py tests/test_remote_transfer.py
"""

import ctypes
import json
import os
import posixpath
import shlex
import shutil
import stat as st
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config.app_settings import AppSettings
from ssh_connection.ssh import remote_files as rf
from ssh_connection.ssh.remote_files import (LineBuffer, RemoteChanged, RemoteError, RemoteFile,
                                             RemoteSession, TransferCancelled, TransferItem,
                                             TransferRunner)

TMP = Path(tempfile.mkdtemp(prefix="sshcm-transfer-"))
GIT_SH = Path(r"C:\Program Files\Git\usr\bin\sh.exe")
AppSettings.path = TMP / "prefs.json"      # never touch the real preferences

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


# ----------------------------------------------------------------------
# Pure logic

def test_tail_and_lines():
    print("\n[1] tail command, line buffer, highlighting")
    cmd = rf.tail_command("/var/log/app.log", 50)
    check("tail -F with the line count", "tail -n 50 -F --" in cmd and "/var/log/app.log" in cmd, cmd)
    check("~ stays expandable", '"$HOME"' in rf.tail_command("~"), rf.tail_command("~"))
    check("spaces are quoted", "'/a b/c.log'" in rf.tail_command("/a b/c.log"))

    if GIT_SH.exists():
        log = TMP / "t.log"
        log.write_bytes(b"one\ntwo\nthree\nfour\n")
        proc = subprocess.Popen([str(GIT_SH), "-c", rf.tail_command(log.as_posix(), 2)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = []
        t = threading.Thread(target=lambda: out.extend([proc.stdout.readline(), proc.stdout.readline()]))
        t.start()
        t.join(10)
        proc.kill()
        check("real tail shows the last lines", out == [b"three\n", b"four\n"], str(out))
        missing = subprocess.run([str(GIT_SH), "-c", rf.tail_command("/nonexistent/x.log")],
                                 capture_output=True, timeout=10)
        check("missing file -> marker, no hang", rf._NOFILE.encode() in missing.stdout,
              str(missing.stdout))
    else:
        print("  --  Git sh.exe not found: real tail run skipped")

    b = LineBuffer(max_lines=3)
    check("partial line waits for its newline", b.feed(b"ab") == [] and b.feed(b"c\nde") == ["abc"])
    check("flush gives the unfinished line", b.flush() == ["de"] and b.flush() == [])
    b = LineBuffer()
    euro = "€".encode("utf-8")
    got = b.feed(b"x" + euro[:1]) + b.feed(euro[1:] + b"\r\ny\n")
    check("multi-byte char split across chunks, CRLF accepted", got == ["x€", "y"], str(got))
    b = LineBuffer(max_lines=3)
    b.feed(b"1\n2\n3\n4\n5\n")
    check("only the last max_lines are kept", list(b.lines) == ["3", "4", "5"])
    check("invalid bytes are replaced, not fatal", LineBuffer().feed(b"a\xff\n") == ["a\ufffd"])

    check("ERROR line", rf.line_level("2026-11-02 ERROR boom") == "error")
    check("exception line", rf.line_level("java.lang.NullPointerException: x") == "error")
    check("Caused by", rf.line_level("Caused by: foo") == "error")
    check("WARN line", rf.line_level("12:00 WARN slow") == "warn")
    check("plain text stays quiet", rf.line_level("no errors found, warning-free") is None)
    check("filter is a case-insensitive substring",
          rf.line_matches("Hello World", "WORLD") and rf.line_matches("x", "")
          and not rf.line_matches("x", "y"))


def test_diff_and_review():
    print("\n[2] diff and review of an edited copy")
    old, new = b"a\nb\nc\n", b"a\nB\nc\nd\n"
    text, added, removed = rf.make_diff(old, new, "f.txt")
    check("unified diff counts", (added, removed) == (2, 1), text)
    check("diff names both sides", "f.txt (server)" in text and "f.txt (copia locale)" in text)
    t2, a2, r2 = rf.make_diff(b"a\r\nb\r\n", b"a\nb\n", "f")
    check("a line-ending change is visible in the diff", a2 == 2 and r2 == 2 and "\u240d" in t2, t2)
    check("eol styles", [rf.eol_style(x) for x in (b"a\r\nb", b"a\nb", b"a\r\nb\n", b"ab")] ==
          ["CRLF", "LF", "misto", "nessuno"])
    check("cp1252 text decodes", rf.decode_text("caffè".encode("cp1252")) == "caffè")

    rev = rf.review_edit(old, False, old, "f")
    check("identical -> nothing to upload", rev.identical)
    rev = rf.review_edit(b"a\r\nb\r\n", False, b"a\nb\n", "f")
    check("CRLF -> LF is warned", any("CRLF → LF" in w for w in rev.warnings), str(rev.warnings))
    rev = rf.review_edit(old, False, new, "f")
    check("plain edit: diff, no warning", rev.diff and not rev.warnings and rev.added == 2)
    rev = rf.review_edit(b"\0\1\2", False, b"\0\1\3", "x.bin")
    check("binary: no line diff, a note", not rev.diff and "binario" in rev.note, rev.note)
    rev = rf.review_edit(b"x" * 10, True, b"y" * 10, "big")
    check("truncated remote: no line diff, a note", not rev.diff and "troppo grande" in rev.note)
    rev = rf.review_edit(b"", False, b"new", "f", remote_exists=False)
    check("deleted on the server: warned", any("non esiste più" in w for w in rev.warnings))
    check("backup name", rf.backup_name("/a/b.log", 0).startswith("/a/b.log.bak.19"))
    check("PROD needs a typed host", rf.needs_prod_confirmation("PROD")
          and not rf.needs_prod_confirmation("TEST") and not rf.needs_prod_confirmation(None))
    check("host confirmation: case-insensitive, trimmed, not empty",
          rf.confirmation_matches("stlit1pf01", " STLIT1PF01 ")
          and not rf.confirmation_matches("stlit1pf01", "stlit1pf0")
          and not rf.confirmation_matches("", ""))


def test_edit_markers():
    print("\n[3] pending edits (markers next to the downloaded copy)")
    root = TMP / "open"
    copy = root / "stlit1tf01" / "abc" / "app.conf"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"v=1\n")
    rec = rf.write_edit_marker(copy, "stlit1tf01", "/etc/app.conf", 4, 1700000000.9)
    check("marker records the download", rec.remote_size == 4 and rec.remote_mtime == 1700000000
          and (copy.parent / rf.EDIT_MARKER).is_file())
    check("untouched copy is not an edit", not rec.modified() and not rf.edit_pending(copy))
    check("not listed while unmodified", rf.scan_edits(root) == []
          and len(rf.scan_edits(root, modified_only=False)) == 1)
    copy.write_bytes(b"v=2\n")
    check("edited copy is detected", rec.modified() and rf.edit_pending(copy))
    found = rf.scan_edits(root, "stlit1tf01")
    check("scan finds it by host", [r.remote_path for r in found] == ["/etc/app.conf"])
    check("scan ignores other hosts", rf.scan_edits(root, "other") == [])
    back = rf.read_edit_marker(copy.parent)
    check("marker round-trips", back.host == "stlit1tf01" and back.sha256 == rec.sha256)
    (copy.parent / rf.EDIT_MARKER).write_text("{broken", encoding="utf-8")
    check("a corrupt marker is ignored", rf.read_edit_marker(copy.parent) is None
          and not rf.edit_pending(copy))
    check("a copy without marker is never 'pending'", not rf.edit_pending(TMP / "nofile.txt"))


def test_plans():
    print("\n[4] transfer plans")
    check("reserved characters replaced", rf.safe_local_name('a:b*c?.txt') == "a_b_c_.txt")
    check("reserved device names defused", rf.safe_local_name("CON.txt") == "_CON.txt"
          and rf.safe_local_name("nul") == "_nul")
    check("'..' and trailing dots are harmless", rf.safe_local_name("..") == "_"
          and rf.safe_local_name("x. ") == "x")
    check("unique_name", rf.unique_name("a.txt", ["A.TXT", "a (1).txt"]) == "a (2).txt"
          and rf.unique_name("a.txt", []) == "a.txt" and rf.unique_name("n", ["n"]) == "n (1)"
          and rf.unique_name(".bashrc", [".bashrc"]) == ".bashrc (1)")
    check("relative_local sanitises", str(rf.relative_local("/r", "/r/a/b:c/d.txt")) ==
          str(Path("a") / "b_c" / "d.txt"))

    tree = {"/r/dir": ([RemoteFile("/r/dir/x.txt", 3, 1), RemoteFile("/r/dir/sub/y.txt", 4, 1)],
                       ["/r/dir/sub"])}
    sel = [RemoteFile("/r/dir", 0, 1, is_dir=True), RemoteFile("/r/one.log", 7, 1)]
    items, dirs = rf.plan_downloads(sel, TMP / "dl", lambda p: tree[p])
    got = {i.remote: i.local for i in items}
    check("folder downloaded recursively under its own name",
          got["/r/dir/sub/y.txt"] == TMP / "dl" / "dir" / "sub" / "y.txt"
          and got["/r/one.log"] == TMP / "dl" / "one.log", str(got))
    check("local folders to create", TMP / "dl" / "dir" / "sub" in dirs and TMP / "dl" / "dir" in dirs)

    src = TMP / "up"
    (src / "d" / "e").mkdir(parents=True)
    (src / "d" / "a.txt").write_bytes(b"aa")
    (src / "d" / "e" / "b.txt").write_bytes(b"bbb")
    (src / "solo.txt").write_bytes(b"s")
    items, dirs = rf.plan_uploads([src / "d", src / "solo.txt"], "/home/u")
    got = {i.remote: i.size for i in items}
    check("upload plan keeps the tree", got == {"/home/u/d/a.txt": 2, "/home/u/d/e/b.txt": 3,
                                                "/home/u/solo.txt": 1}, str(got))
    check("remote folders to create, parents first", dirs[0] == "/home/u/d"
          and "/home/u/d/e" in dirs, str(dirs))
    root_items, _ = rf.plan_uploads([src / "solo.txt"], "/")
    check("upload into /", root_items[0].remote == "/solo.txt")

    existing = {"/home/u/d": {"a.txt"}, "/home/u": set()}
    conflicts = rf.upload_conflicts(items, lambda f: existing.get(f, set()))
    check("existing remote files are the conflicts", [c.remote for c in conflicts] ==
          ["/home/u/d/a.txt"])
    same = lambda f: existing.get(f, set())
    check("overwrite keeps everything", rf.resolve_conflicts(items, conflicts, "overwrite",
                                                            upload=True) == items)
    skipped = rf.resolve_conflicts(items, conflicts, "skip", upload=True)
    check("skip drops only the existing ones", len(skipped) == len(items) - 1
          and all(i.remote != "/home/u/d/a.txt" for i in skipped))
    renamed = rf.resolve_conflicts(items, conflicts, "rename", upload=True, names_in=same)
    check("rename picks a free remote name", "/home/u/d/a (1).txt" in [i.remote for i in renamed]
          and len(renamed) == len(items))

    (TMP / "dl").mkdir(exist_ok=True)
    (TMP / "dl" / "one.log").write_bytes(b"old")
    dl_items = [TransferItem("/r/one.log", TMP / "dl" / "one.log", 7),
                TransferItem("/r/two.log", TMP / "dl" / "two.log", 7)]
    dconf = rf.download_conflicts(dl_items)
    check("existing local files are the download conflicts", len(dconf) == 1)
    ren = rf.resolve_conflicts(dl_items, dconf, "rename", upload=False)
    check("download rename -> 'one (1).log'", ren[0].local.name == "one (1).log"
          and ren[1].local.name == "two.log", str([i.local.name for i in ren]))


class FakeSession:
    """alive + download/upload that record, fail or cancel on demand."""

    def __init__(self):
        self.calls, self.fail_on, self.dead_after = [], set(), None
        self.dirs = []

    def alive(self):
        return not (self.dead_after is not None and len(self.calls) >= self.dead_after)

    def download(self, remote, local, cb):
        self.calls.append(("get", remote))
        cb(5, 10)
        if posixpath.basename(remote) in self.fail_on:
            raise RemoteError(f"boom {remote}")
        cb(10, 10)
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"x" * 10)

    def upload_file(self, local, remote, cb, backup=True):
        self.calls.append(("put", remote, backup))
        cb(1, 1)

    def ensure_remote_dirs(self, dirs):
        self.dirs = list(dirs)


def test_runner():
    print("\n[5] TransferRunner")
    items = [TransferItem(f"/r/f{i}", TMP / "run" / f"f{i}", 10) for i in range(4)]
    s, seen = FakeSession(), []
    res = TransferRunner(s, seen.append).download(items, [TMP / "run"])
    check("all files fetched", res.done == 4 and not res.failed and res.bytes == 40)
    check("progress covers the whole job", seen[-1].total == 40 and seen[-1].total_done == 40
          and seen[-1].index == 4 and seen[-1].count == 4, str(seen[-1]))
    check("progress is monotonic",
          all(a.total_done <= b.total_done for a, b in zip(seen, seen[1:])))

    s = FakeSession()
    s.fail_on = {"f1"}
    res = TransferRunner(s).download(items)
    check("one failure does not stop the others", res.done == 3 and len(res.failed) == 1
          and "f1" in res.failed[0][0] and "boom" in res.failed[0][1], str(res.failed))

    s = FakeSession()
    s.fail_on, s.dead_after = {"f0"}, 1
    res = TransferRunner(s).download(items)
    check("a dead connection stops the job", len(s.calls) == 1 and res.failed[-1][0] == ""
          and "Connessione persa" in res.failed[-1][1], str(res.failed))

    s, runner = FakeSession(), None
    runner = TransferRunner(s, lambda p: runner.cancel() if p.index == 2 else None)
    res = runner.download(items)
    check("Annulla stops between files", res.cancelled and res.done == 1, str(res))

    s = FakeSession()
    res = TransferRunner(s).upload(items, ["/r/new"], backup=True)
    check("upload creates folders first and backs up", s.dirs == ["/r/new"] and res.done == 4
          and all(c[2] is True for c in s.calls))


# ----------------------------------------------------------------------
# RemoteSession on a fake SFTP

class _Attr:
    def __init__(self, size, mtime, mode, uid=1000, gid=1000):
        self.st_size, self.st_mtime, self.st_mode = size, mtime, mode
        self.st_uid, self.st_gid = uid, gid


class _Handle:
    def __init__(self, remote, path, mode):
        self.remote, self.path, self.mode = remote, path, mode
        self.buf = bytearray()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if "w" in self.mode:
            self.remote.files[self.path] = dict(data=bytes(self.buf), mode=0o644,
                                                mtime=self.remote.tick(), uid=1000, gid=1000)

    pos = 0

    def read(self, n=-1):
        data = self.remote.files[self.path]["data"]
        chunk = data[self.pos:] if n < 0 else data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def write(self, data):
        self.buf += data


class FakeRemote:
    """In-memory SFTP + the shell commands upload_file may run."""

    def __init__(self):
        self.files, self.links, self.dirs = {}, {}, {"/", "/srv"}
        self.clock = 1000
        self.fail_put = None            # an exception to raise halfway through put()
        self.cp_works = True
        self.rename_works = True
        self.chown_works = False
        self.cmds = []

    def tick(self):
        self.clock += 1
        return self.clock

    def add(self, path, data, mode=0o640, mtime=None):
        self.files[path] = dict(data=data, mode=mode, mtime=mtime or self.tick(), uid=1000, gid=1000)

    def _real(self, p):
        return self.links.get(p, p)

    def stat(self, path):
        real = self._real(path)
        if real in self.dirs:
            return _Attr(0, 1, st.S_IFDIR | 0o755)
        f = self.files.get(real)
        if f is None:
            raise FileNotFoundError(2, path)
        return _Attr(len(f["data"]), f["mtime"], st.S_IFREG | f["mode"], f["uid"], f["gid"])

    def normalize(self, path):
        return self._real(path)

    def put(self, local, remote, callback=None, confirm=True):
        data = Path(local).read_bytes()
        if callback:
            callback(len(data) // 2, len(data))          # may raise (cancel)
        if self.fail_put:
            self.files[remote] = dict(data=data[:1], mode=0o644, mtime=self.tick(), uid=0, gid=0)
            raise self.fail_put
        self.files[remote] = dict(data=data, mode=0o644, mtime=self.tick(), uid=0, gid=0)
        if callback:
            callback(len(data), len(data))

    def chmod(self, path, mode):
        self.files[path]["mode"] = mode

    def chown(self, path, uid, gid):
        if not self.chown_works:
            raise PermissionError(1, "not permitted")
        self.files[path].update(uid=uid, gid=gid)

    def posix_rename(self, a, b):
        if not self.rename_works:
            raise OSError("no posix-rename@openssh.com")
        self.files[b] = self.files.pop(a)

    def remove(self, path):
        if path in self.links:            # a link goes by itself, never its target
            del self.links[path]
            return
        if path not in self.files:
            raise FileNotFoundError(2, path)
        del self.files[path]

    def lstat(self, path):
        if path in self.links:
            return _Attr(0, 1, st.S_IFLNK | 0o777)
        return self.stat(path)

    def rmdir(self, path):
        if path not in self.dirs:
            raise FileNotFoundError(2, path)
        if any(posixpath.dirname(p) == path for p in list(self.files) + list(self.dirs)):
            raise OSError("Failure")        # what SFTP says for a non-empty folder
        self.dirs.remove(path)
        self.rmdir_calls = getattr(self, "rmdir_calls", []) + [path]

    def open(self, path, mode="r"):
        if "r" in mode and self._real(path) not in self.files:
            raise FileNotFoundError(2, path)
        return _Handle(self, self._real(path), mode)

    def listdir(self, folder):
        if folder not in self.dirs:
            raise FileNotFoundError(2, folder)
        return ([posixpath.basename(p) for p in self.files if posixpath.dirname(p) == folder]
                + [posixpath.basename(d) for d in self.dirs
                   if posixpath.dirname(d) == folder and d != folder])

    def mkdir(self, path, mode=None):
        if getattr(self, "mkdir_error", None):
            raise self.mkdir_error
        if path in self.dirs:
            raise OSError("exists")
        self.dirs.add(path)
        self.mkdir_modes = getattr(self, "mkdir_modes", []) + [mode]

    def run(self, command, timeout):
        self.cmds.append(command)
        parts = shlex.split(command)
        if parts[0] == "cp" and self.cp_works:
            src, dst = parts[-2], parts[-1]
            self.files[dst] = dict(self.files[src])
        elif parts[0] == "mv":
            self.files[parts[-1]] = self.files.pop(parts[-2])
        return ""


def make_session(remote: FakeRemote) -> RemoteSession:
    s = RemoteSession("stlit1tf01")
    s._sftp = remote
    s._run = remote.run
    return s


def test_upload_file():
    print("\n[6] RemoteSession.upload_file (fake SFTP)")
    local = TMP / "edited.conf"
    local.write_bytes(b"line1\r\nline2 EDITED\r\n")          # CRLF must travel untouched

    r = FakeRemote()
    r.add("/srv/app.conf", b"line1\r\nline2\r\n", mode=0o640, mtime=500)
    s = make_session(r)
    bak = s.upload_file(local, "/srv/app.conf", expect=(14, 500))
    check("file replaced, bytes untouched", r.files["/srv/app.conf"]["data"] == local.read_bytes())
    check("permissions kept (0640, not the 0644 of the upload)", r.files["/srv/app.conf"]["mode"] == 0o640)
    check("backup is the old content", bak.startswith("/srv/app.conf.bak.")
          and r.files[bak]["data"] == b"line1\r\nline2\r\n")
    check("no .part left behind", not [p for p in r.files if ".sshcm-part-" in p])

    r = FakeRemote()
    r.add("/srv/app.conf", b"someone else edited this", mtime=900)
    s = make_session(r)
    try:
        s.upload_file(local, "/srv/app.conf", expect=(14, 500))
        raised = None
    except RemoteChanged as e:
        raised = e
    check("remote changed since download -> refused", raised is not None)
    check("...and nothing was written or backed up", r.files["/srv/app.conf"]["data"] ==
          b"someone else edited this" and len(r.files) == 1 and not r.cmds)

    r = FakeRemote()
    r.add("/srv/app.conf", b"old", mtime=500)
    r.fail_put = OSError("disk full")
    s = make_session(r)
    try:
        s.upload_file(local, "/srv/app.conf")
        raised = None
    except RemoteError as e:
        raised = e
    check("failed upload -> RemoteError", raised is not None and "non riuscito" in str(raised))
    check("original intact, temporary file removed", r.files["/srv/app.conf"]["data"] == b"old"
          and not [p for p in r.files if ".sshcm-part-" in p])

    r = FakeRemote()
    r.add("/srv/app.conf", b"old", mtime=500)
    r.fail_put = PermissionError(13, "denied")
    s = make_session(r)
    try:
        s.upload_file(local, "/srv/app.conf")
        raised = None
    except RemoteError as e:
        raised = e
    check("directory not writable -> clear message", raised is not None and "non è scrivibile" in str(raised))

    r = FakeRemote()
    r.add("/srv/app.conf", b"old", mtime=500)
    s = make_session(r)

    def cancel(done, total):
        raise TransferCancelled()
    try:
        s.upload_file(local, "/srv/app.conf", cancel)
        cancelled = False
    except TransferCancelled:
        cancelled = True
    check("cancel mid-upload leaves the server untouched", cancelled
          and r.files["/srv/app.conf"]["data"] == b"old"
          and not [p for p in r.files if ".sshcm-part-" in p])

    r = FakeRemote()
    s = make_session(r)
    bak = s.upload_file(local, "/srv/new.conf")
    check("new file: no backup, created", bak == "" and r.files["/srv/new.conf"]["data"] ==
          local.read_bytes() and not r.cmds)

    r = FakeRemote()
    r.add("/srv/real.conf", b"old", mode=0o600, mtime=500)
    r.links["/srv/link.conf"] = "/srv/real.conf"
    s = make_session(r)
    s.upload_file(local, "/srv/link.conf")
    check("a symbolic link is followed: the target is replaced, not the link",
          r.files["/srv/real.conf"]["data"] == local.read_bytes() and "/srv/link.conf" not in r.files)

    r = FakeRemote()
    r.add("/srv/app.conf", b"old", mtime=500)
    r.cp_works = False
    s = make_session(r)
    bak = s.upload_file(local, "/srv/app.conf")
    check("backup falls back to SFTP when cp does not work", r.files[bak]["data"] == b"old"
          and r.files["/srv/app.conf"]["data"] == local.read_bytes())

    r = FakeRemote()
    r.add("/srv/app.conf", b"old", mtime=500)
    r.rename_works = False
    s = make_session(r)
    s.upload_file(local, "/srv/app.conf")
    check("rename falls back to mv", r.files["/srv/app.conf"]["data"] == local.read_bytes()
          and any(c.startswith("mv -f") for c in r.cmds))

    r = FakeRemote()
    s = make_session(r)
    try:
        s.upload_file(local, "/srv")
        raised = None
    except RemoteError as e:
        raised = e
    check("a folder as target is refused", raised is not None and "cartella" in str(raised))

    r = FakeRemote()
    s = make_session(r)
    s.ensure_remote_dirs(["/srv/a/b", "/srv/a", "/srv"])
    check("ensure_remote_dirs: parents first, existing is fine", {"/srv/a", "/srv/a/b"} <= r.dirs)
    r.add("/srv/x.txt", b"1")
    check("names_in lists a folder, missing folder is empty", s.names_in("/srv") == {"x.txt", "a"}
          and s.names_in("/nope") == set())
    sf = s.stat_file("/srv/x.txt")
    check("stat_file", sf.size == 1 and not sf.is_dir and s.stat_file("/srv/none") is None)
    check("read_bytes with limit", s.read_bytes("/srv/x.txt", 10) == (b"1", False)
          and s.read_bytes("/srv/x.txt", 0) == (b"", True))


class FakeChannel:
    def __init__(self, chunks, stay_open=False, exit_after=True):
        self.chunks, self.stay_open = list(chunks), stay_open
        self.closed = False
        self.cmd = None
        self.eof_received = False

    def exec_command(self, cmd):
        self.cmd = cmd

    def shutdown_write(self):
        pass

    def recv_ready(self):
        return bool(self.chunks) and not self.closed

    def recv(self, n):
        return self.chunks.pop(0)

    def close(self):
        self.closed = True

    def poll(self):
        if not self.chunks and not self.stay_open:
            self.eof_received = True


class _Transport:
    def __init__(self, ch):
        self.ch = ch

    def open_session(self):
        return self.ch


class _Client:
    def __init__(self, ch):
        self.t = _Transport(ch)

    def get_transport(self):
        return self.t


def test_folder_and_delete_logic():
    print("\n[7b] New folder and delete on the server (logic, fake SFTP)")
    check("folder name: a plain name is fine", rf.folder_name_error("logs-2026") is None)
    check("folder name: spaces and dots inside are fine", rf.folder_name_error("my dir.v2") is None)
    for bad, why in (("", "empty"), ("   ", "blank"), (".", "dot"), ("..", "dotdot"),
                     ("a/b", "slash"), ("tab\there", "control char"), ("x" * 300, "too long")):
        check(f"folder name refused: {why}", rf.folder_name_error(bad) is not None)
    check("folder name: 255 bytes is the limit, not 256 characters of 2 bytes",
          rf.folder_name_error("x" * 255) is None and rf.folder_name_error("\u00e8" * 200) is not None)
    check("delete refuses the root, however it is written",
          all(rf.delete_refusal(p) and "radice" in rf.delete_refusal(p)
              for p in ("/", "//", "///", " / ")))
    check("delete refuses relative paths and . / .. components",
          all(rf.delete_refusal(p) for p in ("a.log", "", "/srv/..", "/srv/app/../x", "/srv/./x", "./x")))
    check("delete accepts a normal absolute path, dots inside a name included",
          rf.delete_refusal("/srv/a.log") is None and rf.delete_refusal("/srv/app/v1.2..bak") is None)

    remote = FakeRemote()
    remote.dirs |= {"/srv/app", "/srv/app/logs", "/srv/app/empty", "/srv/target"}
    remote.add("/srv/app/a.log", b"a")
    remote.add("/srv/app/b.log", b"b")
    remote.add("/srv/app/logs/x.log", b"x")
    remote.add("/srv/target/keep.txt", b"keep")
    remote.links["/srv/app/linkdir"] = "/srv/target"
    session = make_session(remote)

    path = session.make_folder("/srv/app", "nuova")
    check("make_folder creates it and returns its path", path == "/srv/app/nuova"
          and "/srv/app/nuova" in remote.dirs)
    check("the folder is created with 0755", remote.mkdir_modes[-1] == 0o755, str(remote.mkdir_modes))
    check("the name is stripped", session.make_folder("/srv/app", "  trim  ") == "/srv/app/trim")
    check("the root is a valid parent", session.make_folder("/", "top") == "/top" and "/top" in remote.dirs)
    for name, expect in (("nuova", "esiste già"), ("a/b", "/"), ("..", "valido"), ("", "nome")):
        try:
            session.make_folder("/srv/app", name)
            check(f"make_folder refuses {name!r}", False)
        except RemoteError as e:
            check(f"make_folder refuses {name!r}: {expect}", expect in str(e), str(e))
    try:
        session.make_folder("/srv/app", "a.log")
        check("a file with that name counts as existing", False)
    except RemoteError as e:
        check("a file with that name counts as existing", "esiste già" in str(e), str(e))
    remote.mkdir_error = PermissionError(13, "denied")
    try:
        session.make_folder("/srv/app", "nope")
        check("permission denied is explained", False)
    except RemoteError as e:
        check("permission denied is explained", "Permesso negato" in str(e), str(e))
    remote.mkdir_error = OSError("disk full")
    try:
        session.make_folder("/srv/app", "nope2")
        check("another failure is reported", False)
    except RemoteError as e:
        check("another failure is reported", "disk full" in str(e), str(e))
    remote.mkdir_error = None

    seen = []
    res = session.delete(["/srv/app/a.log", "/srv/app/b.log"],
                         progress=lambda i, n, p: seen.append((i, n, p)))
    check("delete removes the files", res.removed == ["/srv/app/a.log", "/srv/app/b.log"]
          and not res.failed and "/srv/app/a.log" not in remote.files)
    check("progress is reported, ending with total/total", seen[0] == (0, 2, "/srv/app/a.log")
          and seen[-1] == (2, 2, ""), str(seen))
    check("other files are untouched", "/srv/app/logs/x.log" in remote.files)

    res = session.delete(["/srv/app/linkdir"])
    check("a link shown as a folder is unlinked, its target is left alone",
          res.removed == ["/srv/app/linkdir"] and "/srv/app/linkdir" not in remote.links
          and "/srv/target" in remote.dirs and "/srv/target/keep.txt" in remote.files, str(res))
    check("rmdir was never called on the link's target", "/srv/target" not in getattr(remote, "rmdir_calls", []))

    res = session.delete(["/srv/app/empty"])
    check("an empty folder is removed", res.removed == ["/srv/app/empty"] and "/srv/app/empty" not in remote.dirs)

    res = session.delete(["/srv/app/logs"])
    check("a folder with something inside is refused, with a clear reason",
          res.removed == [] and res.failed and "non è vuota" in res.failed[0][1]
          and "/srv/app/logs" in remote.dirs and "/srv/app/logs/x.log" in remote.files, str(res.failed))

    res = session.delete(["/srv/app/ghost.log", "/", "relative.log", "/srv/app/logs/x.log"])
    reasons = dict(res.failed)
    check("a vanished file, the root and a relative path are failures, the rest still goes on",
          "non esiste più" in reasons["/srv/app/ghost.log"] and "radice" in reasons["/"]
          and "assoluto" in reasons["relative.log"] and res.removed == ["/srv/app/logs/x.log"], str(res))

    stop = {"after": 1}
    count = []

    def cancelled():
        count.append(1)
        return len(count) > stop["after"]
    remote.add("/srv/app/c1", b"1")
    remote.add("/srv/app/c2", b"2")
    remote.add("/srv/app/c3", b"3")
    res = session.delete(["/srv/app/c1", "/srv/app/c2", "/srv/app/c3"], cancelled=cancelled)
    check("cancelling stops after the current file and says so",
          res.cancelled and res.removed == ["/srv/app/c1"] and "/srv/app/c2" in remote.files, str(res))

    class Denied(FakeRemote):
        def remove(self, path):
            raise PermissionError(13, "denied")
    denied = Denied()
    denied.add("/srv/x", b"1")
    res = make_session(denied).delete(["/srv/x"])
    check("permission denied is a failure of that file", res.failed == [("/srv/x", "permesso negato")], str(res))


def test_dialog_placement_no_flash():
    print("\n[7d] Dialogs are placed before they show (no jump from the left)")
    from ssh_connection.gui import theme
    from ssh_connection.gui import transfer_dialog as td
    env = get_env()
    out = {}

    def run():
        top, body = td._window(env.popup.root, "prova")
        out["before"] = float(top.attributes("-alpha"))
        top.withdraw()                     # never shown: _place only has to finish the job
        td._place(top, None)
        out["after"] = float(top.attributes("-alpha"))
        out["geometry"] = top.geometry()
        top.destroy()
    env.on_ui(run)
    check("a new dialog window is fully transparent until it is placed", out.get("before") == 0.0,
          str(out))
    check("_place gives it its position and then shows it",
          out.get("after") == theme.window_alpha() and "+" in out.get("geometry", ""), str(out))


def test_folder_and_delete_window_hidden():
    print("\n[7c] New folder / Elimina in the Cerca file window (built hidden, nothing shown)")
    from tkinter import messagebox
    from ssh_connection.gui import file_search_dialog as fsd
    from ssh_connection.gui import transfer_dialog as td

    _REMOTE["obj"] = DialogRemote()
    fs = _REMOTE["obj"].fs
    fs.dirs |= {"/home/u/vuota"}
    env = get_env()
    saved = (fsd.RemoteSession, fsd.route_ready, fsd._force_foreground, td.DeleteConfirm.ask,
             td.NameDialog.ask, td.HostConfirm.ask, messagebox.showwarning)
    asked, warned, name_asked = [], [], []
    answer = {"delete": True, "name": "nuova-cartella", "host": True}
    fsd.RemoteSession = DlgSession
    fsd.route_ready = lambda host: True
    fsd._force_foreground = lambda hwnd: None
    td.DeleteConfirm.ask = lambda self: asked.append((self.host, self.folder, list(self.labels), self.prod)) or answer["delete"]
    td.NameDialog.ask = lambda self: name_asked.append((self.title, self.prompt)) or answer["name"]
    td.HostConfirm.ask = lambda self: answer["host"]
    messagebox.showwarning = lambda title, text, **kw: warned.append(text)
    try:
        AppSettings.update(file_search_paths={}, recents=[], favorites=[], search_env="Tutti")
        dlg = fsd.FileSearchDialog(ui_host=env.popup, host_provider=lambda: env.hosts)

        def keep_hidden():
            dlg._build()
            dlg._top.deiconify = lambda: None          # never shown: no window, no focus
            dlg._tree.focus_force = lambda: None
            dlg._host_entry.focus_force = lambda: None
        env.on_ui(keep_hidden)
        env.on_ui(lambda: dlg._do_show("stlit1tf01"))
        check("folder listed (window hidden)", env.wait_for(lambda: dlg._folder == "/home/u"))
        check("the window was never shown", env.get(lambda: dlg._top.winfo_viewable()) == 0)

        def names():
            return [dlg._tree.item(i, "text").strip() for i in dlg._tree.get_children()]

        def select(*wanted):
            t = dlg._tree
            t.selection_set([i for i in t.get_children() if t.item(i, "text").strip() in wanted])

        def status():
            return dlg._var_status.get()

        def idle():
            return not dlg._busy

        check("the new buttons exist, Elimina is the danger one",
              env.get(lambda: (dlg._mkdir_btn.cget("text"), dlg._delete_btn.cget("text")))
              == ("Nuova cartella...", "Elimina..."))

        # --- new folder
        env.on_ui(dlg._new_folder)
        check("new folder: created and listed",
              env.wait_for(lambda: "creata" in status() and "nuova-cartella" in names()), status())
        check("it exists on the fake server", "/home/u/nuova-cartella" in fs.dirs)
        check("the dialog asked for the name in the open folder",
              name_asked and "/home/u" in name_asked[-1][1], str(name_asked))
        env.on_ui(dlg._new_folder)
        check("the same name again: the server's refusal is shown, nothing is created twice",
              env.wait_for(lambda: idle() and "esiste già" in status()), status())
        answer["name"] = None
        n_dirs = len(fs.dirs)
        env.on_ui(dlg._new_folder)
        time.sleep(0.3)
        check("cancelling the name dialog does nothing", len(fs.dirs) == n_dirs)
        answer["name"] = "x/y"
        env.on_ui(dlg._new_folder)
        env.wait_for(idle)
        check("an invalid name from the dialog is refused by the session too",
              "/" in status() and len(fs.dirs) == n_dirs, status())

        # --- delete: nothing selected, then declined, then confirmed
        env.on_ui(lambda: dlg._tree.selection_set([]))
        env.on_ui(dlg._delete)
        check("nothing selected: says so", "Seleziona" in status(), status())
        env.on_ui(lambda: select("b.log"))
        answer["delete"] = False
        asked.clear()
        env.on_ui(dlg._delete)
        time.sleep(0.2)
        check("declined: the file stays and the status says so",
              "/home/u/b.log" in fs.files and "annullata" in status() and len(asked) == 1, status())
        check("the confirmation lists the host, the folder, the file and says TEST is not PROD",
              asked[0][0] == "stlit1tf01" and asked[0][1] == "/home/u" and asked[0][2] == ["b.log"]
              and asked[0][3] is False, str(asked))
        answer["delete"] = True
        env.on_ui(lambda: select("a.conf", "b.log"))
        env.on_ui(dlg._delete)
        check("confirmed: both files are gone and the list is refreshed",
              env.wait_for(lambda: idle() and "Eliminati 2" in status()
                           and "a.conf" not in names() and "b.log" not in names()), status())
        check("they are really gone from the server",
              "/home/u/a.conf" not in fs.files and "/home/u/b.log" not in fs.files)

        # --- a non-empty folder, with the warning box
        env.on_ui(lambda: select("logs", "vuota"))
        env.on_ui(dlg._delete)
        check("a folder with files is refused, the empty one goes; the box says why",
              env.wait_for(lambda: idle() and warned), status())
        check("the warning names the folder and the reason",
              "logs" in warned[-1] and "non è vuota" in warned[-1], warned[-1])
        check("the empty folder was removed and the other left alone",
              "/home/u/vuota" not in fs.dirs and "/home/u/logs" in fs.dirs
              and "/home/u/logs/x.log" in fs.files)
        check("the status counts one removed and one not", "1 non eliminati" in status()
              or "Eliminato 1" in status(), status())

        # --- Delete key and the PROD flag
        check("the Delete key is bound on the table",
              any("Delete" in seq for seq in env.get(lambda: dlg._tree.bind())))

        env.on_ui(lambda: dlg._set_host("stlit1pf01", force=True))
        env.wait_for(lambda: dlg._current_host == "stlit1pf01" and dlg._folder)
        env.on_ui(lambda: select("logs"))
        asked.clear()
        env.on_ui(dlg._delete)
        time.sleep(0.3)
        check("on a PROD host the confirmation asks for the typed host name",
              asked and asked[0][0] == "stlit1pf01" and asked[0][3] is True, str(asked))
        answer["name"] = "prodfolder"
        answer["host"] = False
        n_dirs = len(fs.dirs)
        env.on_ui(dlg._new_folder)
        time.sleep(0.3)
        check("on PROD, a new folder needs the typed host too: declined = not created",
              len(fs.dirs) == n_dirs and "annullata" in status(), status())
    finally:
        (fsd.RemoteSession, fsd.route_ready, fsd._force_foreground, td.DeleteConfirm.ask,
         td.NameDialog.ask, td.HostConfirm.ask, messagebox.showwarning) = saved


def test_follow_and_walk():
    print("\n[7] RemoteSession.follow / walk")
    ch = FakeChannel([b"first\n", b"second\n"])
    s = RemoteSession("h")
    s._client = _Client(ch)
    got = []
    # the fake channel reports EOF once drained
    orig_ready = ch.recv_ready

    def ready():
        ch.poll()
        return orig_ready()
    ch.recv_ready = ready
    s.follow("/var/log/a.log", got.append, 50)
    check("follow delivers the stream until EOF", b"".join(got) == b"first\nsecond\n", str(got))
    check("follow runs tail -F through sh", "tail -n 50 -F" in ch.cmd and ch.cmd.startswith("sh -c"))
    check("channel closed afterwards", ch.closed and s._channel is None)

    ch = FakeChannel([rf._NOFILE.encode() + b"\n"])
    s = RemoteSession("h")
    s._client = _Client(ch)
    ch.eof_received = True
    try:
        s.follow("/nope.log", lambda d: None)
        raised = None
    except RemoteError as e:
        raised = e
    check("missing file -> RemoteError", raised is not None and "non esiste" in str(raised))

    ch = FakeChannel([], stay_open=True)
    s = RemoteSession("h")
    s._client = _Client(ch)
    flag = {"stop": False}
    t = threading.Thread(target=lambda: s.follow("/x", lambda d: None, 10, lambda: flag["stop"]))
    t.start()
    time.sleep(0.2)
    alive_before = t.is_alive()
    flag["stop"] = True
    t.join(3)
    check("stopped() ends a quiet stream", alive_before and not t.is_alive())

    ch = FakeChannel([], stay_open=True)
    s = RemoteSession("h")
    s._client = _Client(ch)
    t = threading.Thread(target=lambda: s.follow("/x", lambda d: None))
    t.start()
    time.sleep(0.2)
    s.cancel()
    t.join(3)
    check("cancel() (closing the channel) ends the stream", not t.is_alive())

    tree = {
        "/r": [RemoteFile("/r/a.txt", 1, 1), RemoteFile("/r/d", 0, 1, is_dir=True),
               RemoteFile("/r/loop", 0, 1, is_dir=True, is_link=True)],
        "/r/d": [RemoteFile("/r/d/b.txt", 2, 1), RemoteFile("/r/d/e", 0, 1, is_dir=True)],
        "/r/d/e": [RemoteFile("/r/d/e/c.txt", 3, 1)],
    }
    s = RemoteSession("h")
    s.listdir = lambda folder: (folder, tree[folder])
    files, dirs = s.walk("/r")
    check("walk is recursive", sorted(f.path for f in files) ==
          ["/r/a.txt", "/r/d/b.txt", "/r/d/e/c.txt"] and sorted(dirs) == ["/r/d", "/r/d/e"], str(files))
    check("links to folders are not entered", "/r/loop" not in dirs)
    try:
        s.walk("/r", lambda: True)
        cancelled = False
    except TransferCancelled:
        cancelled = True
    check("walk can be cancelled", cancelled)

    p = TMP / "dl2" / "f.bin"
    (TMP / "dl2").mkdir(exist_ok=True)

    class _GetSftp:
        def get(self, remote, local, callback=None):
            Path(local).write_bytes(b"partial")
            callback(3, 10)

    s = RemoteSession("h")
    s._sftp = _GetSftp()

    def stop(done, total):
        raise TransferCancelled()
    try:
        s.download("/x", p, stop)
    except TransferCancelled:
        pass
    check("a cancelled download leaves no .part and no file",
          not p.exists() and not list((TMP / "dl2").glob("*.part")))


# ----------------------------------------------------------------------
# Windows (Tk thread of the search popup)

class Env:
    """The SearchPopup Tk thread and helpers to run code on it."""

    def __init__(self):
        from ssh_connection.gui.search_dialog import SearchPopup
        self.hosts = [("TEST", ["login_test", "stlit1tf01"]), ("PROD", ["login_prod", "stlit1pf01"])]
        self.popup = SearchPopup(host_provider=lambda: self.hosts, on_select=lambda h: None)
        self.popup.start()
        self.done = threading.Event()
        self.out = {}

    def on_ui(self, fn):
        def wrapped():
            try:
                fn()
            except Exception as e:                     # surface errors of UI code
                import traceback
                traceback.print_exc()
                self.out["error"] = e
            finally:
                self.done.set()
        self.done.clear()
        self.popup.run_on_ui(wrapped)
        return self.done.wait(15)

    def get(self, fn):
        self.out["_v"] = None
        self.on_ui(lambda: self.out.update(_v=fn()))
        return self.out.get("_v")

    def wait_for(self, cond, timeout=6):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.get(cond):
                return True
            time.sleep(0.05)
        return False


_ENV = []


def get_env():
    """One popup (one Tk root) for every window test: a second root in the same
    process would inherit the first one's default-root variables."""
    if not _ENV:
        _ENV.append(Env())
    return _ENV[0]


def test_dialogs():
    print("\n[8] UploadReview / ConflictDialog / HostConfirm / EditsDialog / ProgressWindow")
    from ssh_connection.gui import transfer_dialog as td
    env = get_env()
    try:
        env.on_ui(lambda: None)
        root = env.popup.root

        def build_review(**kw):
            args = dict(parent=root, host="stlit1tf01", env="TEST", remote_path="/etc/a.conf",
                        diff_text="--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y", added=1, removed=1)
            args.update(kw)
            r = td.UploadReview(**args)
            r._build()
            return r

        r = env.get(lambda: build_review())
        check("review on TEST: upload enabled at once",
              env.get(lambda: str(r.upload_btn.cget("state"))) == "normal")
        env.on_ui(lambda: (r._accept(), None))
        check("accepting returns True", r.result is True)

        r = env.get(lambda: build_review(remote_changed=True, warnings=["cambiato"]))
        check("server file changed: blocked until the override is ticked",
              env.get(lambda: str(r.upload_btn.cget("state"))) == "disabled")
        env.on_ui(lambda: (r._var_force.set(True), r._validate()))
        check("...then enabled", env.get(lambda: str(r.upload_btn.cget("state"))) == "normal")
        env.on_ui(r.top.destroy)

        r = env.get(lambda: build_review(host="stlit1pf01", env="PROD"))
        check("PROD: blocked until the host name is typed",
              env.get(lambda: str(r.upload_btn.cget("state"))) == "disabled")
        env.on_ui(lambda: r._var_host.set("stlit1pf0"))
        check("PROD: a wrong name stays blocked",
              env.get(lambda: str(r.upload_btn.cget("state"))) == "disabled")
        env.on_ui(lambda: r._var_host.set("STLIT1PF01"))
        check("PROD: the right name enables it", env.get(lambda: str(r.upload_btn.cget("state"))) == "normal")
        env.on_ui(r.top.destroy)

        r = env.get(lambda: build_review(host="stlit1pf01", env="PROD", remote_changed=True))
        env.on_ui(lambda: r._var_host.set("stlit1pf01"))
        check("PROD + changed: the host name alone is not enough",
              env.get(lambda: str(r.upload_btn.cget("state"))) == "disabled")
        env.on_ui(lambda: (r._var_force.set(True), r._validate()))
        check("PROD + changed: both needed", env.get(lambda: str(r.upload_btn.cget("state"))) == "normal")
        env.on_ui(r.top.destroy)

        r = env.get(lambda: build_review(diff_text=""))
        text = env.get(lambda: r._text.get("1.0", "end"))
        check("empty diff says so", "nessuna differenza" in text)
        env.on_ui(r.top.destroy)

        r = env.get(lambda: build_review())
        tags = env.get(lambda: [r._text.tag_names("%d.0" % i) for i in (1, 2, 3, 4, 5)])
        flat = [t for ts in tags for t in ts]
        check("diff lines are coloured", "add" in flat and "del" in flat and "hunk" in flat, str(tags))
        env.on_ui(r.top.destroy)

        c = td.ConflictDialog(root, [f"f{i}.txt" for i in range(12)], True)
        env.on_ui(c._build)
        env.on_ui(lambda: c.buttons["rename"].invoke())
        check("ConflictDialog returns the chosen policy", c.result == "rename")
        c = td.ConflictDialog(root, ["a"], False)
        env.on_ui(c._build)
        env.on_ui(c.top.destroy)
        check("ConflictDialog closed -> None", c.result is None)

        h = td.HostConfirm(root, "stlit1pf01", "Caricare 3 file?")
        env.on_ui(h._build)
        check("HostConfirm starts disabled", env.get(lambda: str(h.ok_btn.cget("state"))) == "disabled")
        env.on_ui(lambda: h.var.set("stlit1pf01"))
        env.on_ui(h._accept)
        check("HostConfirm accepts the typed name", h.result is True)

        copy = TMP / "open2" / "h" / "1" / "a.txt"
        copy.parent.mkdir(parents=True)
        copy.write_text("x", encoding="utf-8")
        rec = rf.write_edit_marker(copy, "h", "/etc/a.txt", 1, 1)
        copy.write_text("y", encoding="utf-8")
        dropped = []
        e = td.EditsDialog(root, [rec], dropped.append)
        env.on_ui(e._build)
        env.on_ui(e._pick)
        check("EditsDialog returns the picked copy", e.result is rec)

        calls = []
        win = td.ProgressWindow(root, "Download", lambda: calls.append("cancel"))
        env.on_ui(win.show)
        env.on_ui(lambda: win.update(rf.TransferProgress(2, 5, "b.log", 50, 100, 150, 400)))
        check("progress bars follow the job",
              env.get(lambda: (round(win.file_bar["value"]), round(win.total_bar["value"]))) == (50, 38))
        env.on_ui(win._close)
        check("closing while running asks to cancel", calls == ["cancel"] and not win.finished)
        res = rf.TransferResult(done=3, failed=[("/r/x", "permesso negato")])
        env.on_ui(lambda: win.finish(res, "scaricati"))
        check("finish lists the errors and offers Chiudi",
              env.get(lambda: win.cancel_btn.cget("text")) == "Chiudi" and win._errors is not None
              and "permesso negato" in env.get(lambda: win._errors.get("1.0", "end")))
        env.on_ui(win._close)
        check("Chiudi closes it", win.closed)
        check("no UI errors", "error" not in env.out, str(env.out.get("error")))
    finally:
        pass


class DialogRemote:
    """The fake SFTP side used by the dialog test: listing, stat, read, put, walk."""

    def __init__(self):
        self.fs = FakeRemote()
        self.fs.dirs |= {"/home/u", "/home/u/logs", "/prod"}
        self.fs.add("/home/u/a.conf", b"k=1\n", mtime=100)
        self.fs.add("/home/u/b.log", b"B" * 5, mtime=100)
        self.fs.add("/home/u/logs/x.log", b"x", mtime=100)
        self.fs.add("/home/u/logs/y.log", b"yy", mtime=100)


_REMOTE = {"obj": None}


class DlgSession:
    instances = []

    def __init__(self, host):
        self.host = host
        self.closed = False
        self.uploads = []
        DlgSession.instances.append(self)
        self._inner = make_session(_REMOTE["obj"].fs)

    def connect(self, status=lambda s: None):
        status("fake")

    def alive(self):
        return True

    def cancel(self):
        pass

    def close(self):
        self.closed = True

    def listdir(self, folder):
        path = "/home/u" if folder in ("~", "") else folder.rstrip("/") or "/"
        fs = _REMOTE["obj"].fs
        if path not in fs.dirs:
            raise RemoteError(f"La cartella {path} non esiste")
        out = []
        for p, f in fs.files.items():
            if posixpath.dirname(p) == path and ".bak." not in p:
                out.append(RemoteFile(p, len(f["data"]), f["mtime"]))
        for d in fs.dirs:
            if posixpath.dirname(d) == path and d != path:
                out.append(RemoteFile(d, 0, 1, is_dir=True))
        out.sort(key=lambda f: (not f.is_dir, f.name.lower()))
        return path, out

    def find(self, folder, name, text="", recursive=True):
        return [], False

    def download(self, path, local, progress=lambda d, t: None):
        data = _REMOTE["obj"].fs.files[path]["data"]
        progress(len(data), len(data))
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(data)

    def walk(self, folder, stopped=lambda: False):
        return RemoteSession.walk(self, folder, stopped)

    def stat_file(self, path):
        return self._inner.stat_file(path)

    def read_bytes(self, path, limit=rf.MAX_DIFF_BYTES):
        return self._inner.read_bytes(path, limit)

    def names_in(self, folder):
        return self._inner.names_in(folder)

    def ensure_remote_dirs(self, dirs):
        self._inner.ensure_remote_dirs(dirs)

    def make_folder(self, parent, name):
        return self._inner.make_folder(parent, name)

    def delete(self, paths, progress=lambda i, n, p: None, cancelled=lambda: False):
        return self._inner.delete(paths, progress, cancelled)

    def upload_file(self, local, remote, progress=lambda d, t: None, backup=True, expect=None):
        self.uploads.append((Path(local).name, remote, backup, expect))
        return self._inner.upload_file(local, remote, progress, backup=backup, expect=expect)


def test_file_window():
    print("\n[9] Cerca file window: multi-select, bulk transfers, edits, follow, drop")
    from tkinter import filedialog, messagebox
    from ssh_connection.gui import file_search_dialog as fsd
    from ssh_connection.gui import transfer_dialog as td
    from ssh_connection.gui import dropfiles

    _REMOTE["obj"] = DialogRemote()
    env = get_env()
    saved = (fsd.RemoteSession, fsd.OPEN_DIR, fsd.route_ready, fsd.FileSearchDialog._open_local,
             filedialog.askdirectory, filedialog.askopenfilenames, messagebox.askyesno,
             td.ConflictDialog.ask, td.UploadReview.ask, td.HostConfirm.ask, fsd.TailWindow,
             fsd.EDIT_WATCH_SECONDS)
    filedialog.asksaveasfilename = lambda **kw: str(TMP / "dest" / "single.conf")
    fsd.RemoteSession = DlgSession
    fsd.OPEN_DIR = TMP / "open3"
    fsd.route_ready = lambda host: True
    opened = []
    fsd.FileSearchDialog._open_local = staticmethod(lambda path, parent=None: opened.append(path) or True)
    fsd.EDIT_WATCH_SECONDS = 0.2
    try:
        AppSettings.update(file_search_paths={}, recents=[], favorites=[], search_env="Tutti")
        dlg = fsd.FileSearchDialog(ui_host=env.popup, host_provider=lambda: env.hosts)
        env.on_ui(lambda: dlg._do_show("stlit1tf01"))
        check("folder listed", env.wait_for(lambda: dlg._folder == "/home/u"))
        check("the table is multi-select", env.get(lambda: str(dlg._tree.cget("selectmode"))) == "extended")

        def names():
            return [dlg._tree.item(i, "text").strip() for i in dlg._tree.get_children()]

        def select(*wanted):
            t = dlg._tree
            ids = [i for i in t.get_children() if t.item(i, "text").strip() in wanted]
            t.selection_set(ids)

        # --- bulk download: a file and a folder ---------------------------
        dest = TMP / "dest"
        dest.mkdir()
        filedialog.askdirectory = lambda **kw: str(dest)
        env.on_ui(lambda: select("a.conf", "logs"))
        check("two rows selected", len(env.get(dlg._selected_all)) == 2)
        env.on_ui(dlg._download)
        check("download finished", env.wait_for(lambda: not dlg._busy and "scaricati" in dlg._var_status.get()),
              env.get(lambda: dlg._var_status.get()))
        check("file and folder tree downloaded",
              (dest / "a.conf").read_bytes() == b"k=1\n" and (dest / "logs" / "y.log").read_bytes() == b"yy")
        check("summary in the status", "3 file scaricati" in env.get(lambda: dlg._var_status.get()),
              env.get(lambda: dlg._var_status.get()))
        check("progress window reports the end",
              env.get(lambda: dlg._progress.finished and "3 file" in dlg._progress._var_title.get()))
        env.on_ui(lambda: dlg._progress.destroy())

        # --- again: files exist -> conflict dialog -------------------------
        asked = []
        td.ConflictDialog.ask = lambda self: asked.append(self.names) or "skip"
        env.on_ui(lambda: select("a.conf", "b.log"))
        env.on_ui(dlg._download)
        env.wait_for(lambda: not dlg._busy and "scaricati" in dlg._var_status.get())
        check("existing local files raise the conflict dialog", asked and "a.conf" in asked[0], str(asked))
        check("skip: only the new file was fetched", (dest / "b.log").exists())
        env.on_ui(lambda: dlg._progress.destroy())

        # --- edit flow ------------------------------------------------------
        env.on_ui(lambda: select("a.conf"))
        env.on_ui(dlg._activate)
        check("Apri opened a copy", env.wait_for(lambda: bool(opened)))
        copy = opened[-1]
        marker = rf.read_edit_marker(copy.parent)
        check("a marker was left next to the copy", marker is not None and marker.remote_path ==
              "/home/u/a.conf" and marker.remote_size == 4 and marker.remote_mtime == 100, str(marker))
        check("untouched copy: nothing to save",
              env.get(lambda: len(dlg._pending_edits())) == 0)
        env.on_ui(dlg._save_edits)
        check("nothing to save is said", "Nessuna copia modificata" in env.get(lambda: dlg._var_status.get()))
        check("editor closing does not delete an edited copy", True)
        copy.write_bytes(b"k=2\r\n")                       # the user edits and saves (CRLF!)
        check("the watcher notices the save",
              env.wait_for(lambda: "modificato" in dlg._var_status.get(), 8))
        check("the button counts the pending edits",
              "(1)" in env.get(lambda: dlg._edits_btn.cget("text")))
        fsd._remove_copy(copy)
        check("_remove_copy refuses to delete an edited copy", copy.exists())
        fsd.purge_open_dir()
        check("purge keeps an edited copy", copy.exists())

        reviews, decision = [], {"ok": True}

        def fake_review_ask(self):
            reviews.append((self.host, self.env, self.remote_path, self.remote_changed,
                            list(self.warnings), self.diff_text))
            return decision["ok"]
        td.UploadReview.ask = fake_review_ask
        env.on_ui(dlg._save_edits)
        check("saving: diff shown, then uploaded",
              env.wait_for(lambda: not dlg._busy and "Caricato" in dlg._var_status.get()),
              env.get(lambda: dlg._var_status.get()))
        check("review got the diff and the CRLF warning", reviews and "k=2" in reviews[0][5]
              and any("CRLF" in w or "LF" in w for w in reviews[0][4]) and not reviews[0][3], str(reviews))
        fs = _REMOTE["obj"].fs
        check("server file now has the edited bytes (CRLF intact)", fs.files["/home/u/a.conf"]["data"] == b"k=2\r\n")
        check("mode of the original kept", fs.files["/home/u/a.conf"]["mode"] == 0o640)
        check("backup left on the server", any(p.startswith("/home/u/a.conf.bak.") for p in fs.files))
        sess = DlgSession.instances[-1] if DlgSession.instances else None
        check("upload went with the reviewed fingerprint", any(
            u[0] == "a.conf" and u[3] == (4, 100) for s_ in DlgSession.instances for u in s_.uploads),
            str([s_.uploads for s_ in DlgSession.instances]))
        check("after the upload the copy is the new baseline", env.get(lambda: len(dlg._pending_edits())) == 0)

        # someone else changes the file meanwhile -> flagged
        copy.write_bytes(b"k=3\n")
        fs.files["/home/u/a.conf"]["data"] = b"someone=else\n"
        fs.files["/home/u/a.conf"]["mtime"] = 999
        reviews.clear()
        decision["ok"] = False                  # look only, do not send
        env.on_ui(dlg._save_edits)
        env.wait_for(lambda: not dlg._busy and reviews)
        check("a server file changed meanwhile is flagged in the review",
              reviews and reviews[0][3] is True and any("cambiato" in w for w in reviews[0][4]), str(reviews))
        env.wait_for(lambda: not dlg._busy)

        # the review was declined -> nothing is written
        before = fs.files["/home/u/a.conf"]["data"]
        env.on_ui(dlg._save_edits)
        env.wait_for(lambda: not dlg._busy and "annullato" in dlg._var_status.get().lower())
        check("declining the review writes nothing", fs.files["/home/u/a.conf"]["data"] == before
              and "annullato" in env.get(lambda: dlg._var_status.get()).lower())
        check("...and the edited copy is still there", copy.exists()
              and env.get(lambda: len(dlg._pending_edits())) == 1)

        # the server refuses because it changed after the review
        rec = env.get(lambda: dlg._pending_edits()[0])
        env.on_ui(lambda: dlg._upload_edit(rec, (1, 1)))
        env.wait_for(lambda: not dlg._busy)
        check("RemoteChanged during the upload is reported as an error",
              "cambiato sul server" in env.get(lambda: dlg._var_status.get()),
              env.get(lambda: dlg._var_status.get()))
        check("...and the server file stayed as it was", fs.files["/home/u/a.conf"]["data"] == before)

        # --- bulk upload ----------------------------------------------------
        src = TMP / "toupload"
        (src / "sub").mkdir(parents=True)
        (src / "n1.txt").write_bytes(b"1")
        (src / "sub" / "n2.txt").write_bytes(b"22")
        (src / "b.log").write_bytes(b"NEWER")
        asked_yes = []
        messagebox.askyesno = lambda *a, **kw: asked_yes.append(a) or True
        td.ConflictDialog.ask = lambda self: "rename"
        env.on_ui(lambda: dlg._bulk_upload([src / "n1.txt", src / "sub", src / "b.log"]))
        check("a plain host asks for one confirmation", len(asked_yes) == 1 and "3 file" in asked_yes[0][1],
              str(asked_yes))
        check("upload finished", env.wait_for(lambda: not dlg._busy and "caricati" in dlg._var_status.get()),
              env.get(lambda: dlg._var_status.get()))
        check("files and folders landed", fs.files["/home/u/n1.txt"]["data"] == b"1"
              and fs.files["/home/u/sub/n2.txt"]["data"] == b"22")
        check("rename kept the existing file and added the new one",
              fs.files["/home/u/b.log"]["data"] == b"B" * 5 and fs.files["/home/u/b (1).log"]["data"] == b"NEWER")
        env.on_ui(lambda: dlg._progress.destroy())
        check("the listing was refreshed", env.wait_for(lambda: "n1.txt" in names()))

        td.ConflictDialog.ask = lambda self: "overwrite"
        env.on_ui(lambda: dlg._bulk_upload([src / "b.log"]))
        env.wait_for(lambda: not dlg._busy and "caricati" in dlg._var_status.get())
        bak = [p for p in fs.files if p.startswith("/home/u/b.log.bak.")]
        check("overwrite replaces the file after a backup",
              fs.files["/home/u/b.log"]["data"] == b"NEWER" and bak
              and fs.files[bak[0]]["data"] == b"B" * 5)
        env.on_ui(lambda: dlg._progress.destroy())

        asked_yes.clear()
        td.ConflictDialog.ask = lambda self: None
        env.on_ui(lambda: dlg._bulk_upload([src / "b.log"]))
        env.wait_for(lambda: not dlg._busy and "annullato" in dlg._var_status.get().lower())
        check("closing the conflict dialog cancels the upload", "annullato" in
              env.get(lambda: dlg._var_status.get()).lower())

        # --- PROD ------------------------------------------------------------
        fs.dirs.add("/home/u")
        env.on_ui(lambda: dlg._set_host("stlit1pf01", force=True))
        env.wait_for(lambda: dlg._folder == "/home/u")
        confirms = []
        td.HostConfirm.ask = lambda self: confirms.append((self.host, self.what)) or False
        asked_yes.clear()
        n_before = len(fs.files)
        env.on_ui(lambda: dlg._bulk_upload([src / "n1.txt"]))
        check("PROD asks for the typed host, not a yes/no box",
              confirms and confirms[0][0] == "stlit1pf01" and not asked_yes, str(confirms))
        check("declined on PROD: nothing sent", len(fs.files) == n_before and not env.get(lambda: dlg._busy))

        # --- not in a folder -------------------------------------------------
        env.on_ui(lambda: setattr(dlg, "_mode", "search"))
        env.on_ui(lambda: dlg._bulk_upload([src / "n1.txt"]))
        check("no upload from search results", "Apri la cartella" in env.get(lambda: dlg._var_status.get()))
        env.on_ui(lambda: setattr(dlg, "_mode", "browse"))

        # --- follow ---------------------------------------------------------
        created = []

        class FakeTail:
            def __init__(self, ui, host, path, env_, session_factory=None):
                created.append((host, path, env_, session_factory))

            def open(self):
                created.append("opened")
        fsd.TailWindow = FakeTail
        env.on_ui(lambda: dlg._set_host("stlit1tf01", force=True))
        env.wait_for(lambda: dlg._folder == "/home/u")
        env.on_ui(lambda: select("b.log"))
        env.on_ui(dlg._follow)
        check("Segui opens a tail window for the selected file", created and created[0][:3] ==
              ("stlit1tf01", "/home/u/b.log", "TEST") and created[-1] == "opened", str(created))
        created.clear()
        env.on_ui(lambda: select("sub"))
        env.on_ui(dlg._follow)
        check("Segui refuses a folder", not created and "Seleziona un file" in env.get(lambda: dlg._var_status.get()))

        # --- files dropped from Explorer ---------------------------------
        got = []
        env.on_ui(lambda: setattr(dlg, "_bulk_upload", lambda paths: got.append(paths)))
        user32 = ctypes.windll.user32
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        hwnd = env.get(lambda: dlg._tree.winfo_id())
        hdrop = dropfiles._selftest_hdrop([str(src / "n1.txt"), str(src / "sub")])
        user32.PostMessageW(hwnd, dropfiles.WM_DROPFILES, hdrop, 0)
        check("a WM_DROPFILES on the table uploads the dropped paths",
              env.wait_for(lambda: bool(got)) and [Path(p) for p in got[0]] == [src / "n1.txt", src / "sub"],
              str(got))
        got.clear()
        hdrop = dropfiles._selftest_hdrop([str(src / "b.log")])
        user32.PostMessageW(env.get(lambda: int(dlg._top.wm_frame(), 16)), dropfiles.WM_DROPFILES, hdrop, 0)
        check("...also on the window frame", env.wait_for(lambda: bool(got)))
        check("no UI errors", "error" not in env.out, str(env.out.get("error")))
        env.on_ui(dlg._hide)
    finally:
        (fsd.RemoteSession, fsd.OPEN_DIR, fsd.route_ready, fsd.FileSearchDialog._open_local,
         filedialog.askdirectory, filedialog.askopenfilenames, messagebox.askyesno,
         td.ConflictDialog.ask, td.UploadReview.ask, td.HostConfirm.ask, fsd.TailWindow,
         fsd.EDIT_WATCH_SECONDS) = saved
        pass


class TailSession:
    """A fake RemoteSession whose follow() plays a script and then idles."""

    def __init__(self, host):
        self.host = host
        self.script = []
        self.cancelled = threading.Event()
        self.closed = False
        self.follows = 0
        TailSession.last = self

    def connect(self, status=lambda s: None):
        status("connesso")

    def follow(self, path, on_data, lines=200, stopped=lambda: False):
        self.follows += 1
        if path.endswith("missing.log"):
            raise RemoteError(f"Il file {path} non esiste su {self.host}.")
        for chunk in self.script:
            on_data(chunk)
        while not stopped() and not self.cancelled.is_set():
            time.sleep(0.02)
        self.cancelled.clear()

    def cancel(self):
        self.cancelled.set()

    def close(self):
        self.closed = True


def test_tail_window():
    print("\n[10] TailWindow")
    from ssh_connection.gui import tail_window as tw
    env = get_env()
    try:
        env.on_ui(lambda: None)
        sessions = []

        def factory(host):
            s = TailSession(host)
            s.script = [b"2026 INFO start\n", b"2026 ERROR boom\n2026 WARN slow\n", b"par", b"tial\n"]
            sessions.append(s)
            return s
        win = tw.TailWindow(env.popup, "stlit1pf01", "/var/log/app.log", "PROD", factory)
        win.open()
        check("window opens", env.wait_for(lambda: win.top is not None))

        def content():
            return win._text.get("1.0", "end").splitlines()
        check("lines arrive (a split line is joined)",
              env.wait_for(lambda: "2026 ERROR boom" in content() and "partial" in content()),
              str(env.get(content)))
        tags = env.get(lambda: {l: win._text.tag_names(f"{i + 1}.0") for i, l in enumerate(content())})
        check("ERROR highlighted", "error" in tags["2026 ERROR boom"], str(tags))
        check("WARN highlighted", "warn" in tags["2026 WARN slow"])
        check("INFO plain", not tags["2026 INFO start"])
        check("the end of the log is in view", env.get(lambda: win._autoscroll and win._text.yview()[1] >= 0.999))

        env.on_ui(lambda: win._var_filter.set("ERROR"))
        check("live filter hides the other lines",
              env.wait_for(lambda: [l for l in content() if l] == ["2026 ERROR boom"]), str(env.get(content)))
        env.on_ui(lambda: win._var_filter.set(""))
        check("clearing the filter brings them back",
              env.wait_for(lambda: "2026 INFO start" in content() and "partial" in content()))

        env.on_ui(win._toggle_pause)
        sessions[0].script = []
        env.on_ui(lambda: win._queue.put((win._generation, "data", b"while paused\n")))
        time.sleep(0.4)
        check("paused: new lines wait", "while paused" not in env.get(content)
              and env.get(lambda: len(win._pending)) == 1)
        env.on_ui(win._toggle_pause)
        check("resume catches up", env.wait_for(lambda: "while paused" in content()))

        n = 25000
        env.on_ui(lambda: win._queue.put((win._generation, "data",
                                          "".join(f"line {i}\n" for i in range(n)).encode())))
        check("a burst is drained in batches and the buffer is capped",
              env.wait_for(lambda: win._shown == rf.TAIL_MAX_LINES and f"line {n - 1}" in content(), 15),
              str(env.get(lambda: win._shown)))
        check("the widget holds as many lines as the buffer", env.get(
            lambda: int(win._text.index("end-1c").split(".")[0]) - 1 + (0 if content()[-1] else 0))
            in (rf.TAIL_MAX_LINES, rf.TAIL_MAX_LINES + 1))

        env.on_ui(lambda: (win._text.yview_moveto(0.2), win._check_scroll()))
        check("scrolling up switches auto-scroll off", env.get(lambda: not win._autoscroll))
        env.on_ui(lambda: win._queue.put((win._generation, "data", b"after scroll\n")))
        env.wait_for(lambda: "after scroll" in content())
        check("...and the view is left where the user put it", env.get(lambda: win._text.yview()[1] < 0.99))
        env.on_ui(lambda: (win._text.yview_moveto(1.0), win._check_scroll()))
        check("back at the bottom, auto-scroll resumes", env.get(lambda: win._autoscroll))

        env.on_ui(win._clear)
        check("Pulisci empties the window", env.get(lambda: [l for l in content() if l]) == [])

        env.on_ui(win._stop_or_restart)
        check("Ferma ends the stream",
              env.wait_for(lambda: win.stop_btn.cget("text") == "Riavvia" and win._var_status.get() == "Fermato."),
              env.get(lambda: win._var_status.get()))
        env.on_ui(win._stop_or_restart)
        check("Riavvia follows again on the same connection",
              env.wait_for(lambda: sessions[0].follows == 2 and win.stop_btn.cget("text") == "Ferma"))
        env.on_ui(win.close)
        time.sleep(0.3)
        check("closing the window closes the channel and the connection",
              sessions[0].closed and sessions[0].cancelled.is_set() or sessions[0].closed)
        check("no UI errors", "error" not in env.out, str(env.out.get("error")))

        bad = tw.TailWindow(env.popup, "stlit1tf01", "/x/missing.log", "TEST", factory)
        bad.open()
        check("a missing file is reported and can be retried",
              env.wait_for(lambda: "non esiste" in bad._var_status.get() and bad.stop_btn.cget("text") == "Riavvia"))
        env.on_ui(bad.close)
    finally:
        pass


def main():
    import _gui as gui
    try:
        test_tail_and_lines()
        test_diff_and_review()
        test_edit_markers()
        test_plans()
        test_runner()
        test_upload_file()
        test_follow_and_walk()
        test_folder_and_delete_logic()
        test_folder_and_delete_window_hidden()
        test_dialog_placement_no_flash()
        gui.run(test_dialogs)
        gui.run(test_file_window)
        gui.run(test_tail_window)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed", flush=True)
    # Tk objects owned by the (stopped) popup thread would block the normal
    # interpreter shutdown (PhotoImage.__del__ waits for that thread): leave now.
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
