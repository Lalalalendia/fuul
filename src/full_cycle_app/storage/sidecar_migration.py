"""Copy extension tables out of projects.sqlite3 into an independently backed up WAL.

The original tables are deliberately left intact as a recovery source.  Migration
is atomic, idempotent and copies only explicitly approved table names.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable


def import_legacy_tables_once(
    target: sqlite3.Connection,
    legacy_path: str | Path | None,
    *,
    tables: Iterable[str],
    migration_key: str,
) -> bool:
    if legacy_path is None:
        return False
    source = Path(legacy_path)
    if not source.is_file():
        return False
    # A source equal to the target would mean copying a database into itself.
    main_file = target.execute('PRAGMA database_list').fetchone()[2]
    if source.resolve() == Path(main_file).resolve():
        return False
    allowed = tuple(tables)
    if not allowed or any(not t.replace('_', '').isalnum() for t in allowed):
        raise ValueError('Unsafe sidecar table name')

    target.execute('CREATE TABLE IF NOT EXISTS sidecar_imports '
                   '(name TEXT PRIMARY KEY, imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    target.commit()
    if target.execute('SELECT 1 FROM sidecar_imports WHERE name=?', (migration_key,)).fetchone():
        return False

    legacy = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        legacy.row_factory = sqlite3.Row
        legacy.execute('PRAGMA busy_timeout=10000')
        originals = {str(row[0]) for row in legacy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        copies = []
        for table in allowed:
            if table not in originals:
                continue
            old_cols = {str(r[1]) for r in legacy.execute(f'PRAGMA table_info("{table}")')}
            new_cols = [str(r[1]) for r in target.execute(f'PRAGMA table_info("{table}")')]
            cols = [name for name in new_cols if name in old_cols]
            if not cols:
                raise sqlite3.DatabaseError(f'Legacy table {table} contains no recognized columns')
            quoted = ','.join('"' + name + '"' for name in cols)
            rows = legacy.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
            copies.append((table, cols, rows))
        # Sidecar writes are the only write transaction. The projects DB is opened
        # read-only, so its other writers are not blocked by the copying phase.
        target.execute('BEGIN IMMEDIATE')
        try:
            for table, cols, rows in copies:
                quoted = ','.join('"' + name + '"' for name in cols)
                marks = ','.join('?' for _ in cols)
                target.executemany(
                    f'INSERT OR IGNORE INTO "{table}" ({quoted}) VALUES ({marks})',
                    [tuple(row[name] for name in cols) for row in rows],
                )
            target.execute('INSERT INTO sidecar_imports(name) VALUES(?)', (migration_key,))
            target.commit()
        except Exception:
            target.rollback()
            raise
        return True
    finally:
        legacy.close()
