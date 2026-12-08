"""Minimal book-first account assignment; legacy project/book IDs stay intact."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import uuid


def snapshot_before_account_change(store) -> Path:
    """Make an integrity-checked SQLite backup (including uncheckpointed WAL).

    Only the projects database changes when the user assigns an account.  This
    creates a fresh backup for every explicit assignment, not a once-daily copy
    which might postdate an earlier mutation.  Never touches the original file.
    """
    destination = Path(store.db_path).parent / "book_link_backups"
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    name = f"projects_before_account_change_{stamp}_{uuid.uuid4().hex[:8]}.sqlite3"
    result = destination / name
    partial = destination / f".{name}.partial"
    out = None
    try:
        fd = os.open(str(partial), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with store._lock:
            out = sqlite3.connect(str(partial))
            store._conn.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Не удалось проверить копию базы проектов")
            out.close()
            out = None
        os.replace(partial, result)
        return result
    finally:
        if out is not None:
            out.close()
        if partial.exists():
            partial.unlink()
