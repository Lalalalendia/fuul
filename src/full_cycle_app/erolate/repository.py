"""Persistent Rulate/Erolate mapping and migration-ad ledger (separate from ordinary ads)."""
from __future__ import annotations

import sqlite3
import json
from pathlib import Path
from threading import RLock
from full_cycle_app.erolate.core import erolate_book_url
from full_cycle_app.storage.sidecar_migration import import_legacy_tables_once


class ErolateStore:
    def __init__(self, path: str | Path, *, legacy_path: str | Path | None = None):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._conn = sqlite3.connect(str(target), check_same_thread=False, timeout=20)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=20000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS erolate_links (
              id INTEGER PRIMARY KEY,
              rulate_account_id INTEGER NOT NULL,
              erolate_user_id INTEGER NOT NULL,
              erolate_login TEXT NOT NULL DEFAULT '',
              last_sync_at TEXT,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              UNIQUE(rulate_account_id, erolate_user_id)
            );
            CREATE TABLE IF NOT EXISTS erolate_books (
              link_id INTEGER NOT NULL REFERENCES erolate_links(id),
              book_id INTEGER NOT NULL,
              title TEXT NOT NULL,
              active INTEGER NOT NULL DEFAULT 1,
              excluded INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(link_id, book_id)
            );
            CREATE TABLE IF NOT EXISTS erolate_matches (
              link_id INTEGER NOT NULL REFERENCES erolate_links(id),
              project_id INTEGER NOT NULL,
              book_id INTEGER NOT NULL,
              origin TEXT NOT NULL,
              matched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY(link_id, project_id),
              UNIQUE(link_id, book_id)
            );
            CREATE TABLE IF NOT EXISTS erolate_ad_log (
              link_id INTEGER NOT NULL,
              project_id INTEGER NOT NULL,
              rulate_chapter_id INTEGER NOT NULL,
              erolate_book_id INTEGER NOT NULL,
              html_hash TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN ('done','review','failed')),
              action TEXT NOT NULL DEFAULT '',
              last_error TEXT NOT NULL DEFAULT '',
              advertised_book_ids TEXT NOT NULL DEFAULT '[]',
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY(link_id, project_id, rulate_chapter_id)
            );
        """)
        # Additive migrations: preserve existing books, matches and remote logs.
        for table, column, ddl in (
            ("erolate_books", "excluded", "INTEGER NOT NULL DEFAULT 0"),
            ("erolate_ad_log", "advertised_book_ids", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            columns = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        self._conn.commit()
        # Fresh installations use only the sidecar. Existing installations keep
        # all book matches and remote advertising results after the first launch.
        import_legacy_tables_once(
            self._conn, legacy_path,
            tables=('erolate_links', 'erolate_books', 'erolate_matches', 'erolate_ad_log'),
            migration_key='erolate_from_projects_v1',
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add_link(self, *, rulate_account_id: int, erolate_user_id: int, erolate_login: str = "") -> int:
        aid, uid = int(rulate_account_id), int(erolate_user_id)
        if aid <= 0 or uid <= 0:
            raise ValueError("Оба аккаунта обязательны")
        with self._lock:
            self._conn.execute(
                "INSERT INTO erolate_links(rulate_account_id,erolate_user_id,erolate_login) VALUES(?,?,?) "
                "ON CONFLICT(rulate_account_id,erolate_user_id) DO UPDATE SET erolate_login=excluded.erolate_login",
                (aid, uid, str(erolate_login or "").strip()),
            )
            row = self._conn.execute(
                "SELECT id FROM erolate_links WHERE rulate_account_id=? AND erolate_user_id=?", (aid, uid)
            ).fetchone()
            self._conn.commit()
            return int(row[0])

    def list_links(self) -> list[dict]:
        with self._lock:
            return [dict(x) for x in self._conn.execute("SELECT * FROM erolate_links ORDER BY rulate_account_id, erolate_user_id")]

    def get_link(self, link_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM erolate_links WHERE id=?", (int(link_id),)).fetchone()
            return dict(row) if row else None

    def sync_books(self, link_id: int, books: list[dict]) -> int:
        # Never erase last known books/mappings on a broken or empty remote fetch.
        link_id = int(link_id)
        clean = {int(row["book_id"]): str(row["title"]).strip() for row in books if int(row.get("book_id") or 0) > 0 and str(row.get("title") or "").strip()}
        if not clean:
            raise ValueError("Erolate вернул пустой список: старые данные сохранены")
        with self._lock:
            if self.get_link(link_id) is None:
                raise ValueError("Связь аккаунтов не найдена")
            try:
                self._conn.execute("BEGIN")
                self._conn.execute("UPDATE erolate_books SET active=0 WHERE link_id=?", (link_id,))
                self._conn.executemany(
                    "INSERT INTO erolate_books(link_id,book_id,title,active) VALUES(?,?,?,1) "
                    "ON CONFLICT(link_id,book_id) DO UPDATE SET title=excluded.title,active=1",
                    [(link_id, bid, title) for bid, title in clean.items()],
                )
                self._conn.execute("UPDATE erolate_links SET last_sync_at=CURRENT_TIMESTAMP WHERE id=?", (link_id,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return len(clean)

    def list_books(self, link_id: int, *, active_only: bool = True,
                   include_excluded: bool = False) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT book_id, title, active, excluded FROM erolate_books WHERE link_id=? "
                + ("AND active=1 " if active_only else "")
                + ("" if include_excluded else "AND excluded=0 ")
                + "ORDER BY title COLLATE NOCASE, book_id",
                (int(link_id),),
            ).fetchall()
        return [{**dict(row), "url": erolate_book_url(int(row["book_id"]))} for row in rows]

    def set_book_excluded(self, link_id: int, book_id: int, excluded: bool) -> None:
        """Hide a remote book from this local catalog and ad pool only."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE erolate_books SET excluded=? WHERE link_id=? AND book_id=?",
                (int(bool(excluded)), int(link_id), int(book_id)),
            )
            if cursor.rowcount != 1:
                raise ValueError("Книга Erolate отсутствует в каталоге")
            self._conn.commit()

    def list_matches(self, link_id: int, *, active_only: bool = False) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("""
                SELECT m.project_id,m.book_id,m.origin,b.title,b.active,b.excluded,
                       m.matched_at
                FROM erolate_matches m
                JOIN erolate_books b ON b.link_id=m.link_id AND b.book_id=m.book_id
                WHERE m.link_id=?
            """ + (" AND b.active=1 AND b.excluded=0" if active_only else "") + " ORDER BY m.project_id", (int(link_id),)).fetchall()
        return [{**dict(row), "url": erolate_book_url(int(row["book_id"]))} for row in rows]

    def set_match(self, link_id: int, project_id: int, book_id: int, *, origin: str = "manual") -> None:
        link_id, project_id, book_id = int(link_id), int(project_id), int(book_id)
        if link_id <= 0 or project_id <= 0 or book_id <= 0:
            raise ValueError("Некорректное сопоставление")
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM erolate_books WHERE link_id=? AND book_id=? AND active=1 AND excluded=0", (link_id, book_id)
            ).fetchone()
            if not exists:
                raise ValueError("Книга Erolate отсутствует в актуальном каталоге")
            occupied = self._conn.execute(
                "SELECT project_id FROM erolate_matches WHERE link_id=? AND book_id=?", (link_id, book_id)
            ).fetchone()
            if occupied and int(occupied[0]) != project_id:
                raise ValueError("Книга Erolate уже сопоставлена с другой книгой Rulate")
            self._conn.execute(
                "INSERT INTO erolate_matches(link_id,project_id,book_id,origin) VALUES(?,?,?,?) "
                "ON CONFLICT(link_id,project_id) DO UPDATE SET book_id=excluded.book_id,origin=excluded.origin,matched_at=CURRENT_TIMESTAMP",
                (link_id, project_id, book_id, origin),
            )
            self._conn.commit()

    def drop_match(self, link_id: int, project_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM erolate_matches WHERE link_id=? AND project_id=?", (int(link_id), int(project_id)))
            self._conn.commit()

    def get_ad_states(self, link_id: int) -> dict[int, list[dict]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM erolate_ad_log WHERE link_id=? ORDER BY updated_at DESC", (int(link_id),)
            ).fetchall()
        result: dict[int, list[dict]] = {}
        for row in rows:
            value = dict(row)
            try:
                value["advertised_book_ids"] = json.loads(str(value.get("advertised_book_ids") or "[]"))
            except (TypeError, ValueError):
                value["advertised_book_ids"] = []
            result.setdefault(int(value["project_id"]), []).append(value)
        return result

    def mark_ad(self, *, link_id: int, project_id: int, rulate_chapter_id: int, erolate_book_id: int,
                html_hash: str, status: str, action: str = "", error: str = "",
                advertised_book_ids: list[int] | None = None) -> None:
        if status not in {"done", "review", "failed"}:
            raise ValueError("Некорректный статус рекламы")
        ids_json = (json.dumps([int(x) for x in advertised_book_ids])
                    if advertised_book_ids is not None else None)
        with self._lock:
            try:
                self._conn.execute(
                """INSERT INTO erolate_ad_log(
                   link_id,project_id,rulate_chapter_id,erolate_book_id,
                   html_hash,status,action,last_error,advertised_book_ids)
                   VALUES(?,?,?,?,?,?,?,?,COALESCE(?,'[]'))
                   ON CONFLICT(link_id,project_id,rulate_chapter_id)
                   DO UPDATE SET erolate_book_id=excluded.erolate_book_id,
                   html_hash=excluded.html_hash, status=excluded.status,
                   action=excluded.action,last_error=excluded.last_error,
                   advertised_book_ids=COALESCE(?,erolate_ad_log.advertised_book_ids),
                   updated_at=CURRENT_TIMESTAMP""",
                    (int(link_id), int(project_id), int(rulate_chapter_id), int(erolate_book_id),
                     str(html_hash), str(status), str(action), str(error)[:900], ids_json, ids_json),
                )
                self._conn.commit()
            except sqlite3.Error:
                # Never strand a transaction after a failed status write. A
                # second attempt can then succeed when the other writer exits.
                self._conn.rollback()
                raise
