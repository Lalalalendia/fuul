from __future__ import annotations

import hashlib
import sqlite3
import zipfile
from contextlib import closing

from full_cycle_app.storage.backup import DatabaseBackupManager


def create_db(path, value):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sample(value TEXT)")
        conn.execute("INSERT INTO sample VALUES (?)", (value,))


def test_log_only_changes_skip_automatic_but_manual_still_captures_logs(tmp_path):
    create_db(tmp_path / "projects.sqlite3", "book")
    create_db(tmp_path / "diagnostics.sqlite3", "old log")
    manager = DatabaseBackupManager(tmp_path)
    assert manager.create_backup(reason="startup", skip_if_unchanged=True)
    with sqlite3.connect(tmp_path / "diagnostics.sqlite3") as conn:
        conn.execute("INSERT INTO sample VALUES ('new log')")
    assert manager.create_backup(reason="periodic", skip_if_unchanged=True) is None
    manual = manager.create_backup(reason="manual", skip_if_unchanged=False)
    assert manual.database_count == 2
    manager.inspect_backup(manual.path, verify_databases=True)
    with sqlite3.connect(tmp_path / "projects.sqlite3") as conn:
        conn.execute("INSERT INTO sample VALUES ('new book')")
    assert manager.create_backup(reason="periodic", skip_if_unchanged=True)


def test_streamed_hashes_zip_and_restore_preserve_wal_commits(tmp_path, monkeypatch):
    path = tmp_path / "projects.sqlite3"
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sample(value TEXT)")
        conn.execute("INSERT INTO sample VALUES ('committed WAL data')")
        conn.commit()
        manager = DatabaseBackupManager(tmp_path)
        # Creation must hash the same stream that goes into the ZIP, without
        # rereading each snapshot through the standalone SHA helper.
        with monkeypatch.context() as patch:
            patch.setattr(manager, "_sha256", lambda path: (_ for _ in ()).throw(AssertionError("Extra hash pass")))
            info = manager.create_backup(reason="periodic")
        with zipfile.ZipFile(info.path) as archive:
            for entry in info.manifest["databases"]:
                content = archive.read("files/" + entry["path"])
                assert hashlib.sha256(content).hexdigest() == entry["sha256"]
        manager.inspect_backup(info.path, verify_databases=True)
    finally:
        conn.close()
    manager.schedule_restore(info.path)
    # sqlite3's transaction context commits, but does not close the handle.
    # Windows refuses atomic replacement of an open database.
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE sample SET value = 'changed later'")
    result = manager.apply_pending_restore()
    assert result["restored"]
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM sample").fetchone()[0] == "committed WAL data"
