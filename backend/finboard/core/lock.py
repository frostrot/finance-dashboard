"""One writer per database: the 5-minute tick and the real-time watcher both ingest, so they take this lock.

The lock file sits next to the database it protects (<db>.lock), so a scratch copy (FINBOARD_DB=...) never blocks the
live pipeline, and vice versa. Hold it only around database work, never around network calls (price feeds, IMAP
downloads): the watcher waits on it.
"""
import contextlib
import fcntl
import os
from pathlib import Path


def lock_path(db_path=None):
    if db_path is None:
        from .db import DB_PATH
        db_path = os.environ.get("FINBOARD_DB") or os.environ.get("FIN_DB") or DB_PATH
    return Path(str(db_path) + ".lock")


@contextlib.contextmanager
def pipeline_lock(db_path=None):
    p = lock_path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)          # blocks until the other writer finishes; released when the file closes
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
