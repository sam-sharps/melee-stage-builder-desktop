"""Atomic, per-attempt status shared by Studio, its downloader and the native UI."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic, sleep

try:
    import fcntl
except ImportError:  # Windows uses byte-range file locks.
    fcntl = None
    import msvcrt


def atomic_text(path: Path, value: str, *, retry_sharing: bool = True) -> None:
    # Windows readers can briefly hold the old snapshot without FILE_SHARE_DELETE.
    # Keep the previous complete file visible until its replacement succeeds.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                         prefix=".setup-progress-", delete=False) as out:
            temporary = Path(out.name)
            out.write(value)
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.5, None):
            try:
                os.replace(temporary, path)
                return
            except PermissionError as error:
                if not retry_sharing or getattr(error, "winerror", None) not in (5, 32, 33) or delay is None:
                    raise
                sleep(delay)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def exclusive_file_lock(handle):
    """Keep the same lock across processes on POSIX and native Windows."""
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_EX)
    else:
        # msvcrt locks from the current file position, which may be past the
        # end. Writing a byte here could hit the lock another process just took.
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                sleep(0.1)
    try:
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_UN)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def one_line(value):
    return " ".join(str(value).split())


class Progress:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.phase = ("Preparing setup", "working", 0, 0, "", "")
        self.transfers = {}
        self.issues = []
        self.last_key = None
        self.last_write = 0.0

    def update(self, phase, item="", completed=0, total=0, unit="", *, state="working", issues=None):
        if self.path is None:
            return
        with self.lock:
            self.phase = (phase, state, completed, total, unit, item)
            if issues is not None:
                self.issues = list(dict.fromkeys(issues))
            self._write(force=state != "working")

    def issue(self, message):
        if self.path is None:
            return
        with self.lock:
            if message not in self.issues:
                self.issues.append(message)
                self._write(force=True)

    def transfer(self, name, completed, total, label=None):
        if self.path is None:
            return
        with self.lock:
            self.transfers[name] = (label or name, completed, total)
            self._write()

    def finish_transfer(self, name):
        if self.path is None:
            return
        with self.lock:
            if name in self.transfers:
                del self.transfers[name]
                self._write()

    def _write(self, *, force=False):
        phase, state, count, total, unit, item = self.phase
        if self.transfers and state == "working":
            # Keep the same file visible across concurrent transfers until it finishes.
            item, count, total = next(iter(self.transfers.values()))
            phase, unit = "Downloading", "bytes"
        key = (phase, state, item if unit == "bytes" else None)
        now = monotonic()
        if not force and key == self.last_key and now - self.last_write < 0.25 and (not total or count != total):
            return
        fields = [phase, state, count, total, unit, item, *self.issues]
        try:
            atomic_text(self.path, "\n".join(one_line(x) for x in fields) + "\n", retry_sharing=force)
            self.last_write, self.last_key = now, key
        except OSError:
            # A transient sharing violation on a progress snapshot must not abort setup.
            if force and state != "working":
                raise
