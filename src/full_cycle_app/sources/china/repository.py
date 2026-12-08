from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable






from .db.books import BooksOperations
from .db.sources import SourcesOperations
from .db.tags import TagsOperations
from .db.toc import TocOperations
from .db.scans import ScansOperations

class ChineseProjectsDatabase(BooksOperations, SourcesOperations, TagsOperations, TocOperations, ScansOperations):
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self.conn = sqlite3.connect(
            str(self.db_path),
            isolation_level=None,
        )
        self.conn.row_factory = sqlite3.Row
        self._tx_depth = 0

        self._apply_pragmas()
        self._init_schema()

    # =========================
    # base
    # =========================
    def _apply_pragmas(self) -> None:
        try:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA synchronous = NORMAL")
            self.conn.execute("PRAGMA temp_store = MEMORY")
            self.conn.execute("PRAGMA cache_size = -50000")
            self.conn.execute("PRAGMA mmap_size = 268435456")
        except Exception as e:
            print(f"[CHINA_DB] pragma warning: {e}", flush=True)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception as e:
            print(f"[CHINA_DB] close error: {e}", flush=True)

    def execute(
        self,
        sql: str,
        params: tuple | list | None = None,
        *,
        commit: bool = False,
    ) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, tuple(params or ()))
        if commit and self._tx_depth <= 0:
            self.conn.commit()
        return cur

    def executemany(
        self,
        sql: str,
        seq_of_params: list[tuple] | tuple[tuple, ...],
        *,
        commit: bool = False,
    ) -> sqlite3.Cursor:
        cur = self.conn.executemany(sql, seq_of_params)
        if commit and self._tx_depth <= 0:
            self.conn.commit()
        return cur

    def fetchone(self, sql: str, params: tuple | list | None = None) -> sqlite3.Row | None:
        cur = self.conn.execute(sql, tuple(params or ()))
        return cur.fetchone()

    def fetchall(self, sql: str, params: tuple | list | None = None) -> list[sqlite3.Row]:
        cur = self.conn.execute(sql, tuple(params or ()))
        return list(cur.fetchall())

    def run_in_transaction(self, fn: Callable[[], Any]) -> Any:
        outermost = self._tx_depth == 0
        self._tx_depth += 1
        try:
            if outermost:
                self.conn.execute("BEGIN")
            result = fn()
            self._tx_depth -= 1
            if outermost:
                self.conn.commit()
            return result
        except Exception:
            self._tx_depth -= 1
            if outermost:
                self.conn.rollback()
            raise


    # =========================
    # schema
    # =========================
    def reset_database(self) -> None:
        self.conn.executescript(
            """
            DROP TABLE IF EXISTS book_tag_links;
            DROP TABLE IF EXISTS tag_aliases;
            DROP TABLE IF EXISTS main_tags;
            DROP TABLE IF EXISTS tag_defs;

            DROP TABLE IF EXISTS book_toc_entries;
            DROP TABLE IF EXISTS book_sources;
            DROP TABLE IF EXISTS books;
            DROP TABLE IF EXISTS scan_sessions;
            DROP TABLE IF EXISTS app_meta;
            """
        )
        self._init_schema()
        
    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                app_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cn_title TEXT NOT NULL DEFAULT '',
                ru_title TEXT NOT NULL DEFAULT '',
                en_title TEXT NOT NULL DEFAULT '',
                title_normalized TEXT NOT NULL DEFAULT '',
                chapter_count INTEGER NOT NULL DEFAULT 0,
                rulate_url TEXT NOT NULL DEFAULT '',
                rulate_status TEXT NOT NULL DEFAULT 'unknown',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_checked_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS book_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id INTEGER NOT NULL,
                domain TEXT NOT NULL DEFAULT '',
                book_url TEXT NOT NULL DEFAULT '',
                external_book_id TEXT NOT NULL DEFAULT '',
                chapter_count INTEGER NOT NULL DEFAULT 0,
                is_primary INTEGER NOT NULL DEFAULT 0,
                last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_scan_status TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(book_id, book_url),
                FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS book_toc_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id INTEGER NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                chapter_index INTEGER NOT NULL DEFAULT 0,
                chapter_title TEXT NOT NULL DEFAULT '',
                chapter_url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(book_id, source_url, chapter_url),
                FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS main_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cn_value TEXT NOT NULL DEFAULT '',
                en_value TEXT NOT NULL DEFAULT '',
                ru_value TEXT NOT NULL DEFAULT '',
                normalized_key TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(normalized_key)
            );

            CREATE TABLE IF NOT EXISTS tag_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                raw_value TEXT NOT NULL DEFAULT '',
                normalized_value TEXT NOT NULL DEFAULT '',
                lang TEXT NOT NULL DEFAULT '',
                main_tag_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(normalized_value),
                FOREIGN KEY(main_tag_id) REFERENCES main_tags(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS book_tag_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id INTEGER NOT NULL,
                tag_alias_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(book_id, tag_alias_id),
                FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE,
                FOREIGN KEY(tag_alias_id) REFERENCES tag_aliases(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS scan_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                domain TEXT NOT NULL DEFAULT '',
                range_from_id INTEGER NOT NULL DEFAULT 0,
                range_to_id INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TEXT NOT NULL DEFAULT '',
                found_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_books_cn_title
            ON books(cn_title);

            CREATE INDEX IF NOT EXISTS idx_books_ru_title
            ON books(ru_title);

            CREATE INDEX IF NOT EXISTS idx_books_en_title
            ON books(en_title);

            CREATE INDEX IF NOT EXISTS idx_books_title_normalized
            ON books(title_normalized);

            CREATE INDEX IF NOT EXISTS idx_books_rulate_status
            ON books(rulate_status);

            CREATE INDEX IF NOT EXISTS idx_sources_book_id
            ON book_sources(book_id);

            CREATE INDEX IF NOT EXISTS idx_sources_domain_ext
            ON book_sources(domain, external_book_id);

            CREATE INDEX IF NOT EXISTS idx_toc_book_id
            ON book_toc_entries(book_id);

            CREATE INDEX IF NOT EXISTS idx_toc_book_idx
            ON book_toc_entries(book_id, chapter_index);

            CREATE INDEX IF NOT EXISTS idx_main_tags_key
            ON main_tags(normalized_key);

            CREATE INDEX IF NOT EXISTS idx_tag_aliases_normalized
            ON tag_aliases(normalized_value);

            CREATE INDEX IF NOT EXISTS idx_tag_aliases_main
            ON tag_aliases(main_tag_id);

            CREATE INDEX IF NOT EXISTS idx_book_tag_links_book
            ON book_tag_links(book_id);

            CREATE INDEX IF NOT EXISTS idx_book_tag_links_alias
            ON book_tag_links(tag_alias_id);
            """
        )

        self._migrate_schema_if_needed()

        row = self.fetchone("SELECT id FROM app_meta WHERE id = 1")
        if row is None:
            self.execute(
                """
                INSERT INTO app_meta(id, app_name)
                VALUES (1, ?)
                """,
                ("china_projects",),
                commit=True,
            )

    def _migrate_schema_if_needed(self) -> None:
        self._ensure_column("books", "ru_title", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("books", "en_title", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("books", "title_normalized", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("books", "chapter_count", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("books", "rulate_url", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("books", "rulate_status", "TEXT NOT NULL DEFAULT 'unknown'")
        self._ensure_column("books", "notes", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("books", "last_checked_at", "TEXT NOT NULL DEFAULT ''")

        self._ensure_column("book_sources", "chapter_count", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("book_sources", "is_primary", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("book_sources", "last_seen_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")
        self._ensure_column("book_sources", "last_scan_status", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("book_sources", "last_error", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("book_sources", "updated_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")

        self._ensure_column("main_tags", "cn_value", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("main_tags", "en_value", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("main_tags", "ru_value", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("main_tags", "normalized_key", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("main_tags", "updated_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")

        self._ensure_column("tag_aliases", "raw_value", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("tag_aliases", "normalized_value", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("tag_aliases", "lang", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("tag_aliases", "main_tag_id", "INTEGER")
        self._ensure_column("tag_aliases", "updated_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")


    def _ensure_column(self, table_name: str, column_name: str, sql_type: str) -> None:
        cols = self.fetchall(f"PRAGMA table_info({table_name})")
        col_names = {str(r["name"]) for r in cols}
        if column_name in col_names:
            return
        self.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {sql_type}",
            commit=True,
        )

    # =========================
    # books
    # =========================














    # =========================
    # sources
    # =========================


     
     

















    # === MASS RU/EN EXPORT/IMPORT ===


















     




    # =========================
    # scan sessions
    # =========================


    # =========================
    # high-level upsert
    # =========================
