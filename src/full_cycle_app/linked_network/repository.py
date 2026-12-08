"""Crash-resilient ledger for related-book links; backed-up isolated SQLite file."""
from __future__ import annotations

from pathlib import Path
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Iterable, Mapping
from collections import Counter
import json
import sqlite3

from .core import HOSTS
from full_cycle_app.storage.sidecar_migration import import_legacy_tables_once


class NetworkStore:
    def __init__(self, path: str | Path, *, legacy_path: str | Path | None = None):
        self._lock = RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute('PRAGMA busy_timeout=20000')
        self._conn.execute('PRAGMA journal_mode=WAL')
        with self._lock:
            self._conn.executescript('''
                CREATE TABLE IF NOT EXISTS connected_network_managed (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    source_book_id INTEGER NOT NULL, target_book_id INTEGER NOT NULL,
                    verified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site, scope_id, source_book_id, target_book_id)
                );
                CREATE INDEX IF NOT EXISTS idx_connected_network_managed_scope
                    ON connected_network_managed(site,scope_id);
                CREATE TABLE IF NOT EXISTS connected_network_protected (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    source_book_id INTEGER NOT NULL, target_book_id INTEGER NOT NULL,
                    protected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,source_book_id,target_book_id)
                );
                CREATE TABLE IF NOT EXISTS connected_network_snapshot (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    source_book_id INTEGER NOT NULL, target_ids TEXT NOT NULL,
                    scan_id TEXT NOT NULL, checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,source_book_id)
                );
                CREATE TABLE IF NOT EXISTS connected_network_members (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL, book_id INTEGER NOT NULL,
                    completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,book_id)
                );
                CREATE TABLE IF NOT EXISTS connected_network_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    source_book_id INTEGER NOT NULL,
                    target_book_id INTEGER NOT NULL DEFAULT 0,
                    event TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_connected_network_events_scope
                    ON connected_network_events(site,scope_id,id);
                CREATE TABLE IF NOT EXISTS connected_network_groups (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    group_key TEXT NOT NULL, member_ids TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '', scan_id TEXT NOT NULL DEFAULT '',
                    pending_scan_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'new',
                    scan_completed_at TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,group_key)
                );
                CREATE TABLE IF NOT EXISTS connected_network_group_scans (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    scan_id TEXT NOT NULL, source_book_id INTEGER NOT NULL,
                    target_ids TEXT NOT NULL,
                    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,scan_id,source_book_id)
                );
                CREATE TABLE IF NOT EXISTS connected_network_scan_skips (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    scan_id TEXT NOT NULL, source_book_id INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(site,scope_id,scan_id,source_book_id)
                );
                CREATE INDEX IF NOT EXISTS idx_connected_network_scan_skips
                    ON connected_network_scan_skips(site,scope_id,scan_id);
                CREATE TABLE IF NOT EXISTS connected_network_group_edges (
                    site TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    group_key TEXT NOT NULL, source_book_id INTEGER NOT NULL,
                    target_book_id INTEGER NOT NULL,
                    PRIMARY KEY(site,scope_id,group_key,source_book_id,target_book_id)
                );
                CREATE INDEX IF NOT EXISTS idx_connected_network_group_edges
                    ON connected_network_group_edges(site,scope_id,source_book_id,target_book_id);
            ''')
            self._conn.commit()
            import_legacy_tables_once(
                self._conn, legacy_path,
                tables=('connected_network_managed', 'connected_network_snapshot',
                        'connected_network_members', 'connected_network_events'),
                migration_key='connected_network_from_projects_v1',
            )

    def close(self):
        with self._lock:
            self._conn.close()

    @staticmethod
    def _scope(site: str, scope_id: int):
        if site not in HOSTS or int(scope_id) <= 0:
            raise ValueError('Некорректный сайт / аккаунт')
        return site, int(scope_id)

    @staticmethod
    def _rows_for_storage(targets: Iterable[int] | Mapping[int, dict]) -> list[int]:
        """Store every physical table row, not just each distinct target.

        Older snapshots contain unique IDs and are still readable. A browser
        scan passes its target->row metadata mapping and retains multiplicity
        in the existing target_ids JSON column without a schema migration.
        """
        if isinstance(targets, Mapping):
            rows = []
            for target, data in targets.items():
                count = int(data.get('row_count', 1)) if isinstance(data, Mapping) else 1
                if count < 1 or count > 10000:
                    raise ValueError('Некорректное количество строк связанного перевода')
                rows.extend([int(target)] * count)
        else:
            rows = [int(target) for target in targets]
        if any(not target for target in rows):
            raise ValueError('Неизвестный ID в таблице связанных переводов')
        return sorted(rows)

    def mark_snapshot(self, site: str, scope_id: int, source: int,
                      targets: Iterable[int], scan_id: str):
        site, scope_id = self._scope(site, scope_id)
        ids = self._rows_for_storage(targets)
        if int(source) <= 0 or int(source) in ids or not scan_id:
            raise ValueError('Некорректный снимок связанных переводов')
        with self._lock:
            self._conn.execute('''INSERT INTO connected_network_snapshot
                (site,scope_id,source_book_id,target_ids,scan_id)
                VALUES(?,?,?,?,?)
                ON CONFLICT(site,scope_id,source_book_id)
                DO UPDATE SET target_ids=excluded.target_ids,scan_id=excluded.scan_id,
                              checked_at=CURRENT_TIMESTAMP''',
                (site,scope_id,int(source),json.dumps(ids),scan_id))
            self._conn.commit()

    def mark_scan_skipped(self, site: str, scope_id: int, source: int,
                          scan_id: str, reason: str) -> None:
        """An inaccessible source is not a verified source with zero links."""
        site, scope_id = self._scope(site, scope_id)
        if int(source) <= 0 or not scan_id:
            raise ValueError('Invalid scan skip')
        with self._lock:
            self._conn.execute('''INSERT INTO connected_network_scan_skips
                (site,scope_id,scan_id,source_book_id,reason) VALUES(?,?,?,?,?)
                ON CONFLICT(site,scope_id,scan_id,source_book_id)
                DO UPDATE SET reason=excluded.reason,checked_at=CURRENT_TIMESTAMP''',
                (site,scope_id,scan_id,int(source),str(reason)[:400]))
            # Reject a contradictory success in the SAME scan; other scans
            # and previously completed group snapshots are not modified.
            self._conn.execute('''DELETE FROM connected_network_group_scans
                WHERE site=? AND scope_id=? AND scan_id=? AND source_book_id=?''',
                (site,scope_id,scan_id,int(source)))
            self._conn.execute('''DELETE FROM connected_network_snapshot
                WHERE site=? AND scope_id=? AND scan_id=? AND source_book_id=?''',
                (site,scope_id,scan_id,int(source)))
            self._conn.commit()

    def scan_skips(self, site: str, scope_id: int, scan_id: str) -> dict[int, str]:
        site, scope_id = self._scope(site, scope_id)
        if not scan_id:
            return {}
        with self._lock:
            rows = self._conn.execute('''SELECT source_book_id,reason
                FROM connected_network_scan_skips
                WHERE site=? AND scope_id=? AND scan_id=?''',
                (site,scope_id,scan_id)).fetchall()
        return {int(row['source_book_id']): str(row['reason']) for row in rows}

    def verified_snapshot(self, site: str, scope_id: int,
                          book_ids: Iterable[int], scan_id: str) -> dict[int, set[int]]:
        site, scope_id = self._scope(site, scope_id)
        required = {int(x) for x in book_ids}
        if not required or not scan_id:
            raise ValueError('Не выполнена сверка всех книг с сайтом')
        with self._lock:
            rows = self._conn.execute('''SELECT source_book_id,target_ids FROM connected_network_snapshot
                WHERE site=? AND scope_id=? AND scan_id=?''', (site,scope_id,scan_id)).fetchall()
        actual = {int(row['source_book_id']): set(json.loads(row['target_ids'])) for row in rows}
        skipped = set(self.scan_skips(site, scope_id, scan_id))
        if (set(actual) & skipped) or (set(actual) | skipped) != required:
            raise ValueError('Данные о связях неполные или относятся к другой проверке')
        return actual

    def managed(self, site: str, scope_id: int) -> dict[int, set[int]]:
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            rows = self._conn.execute('''SELECT m.source_book_id,m.target_book_id
                FROM connected_network_managed AS m
                WHERE m.site=? AND m.scope_id=? AND NOT EXISTS (
                    SELECT 1 FROM connected_network_protected AS p
                    WHERE p.site=m.site AND p.scope_id=m.scope_id
                      AND p.source_book_id=m.source_book_id
                      AND p.target_book_id=m.target_book_id
                ) AND NOT EXISTS (
                    SELECT 1 FROM connected_network_group_edges AS g
                    WHERE g.site=m.site AND g.scope_id=m.scope_id
                      AND g.source_book_id=m.source_book_id
                      AND g.target_book_id=m.target_book_id
                )''', (site,scope_id)).fetchall()
        result: dict[int,set[int]] = {}
        for row in rows:
            result.setdefault(int(row[0]), set()).add(int(row[1]))
        return result

    def is_managed(self, site: str, scope_id: int, source: int, target: int) -> bool:
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            return self._conn.execute('''SELECT 1 FROM connected_network_managed WHERE
                site=? AND scope_id=? AND source_book_id=? AND target_book_id=?
                AND NOT EXISTS (
                    SELECT 1 FROM connected_network_protected WHERE
                        site=? AND scope_id=? AND source_book_id=? AND target_book_id=?)
                AND NOT EXISTS (
                    SELECT 1 FROM connected_network_group_edges WHERE
                        site=? AND scope_id=? AND source_book_id=? AND target_book_id=?)''',
                (site,scope_id,int(source),int(target),
                 site,scope_id,int(source),int(target),
                 site,scope_id,int(source),int(target))).fetchone() is not None

    def confirmed_add(self, site: str, scope_id: int, source: int, target: int, *,
                      protected: bool = False, group_key: str = ''):
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            self._conn.execute('''INSERT OR IGNORE INTO connected_network_managed
                (site,scope_id,source_book_id,target_book_id) VALUES(?,?,?,?)''',
                (site,scope_id,int(source),int(target)))
            if protected:
                self._conn.execute('''INSERT OR IGNORE INTO connected_network_protected
                    (site,scope_id,source_book_id,target_book_id) VALUES(?,?,?,?)''',
                    (site,scope_id,int(source),int(target)))
            if group_key:
                # Until group completion the new edge must not be removed by
                # a whole-catalog run after an interruption or app restart.
                self._conn.execute('''INSERT OR IGNORE INTO connected_network_group_edges
                    (site,scope_id,group_key,source_book_id,target_book_id)
                    VALUES(?,?,?,?,?)''',
                    (site,scope_id,str(group_key),int(source),int(target)))
            self._conn.commit()
        self.log(site,scope_id,source,target,'verified_add')

    def protect_links(self, site: str, scope_id: int,
                      edges: Iterable[tuple[int, int]]):
        """Pin confirmed group connections against later whole-catalog rewrites."""
        site, scope_id = self._scope(site, scope_id)
        values = sorted({(int(s), int(t)) for s, t in edges if int(s) > 0 and int(t) > 0 and s != t})
        with self._lock:
            self._conn.executemany('''INSERT OR IGNORE INTO connected_network_protected
                (site,scope_id,source_book_id,target_book_id) VALUES(?,?,?,?)''',
                [(site,scope_id,s,t) for s,t in values])
            self._conn.commit()

    def confirmed_remove(self, site: str, scope_id: int, source: int, target: int):
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            if self._conn.execute('''SELECT 1 FROM connected_network_protected
                WHERE site=? AND scope_id=? AND source_book_id=? AND target_book_id=?''',
                (site,scope_id,int(source),int(target))).fetchone():
                raise ValueError('Связь защищена выбранной сетью и не может быть удалена')
            if self._conn.execute('''SELECT 1 FROM connected_network_group_edges
                WHERE site=? AND scope_id=? AND source_book_id=? AND target_book_id=?''',
                (site,scope_id,int(source),int(target))).fetchone():
                raise ValueError('Связь используется сохранённой сетью и не может быть удалена')
            self._conn.execute('''DELETE FROM connected_network_managed
                WHERE site=? AND scope_id=? AND source_book_id=? AND target_book_id=?''',
                (site,scope_id,int(source),int(target)))
            self._conn.commit()
        self.log(site,scope_id,source,target,'verified_remove')

    def log(self, site: str, scope_id: int, source: int, target: int, event: str, detail: str = ''):
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            self._conn.execute('''INSERT INTO connected_network_events
                (site,scope_id,source_book_id,target_book_id,event,detail)
                VALUES(?,?,?,?,?,?)''', (site,scope_id,int(source),int(target),str(event)[:64],str(detail)[:700]))
            self._conn.commit()

    def recent(self, site: str, scope_id: int, limit: int = 40) -> list[dict]:
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            rows = self._conn.execute('''SELECT * FROM connected_network_events
                WHERE site=? AND scope_id=? ORDER BY id DESC LIMIT ?''',
                (site,scope_id,max(1,min(int(limit),300)))).fetchall()
        return [dict(row) for row in rows]

    def members(self, site: str, scope_id: int) -> set[int]:
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            rows = self._conn.execute('''SELECT book_id FROM connected_network_members
                WHERE site=? AND scope_id=?''', (site,scope_id)).fetchall()
        return {int(row[0]) for row in rows}

    def set_members(self, site: str, scope_id: int, book_ids: Iterable[int]):
        """Only call after *all* approved links were remotely verified."""
        site, scope_id = self._scope(site, scope_id)
        ids = sorted({int(x) for x in book_ids if int(x) > 0})
        with self._lock:
            self._conn.execute('BEGIN')
            try:
                self._conn.execute('''DELETE FROM connected_network_members WHERE site=? AND scope_id=?''', (site,scope_id))
                self._conn.executemany('''INSERT INTO connected_network_members(site,scope_id,book_id)
                    VALUES(?,?,?)''', [(site,scope_id,x) for x in ids])
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @staticmethod
    def group_key(book_ids: Iterable[int]) -> str:
        ids = sorted({int(x) for x in book_ids})
        if len(ids) < 2 or ids[0] <= 0:
            raise ValueError('Для сети нужны минимум две корректные книги')
        return sha256(','.join(map(str, ids)).encode('ascii')).hexdigest()[:24]

    @staticmethod
    def _members(book_ids: Iterable[int]) -> list[int]:
        ids = sorted({int(x) for x in book_ids})
        if len(ids) < 2 or ids[0] <= 0:
            raise ValueError('Для сети нужны минимум две книги')
        return ids

    def begin_group_scan(self, site: str, scope_id: int,
                         book_ids: Iterable[int], scan_id: str) -> str:
        """Save the selection, but do not publish an incomplete scan."""
        site, scope_id = self._scope(site, scope_id)
        ids = self._members(book_ids)
        if not scan_id:
            raise ValueError('Пустой ID проверки')
        key = self.group_key(ids)
        with self._lock:
            self._conn.execute('''INSERT INTO connected_network_groups
                (site,scope_id,group_key,member_ids,name,pending_scan_id,status)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(site,scope_id,group_key) DO UPDATE SET
                    pending_scan_id=excluded.pending_scan_id,
                    status='scanning',updated_at=CURRENT_TIMESTAMP''',
                (site,scope_id,key,json.dumps(ids),f'Сеть: {len(ids)} книг',scan_id,'scanning'))
            self._conn.commit()
        return key

    def resumable_group_scan(self, site: str, scope_id: int,
                             book_ids: Iterable[int], max_minutes: int = 30
                             ) -> tuple[str,set[int]] | None:
        """Return a recent partial first pass and its already scanned sources.

        A completed scan is never silently mixed with a different scan. Older
        partial passes are not reused: the next attempt starts from scratch.
        """
        site,scope_id=self._scope(site,scope_id)
        ids=self._members(book_ids)
        group=self.group(site,scope_id,ids)
        if (not group or group['status'] not in ('scanning','scan_failed') or
                not group['pending_scan_id']):
            return None
        try:
            began=datetime.fromisoformat(group['updated_at']).replace(tzinfo=timezone.utc)
        except (TypeError,ValueError):
            return None
        age=datetime.now(timezone.utc)-began
        if age < timedelta(0) or age > timedelta(minutes=max_minutes):
            return None
        with self._lock:
            rows=self._conn.execute('''SELECT source_book_id,checked_at
                FROM connected_network_group_scans
                WHERE site=? AND scope_id=? AND scan_id=?''',
                (site,scope_id,group['pending_scan_id'])).fetchall()
        complete={int(row[0]) for row in rows}
        skipped = self.scan_skips(site,scope_id,group['pending_scan_id'])
        if complete & set(skipped):
            return None
        complete.update(skipped)
        if not complete <= set(ids):
            return None
        if rows:
            oldest=min(datetime.fromisoformat(row['checked_at']).replace(tzinfo=timezone.utc)
                       for row in rows)
            if datetime.now(timezone.utc)-oldest > timedelta(minutes=max_minutes):
                return None
        return group['pending_scan_id'],complete

    @staticmethod
    def _group_dict(row) -> dict:
        value = dict(row)
        value['members'] = json.loads(value.pop('member_ids'))
        return value

    def group(self, site: str, scope_id: int, book_ids: Iterable[int]) -> dict | None:
        site, scope_id = self._scope(site, scope_id)
        key = self.group_key(book_ids)
        with self._lock:
            row = self._conn.execute('''SELECT * FROM connected_network_groups
                WHERE site=? AND scope_id=? AND group_key=?''',
                (site,scope_id,key)).fetchone()
        return self._group_dict(row) if row else None

    def list_groups(self, site: str, scope_id: int) -> list[dict]:
        site, scope_id = self._scope(site, scope_id)
        with self._lock:
            rows = self._conn.execute('''SELECT * FROM connected_network_groups
                WHERE site=? AND scope_id=? ORDER BY updated_at DESC,group_key''',
                (site,scope_id)).fetchall()
        return [self._group_dict(row) for row in rows]

    def rename_group(self, site: str, scope_id: int, book_ids: Iterable[int], name: str):
        site, scope_id = self._scope(site, scope_id)
        name = str(name or '').strip()[:100]
        if not name:
            raise ValueError('Введите название сети')
        with self._lock:
            self._conn.execute('''UPDATE connected_network_groups SET name=?,updated_at=CURRENT_TIMESTAMP
                WHERE site=? AND scope_id=? AND group_key=?''',
                (name,site,scope_id,self.group_key(book_ids)))
            self._conn.commit()

    def mark_group_scan_row(self, site: str, scope_id: int, group_key: str,
                            source: int, targets: Iterable[int], scan_id: str):
        site, scope_id = self._scope(site, scope_id)
        values = self._rows_for_storage(targets)
        if int(source) <= 0 or int(source) in values:
            raise ValueError('Недопустимая строка снимка сети')
        with self._lock:
            row = self._conn.execute('''SELECT member_ids,pending_scan_id,scan_id
                FROM connected_network_groups WHERE site=? AND scope_id=? AND group_key=?''',
                (site,scope_id,group_key)).fetchone()
            if not row or scan_id not in (row['pending_scan_id'],row['scan_id']) or not scan_id:
                raise ValueError('Снимок относится к другой группе или проходу')
            if int(source) not in json.loads(row['member_ids']):
                raise ValueError('Книга не входит в выбранную группу')
            self._conn.execute('''INSERT INTO connected_network_group_scans
                (site,scope_id,scan_id,source_book_id,target_ids)
                VALUES(?,?,?,?,?) ON CONFLICT(site,scope_id,scan_id,source_book_id)
                DO UPDATE SET target_ids=excluded.target_ids,checked_at=CURRENT_TIMESTAMP''',
                (site,scope_id,scan_id,int(source),json.dumps(values)))
            self._conn.commit()

    def group_row_multiplicities(self, site: str, scope_id: int,
                                 book_ids: Iterable[int], scan_id: str,
                                 *, group_key: str = ''
                                 ) -> dict[int, dict[int, int]]:
        """Get per-target physical row counts for a specific completed scan.

        Never read another group's or a newer unfinished pass's rows.
        """
        site, scope_id = self._scope(site, scope_id)
        ids = set(self._members(book_ids))
        key = str(group_key or self.group_key(ids))
        with self._lock:
            meta = self._conn.execute('''SELECT scan_id,member_ids FROM connected_network_groups
                WHERE site=? AND scope_id=? AND group_key=?''',
                (site, scope_id, key)).fetchone()
            if not meta or meta['scan_id'] != scan_id or not scan_id:
                raise ValueError('Проверка строк связей относится к другому проходу')
            selected = set(json.loads(meta['member_ids']))
            if ids != selected - set(self.scan_skips(site,scope_id,scan_id)):
                raise ValueError('Неверный состав доступных книг второго прохода')
            rows = self._conn.execute('''SELECT source_book_id,target_ids
                FROM connected_network_group_scans
                WHERE site=? AND scope_id=? AND scan_id=?''',
                (site, scope_id, scan_id)).fetchall()
        counts = {int(row['source_book_id']): dict(Counter(
            int(x) for x in json.loads(row['target_ids']))) for row in rows}
        if set(counts) != ids:
            raise ValueError('Не все книги имеют подтверждённые строки связей')
        return counts

    def finish_group_scan(self, site: str, scope_id: int,
                          book_ids: Iterable[int], scan_id: str) -> dict[int,set[int]]:
        site, scope_id = self._scope(site, scope_id)
        ids = self._members(book_ids)
        key = self.group_key(ids)
        with self._lock:
            row = self._conn.execute('''SELECT pending_scan_id FROM connected_network_groups
                WHERE site=? AND scope_id=? AND group_key=?''', (site,scope_id,key)).fetchone()
            if not row or row['pending_scan_id'] != scan_id:
                raise ValueError('Эта проверка не принадлежит выбранной группе')
            rows = self._conn.execute('''SELECT source_book_id,target_ids
                FROM connected_network_group_scans WHERE site=? AND scope_id=? AND scan_id=?''',
                (site,scope_id,scan_id)).fetchall()
            snapshot = {int(r['source_book_id']): set(json.loads(r['target_ids'])) for r in rows}
            skipped = set(self.scan_skips(site,scope_id,scan_id))
            if (set(snapshot) & skipped) or (set(snapshot) | skipped) != set(ids):
                raise ValueError('Первый проход не завершён: не все книги прочитаны')
            self._conn.execute('''UPDATE connected_network_groups
                SET scan_id=?,pending_scan_id='',scan_completed_at=CURRENT_TIMESTAMP,
                    status='scanned',updated_at=CURRENT_TIMESTAMP
                WHERE site=? AND scope_id=? AND group_key=?''',
                (scan_id,site,scope_id,key))
            self._conn.commit()
            return snapshot

    def group_snapshot(self, site: str, scope_id: int,
                       book_ids: Iterable[int]) -> tuple[dict, dict[int,set[int]]]:
        site, scope_id = self._scope(site, scope_id)
        ids = self._members(book_ids)
        meta = self.group(site,scope_id,ids)
        if not meta or not meta['scan_id']:
            raise ValueError('Для группы ещё нет завершённого первого прохода')
        with self._lock:
            rows = self._conn.execute('''SELECT source_book_id,target_ids
                FROM connected_network_group_scans WHERE site=? AND scope_id=? AND scan_id=?''',
                (site,scope_id,meta['scan_id'])).fetchall()
        snapshot = {int(r['source_book_id']): set(json.loads(r['target_ids'])) for r in rows}
        skipped = self.scan_skips(site,scope_id,meta['scan_id'])
        if (set(snapshot) & set(skipped) or
                (set(snapshot) | set(skipped)) != set(ids)):
            raise ValueError('Сохранённый снимок группы повреждён или неполон')
        meta['skipped'] = skipped
        meta['available_members'] = sorted(snapshot)
        return meta, snapshot

    def group_status(self, site: str, scope_id: int, book_ids: Iterable[int],
                     status: str, *, scan_id: str = ''):
        site, scope_id = self._scope(site, scope_id)
        if status not in ('scanned','applying','partial','complete','scan_failed'):
            raise ValueError('Некорректное состояние сети')
        with self._lock:
            if scan_id:
                row = self._conn.execute('''SELECT scan_id FROM connected_network_groups
                    WHERE site=? AND scope_id=? AND group_key=?''',
                    (site,scope_id,self.group_key(book_ids))).fetchone()
                if not row or row['scan_id'] != scan_id:
                    raise ValueError('Изменился снимок сети; операция остановлена')
            self._conn.execute('''UPDATE connected_network_groups
                SET status=?,pending_scan_id=CASE WHEN ?='scan_failed'
                    THEN pending_scan_id ELSE '' END,updated_at=CURRENT_TIMESTAMP
                WHERE site=? AND scope_id=? AND group_key=?''',
                (status,status,site,scope_id,self.group_key(book_ids)))
            self._conn.commit()

    def finish_group(self, site: str, scope_id: int, book_ids: Iterable[int],
                     scan_id: str, required_edges: Iterable[tuple[int,int]],
                     *, active_book_ids: Iterable[int] | None = None):
        """Replace this group's dependencies atomically; keep other groups."""
        site, scope_id = self._scope(site, scope_id)
        selected = set(self._members(book_ids))
        ids = set(int(x) for x in active_book_ids) if active_book_ids is not None else selected
        key = self.group_key(selected)
        expected = selected - set(self.scan_skips(site,scope_id,scan_id))
        if ids != expected or len(ids) < 2:
            raise ValueError('Нельзя завершить сеть с пропущенными или неизвестными книгами')
        edges = sorted({(int(s),int(t)) for s,t in required_edges
                        if int(s) in ids and int(t) in ids and s != t})
        with self._lock:
            row = self._conn.execute('''SELECT scan_id FROM connected_network_groups
                WHERE site=? AND scope_id=? AND group_key=?''', (site,scope_id,key)).fetchone()
            if not row or row['scan_id'] != scan_id:
                raise ValueError('Снимок группы устарел; нельзя подтвердить сеть')
            self._conn.execute('BEGIN')
            try:
                self._conn.execute('''DELETE FROM connected_network_group_edges
                    WHERE site=? AND scope_id=? AND group_key=?''', (site,scope_id,key))
                self._conn.executemany('''INSERT INTO connected_network_group_edges
                    (site,scope_id,group_key,source_book_id,target_book_id) VALUES(?,?,?,?,?)''',
                    [(site,scope_id,key,s,t) for s,t in edges])
                self._conn.execute('''UPDATE connected_network_groups SET status='complete',
                    updated_at=CURRENT_TIMESTAMP WHERE site=? AND scope_id=? AND group_key=?''',
                    (site,scope_id,key))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def all_managed(self, site: str, scope_id: int) -> dict[int,set[int]]:
        """All tool-created edges, including those protected by saved groups."""
        site,scope_id = self._scope(site,scope_id)
        with self._lock:
            rows=self._conn.execute('''SELECT source_book_id,target_book_id
                FROM connected_network_managed WHERE site=? AND scope_id=?''',
                (site,scope_id)).fetchall()
        result: dict[int,set[int]]={}
        for row in rows:
            result.setdefault(int(row[0]),set()).add(int(row[1]))
        return result
