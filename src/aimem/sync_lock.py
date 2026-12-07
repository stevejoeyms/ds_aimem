"""Process-wide advisory coordination for cooperating maintenance entry points."""
from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from pathlib import Path


class SyncBusy(RuntimeError):
    """Another cooperating process owns the database maintenance lock."""


def sync_lock(db_path):
    db = Path(db_path).resolve()
    return file_lock(db.with_name(db.name + ".sync.lock"))


@contextmanager
def file_lock(path):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the sidecar on disk: unlinking a locked file can split the lock domain.
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            def acquire():
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(handle, fcntl.LOCK_UN)

        try:
            acquire()
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN) or getattr(exc, "winerror", None) == 33:
                raise SyncBusy("database maintenance already running; retry later") from exc
            raise
        try:
            yield
        finally:
            release()
