"""User's book funnel decisions, stored in the existing Full Cycle projects DB.

A book can be selected or active *without* being registered on Rulate.
Only this small auxiliary table is written. China Manager remains untouched.
Account bindings, translations and existing project IDs are never modified.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3
import uuid
from typing import Iterable, Mapping

from .activation import _safe_catalog_data

STAGES = frozenset({'found', 'selected', 'active', 'excluded', 'paused'})


def _snapshot_before_funnel_change(store) -> Path:
    directory = Path(store.db_path).parent / 'book_link_backups'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
    destination = directory / f'projects_before_funnel_{token}.sqlite3'
    temporary = directory / f'.projects_before_funnel_{token}.partial'
    out = None
    try:
        fd = os.open(str(temporary), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        out = sqlite3.connect(str(temporary))
        store._conn.backup(out)
        if out.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('SQLite backup integrity check failed')
        out.close()
        out = None
        os.replace(temporary, destination)
        return destination
    finally:
        if out is not None:
            out.close()
        if temporary.exists():
            temporary.unlink()


def set_funnel_stage(
    store,
    *,
    data_dir: Path | str,
    targets: Iterable[Mapping],
    stage: str,
    external_china_db: Path | str | None = None,
) -> tuple[int, Path | None]:
    """Batch-select books atomically; save a backup before actual modifications.

    `targets` may be existing project rows or independent catalog candidates.
    A passed catalog identity is always rechecked before any write, including
    its creation timestamp/title, preventing numeric ID reuse or file swaps.
    `found` is a real explicit choice; existing project data is untouched.
    """
    value = str(stage).strip().lower()
    if value not in STAGES:
        raise ValueError('Unknown funnel stage')
    root = Path(data_dir)
    rows: list[tuple[str, str, int, str, str, str | None, str | None]] = []
    seen: set[tuple[str, str, int]] = set()
    for target in targets:
        pid = int(target.get('project_id') or 0)
        if pid > 0:
            kind, path, bid, created_at, cn_title = 'project', '', pid, '', ''
        else:
            kind = str(target.get('catalog') or '')
            bid = int(target.get('china_book_id') or 0)
            if kind not in ('full', 'standalone', 'external') or bid <= 0:
                raise ValueError('Catalog book is missing a valid identity')
            actual_kind, path, details = _safe_catalog_data(root, kind, bid, external_china_db)
            if actual_kind != kind:
                raise ValueError('Catalog identity changed')
            created_at = str(details['created_at'])
            cn_title = str(details.get('cn_title') or '')
            if (str(target.get('catalog_created_at') or '') != created_at
                    or str(target.get('catalog_cn_title') or '') != cn_title
                    or str(target.get('catalog_db_path') or '') != path):
                raise ValueError('Catalog book changed; refresh before selecting it')
        key = (kind, path, bid)
        if key in seen:
            continue
        seen.add(key)
        rows.append((kind, path, bid, created_at, cn_title,
                     str(target.get('funnel_explicit') or '') if 'funnel_explicit' in target else None,
                     str(target.get('lifecycle_status') or '') if pid > 0 else None))
    if not rows:
        return 0, None
    with store._lock:
        db = store._conn
        planned: list[tuple[str, str, int, str, str, str]] = []
        for kind, path, bid, created_at, cn_title, expected_explicit, expected_lifecycle in rows:
            project_row = (db.execute('SELECT lifecycle_status FROM projects WHERE id=?', (bid,)).fetchone()
                           if kind == 'project' else None)
            if kind == 'project' and project_row is None:
                raise ValueError('Project was removed; refresh the catalog')
            old = db.execute(
                'SELECT stage,catalog_created_at,catalog_cn_title FROM book_funnel_choices '
                'WHERE catalog_kind=? AND catalog_path=? AND catalog_book_id=?',
                (kind, path, bid),
            ).fetchone()
            if old is not None and kind != 'project' and (
                str(old['catalog_created_at']) != created_at or str(old['catalog_cn_title']) != cn_title
            ):
                raise ValueError('Catalog ID was reused; old selection requires manual review')
            old_value = str(old['stage']) if old is not None else None
            if expected_explicit is not None and (old_value or '') != expected_explicit:
                raise ValueError('Selection changed; refresh the book list')
            if (project_row is not None and expected_lifecycle
                    and expected_lifecycle != str(project_row['lifecycle_status'])):
                raise ValueError('Project status changed; refresh the book list')
            required_lifecycle = 'active' if value == 'active' else 'archive'
            if old_value != value or (project_row is not None and str(project_row['lifecycle_status']) != required_lifecycle):
                planned.append((kind, path, bid, created_at, cn_title, value))
        if not planned:
            return 0, None
        backup = _snapshot_before_funnel_change(store)
        try:
            db.execute('BEGIN IMMEDIATE')
            for kind, path, bid, created_at, cn_title, new_value in planned:
                db.execute(
                    'INSERT INTO book_funnel_choices '
                    '(catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title,stage) '
                    'VALUES (?,?,?,?,?,?) ON CONFLICT(catalog_kind,catalog_path,catalog_book_id) '
                    'DO UPDATE SET stage=excluded.stage,updated_at=CURRENT_TIMESTAMP',
                    (kind, path, bid, created_at, cn_title, new_value),
                )
                if kind == 'project':
                    # Existing authorun and monitors use this legacy lifecycle.
                    # Do not leave a "selected" book executing in the background.
                    db.execute(
                        'UPDATE projects SET lifecycle_status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                        ('active' if new_value == 'active' else 'archive', bid),
                    )
            db.commit()
        except Exception:
            db.rollback()
            raise
    return len(planned), backup
