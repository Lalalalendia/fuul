"""Diagnostic probes; never replace the original baseline tests."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import platform
import sqlite3
import tempfile
from unittest.mock import patch

from full_cycle_app.storage.backup import DatabaseBackupManager


def value(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT value FROM sample").fetchone()[0]


def seed(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sample(value TEXT)")
        conn.execute("INSERT INTO sample VALUES ('original')")
        conn.commit()
        return DatabaseBackupManager(path.parent).create_backup(reason="manual")


def change(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE sample SET value = 'changed'")
        conn.commit()


def closed_connection(root):
    root.mkdir()
    db = root / "projects.sqlite3"
    backup = seed(db)
    manager = DatabaseBackupManager(root)
    change(db)
    manager.schedule_restore(backup.path)
    result = manager.apply_pending_restore()
    assert result and result["restored"] == ["projects.sqlite3"]
    assert value(db) == "original"
    assert not manager.pending_restore_path.exists()
    assert result["emergency_backup"]
    return {"status": "PASS", "restored": result["restored"]}


def open_connection_windows(root):
    if platform.system() != "Windows":
        return {"status": "NOT_APPLICABLE", "reason": "Windows open-handle semantics"}
    root.mkdir()
    db = root / "projects.sqlite3"
    backup = seed(db)
    manager = DatabaseBackupManager(root)
    change(db)
    manager.schedule_restore(backup.path)
    with closing(sqlite3.connect(db)) as held:
        held.execute("SELECT value FROM sample").fetchone()
        try:
            manager.apply_pending_restore()
        except PermissionError as exc:
            assert manager.pending_restore_path.is_file()
            assert held.execute("SELECT value FROM sample").fetchone()[0] == "changed"
            observed = {"status": "REPRODUCED", "winerror": getattr(exc, "winerror", None), "marker_preserved": True}
        else:
            return {"status": "NOT_REPRODUCED", "reason": "replace succeeded while a connection was held"}
    result = manager.apply_pending_restore()
    assert result and value(db) == "original" and not manager.pending_restore_path.exists()
    observed["retry_after_close"] = "PASS"
    return observed


def interrupted_multiple_databases(root):
    root.mkdir()
    first = root / "connected_network.sqlite3"
    second = root / "projects.sqlite3"
    seed(first)
    seed(second)
    manager = DatabaseBackupManager(root)
    backup = manager.create_backup(reason="manual")
    change(first)
    change(second)
    manager.schedule_restore(backup.path)
    import os
    replace = os.replace
    def fail_second(src, dst, *args, **kwargs):
        if Path(src).name == "projects.sqlite3.restoretmp" and Path(dst).resolve() == second.resolve():
            raise PermissionError("injected second database replacement failure")
        return replace(src, dst, *args, **kwargs)
    with patch("full_cycle_app.storage.backup.os.replace", side_effect=fail_second):
        try:
            manager.apply_pending_restore()
        except PermissionError as exc:
            assert "injected second" in str(exc)
        else:
            raise AssertionError("injected failure was not observed")
    observed = {"first": value(first), "second": value(second), "marker_preserved": manager.pending_restore_path.is_file()}
    assert observed == {"first": "original", "second": "changed", "marker_preserved": True}, observed
    # Characterization of a gap, not an accepted future contract.
    result = manager.apply_pending_restore()
    assert result and value(first) == value(second) == "original"
    return {"status": "KNOWN_NONATOMIC_BEHAVIOR", **observed, "retry": "PASS"}


def main():
    with tempfile.TemporaryDirectory(prefix="fuul-restore-probe-") as temp:
        root = Path(temp).resolve()
        report = {"platform": platform.system(), "sqlite": sqlite3.sqlite_version,
                  "closed_connection": closed_connection(root / "closed"),
                  "open_connection": open_connection_windows(root / "open"),
                  "multi_database_failure": interrupted_multiple_databases(root / "multi")}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
