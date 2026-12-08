from __future__ import annotations

import hashlib
import os
import sqlite3
from full_cycle_app.common.performance import profiled_sqlite_connect
import threading
import queue
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable


class RpdLedger:
    """Durable provider-request ledger backed by SQLite WAL.

    The settings JSON remains the authority for key configuration/exhaustion
    metadata. High-frequency request starts live here so admitting one API call
    no longer rewrites the full settings file.
    """

    def __init__(self, db_path: str | os.PathLike[str]):
        self.db_path = str(Path(db_path))
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_lock = threading.Lock()
        self._pool_lock = threading.Lock()
        self._pool = queue.LifoQueue(maxsize=8)
        self._pool_size = 0
        self._initialized = False
        self._ensure_schema()

    @staticmethod
    def key_hash(key: str) -> str:
        return hashlib.sha256(str(key or "").encode("utf-8", "ignore")).hexdigest()

    def _connect(self) -> sqlite3.Connection:
        conn = profiled_sqlite_connect(self.db_path, timeout=10.0, isolation_level=None, check_same_thread=False, profile_label="rpd_ledger")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS request_ledger (
                        request_id TEXT PRIMARY KEY,
                        key_hash TEXT NOT NULL,
                        provider TEXT NOT NULL DEFAULT '',
                        model_id TEXT NOT NULL,
                        started_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_rpd_key_model_time
                    ON request_ledger(key_hash, model_id, started_at);
                    CREATE INDEX IF NOT EXISTS idx_rpd_key_provider_time
                    ON request_ledger(key_hash, provider, started_at);
                    """
                )
            finally:
                conn.close()
            self._initialized = True

    @contextmanager
    def _connection(self):
        conn = None
        try:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                with self._pool_lock:
                    if self._pool_size < self._pool.maxsize:
                        self._pool_size += 1
                        create = True
                    else:
                        create = False
                if create:
                    try:
                        conn = self._connect()
                    except Exception:
                        with self._pool_lock:
                            self._pool_size -= 1
                        raise
                else:
                    conn = self._pool.get()
            yield conn
        finally:
            if conn is not None:
                try:
                    self._pool.put_nowait(conn)
                except queue.Full:
                    try:
                        conn.close()
                    finally:
                        with self._pool_lock:
                            self._pool_size = max(0, self._pool_size - 1)

    def close_thread_connection(self) -> None:
        # Backward-compatible no-op: connections are pooled, not thread-owned.
        return None

    @contextmanager
    def _write_transaction(self):
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _model_filter_sql(model_ids: Iterable[str]) -> tuple[str, tuple[str, ...]]:
        values = tuple(dict.fromkeys(str(x) for x in model_ids if str(x)))
        if not values:
            return "1=0", ()
        placeholders = ",".join("?" for _ in values)
        return f"model_id IN ({placeholders})", values

    def count_requests(
        self,
        key: str,
        *,
        since: float,
        model_id: str,
        provider: str,
        shared_request_counter: bool = False,
        provider_model_ids: Iterable[str] = (),
    ) -> int:
        key_hash = self.key_hash(key)
        with self._connection() as conn:
            if shared_request_counter:
                model_sql, model_params = self._model_filter_sql(provider_model_ids)
                row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS n
                    FROM request_ledger
                    WHERE key_hash = ? AND provider = ? AND started_at > ? AND {model_sql}
                    """,
                    (key_hash, str(provider or ""), float(since), *model_params),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM request_ledger
                    WHERE key_hash = ? AND model_id = ? AND started_at > ?
                    """,
                    (key_hash, str(model_id), float(since)),
                ).fetchone()
        return int(row["n"] or 0) if row else 0

    def get_timestamps(self, key: str, model_id: str) -> list[float]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT started_at
                FROM request_ledger
                WHERE key_hash = ? AND model_id = ?
                ORDER BY started_at ASC
                """,
                (self.key_hash(key), str(model_id)),
            ).fetchall()
        return [float(row["started_at"]) for row in rows]

    def try_consume(
        self,
        key: str,
        *,
        model_id: str,
        provider: str,
        since: float,
        limit: int,
        required: int,
        shared_request_counter: bool = False,
        provider_model_ids: Iterable[str] = (),
        now: float | None = None,
    ) -> tuple[bool, int | None, int | None, int]:
        """Atomically check the active window and append one provider start."""
        now = float(time.time() if now is None else now)
        key_hash = self.key_hash(key)
        provider = str(provider or "")
        model_id = str(model_id or "")
        limit = max(0, int(limit or 0))
        required = max(1, int(required or 1))

        with self._write_transaction() as conn:
            if shared_request_counter:
                model_sql, model_params = self._model_filter_sql(provider_model_ids)
                row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS n
                    FROM request_ledger
                    WHERE key_hash = ? AND provider = ? AND started_at > ? AND {model_sql}
                    """,
                    (key_hash, provider, float(since), *model_params),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM request_ledger
                    WHERE key_hash = ? AND model_id = ? AND started_at > ?
                    """,
                    (key_hash, model_id, float(since)),
                ).fetchone()

            current_count = int(row["n"] or 0) if row else 0
            remaining_before = max(0, limit - current_count) if limit > 0 else None
            if limit > 0 and remaining_before < required:
                return False, remaining_before, remaining_before, current_count

            conn.execute(
                """
                INSERT INTO request_ledger(request_id, key_hash, provider, model_id, started_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, key_hash, provider, model_id, now),
            )
            new_count = current_count + 1
            remaining_after = max(0, limit - new_count) if limit > 0 else None

            # Keep the table bounded to the longest currently relevant window
            # for this provider/key. A small grace interval protects boundary
            # calculations and clock jitter.
            prune_before = float(since) - 3600.0
            conn.execute(
                "DELETE FROM request_ledger WHERE key_hash = ? AND started_at <= ?",
                (key_hash, prune_before),
            )

        return True, remaining_before, remaining_after, new_count

    def import_legacy_records(
        self,
        key: str,
        *,
        provider: str,
        model_id: str,
        records: Iterable[object],
    ) -> int:
        rows: list[tuple[str, str, str, str, float]] = []
        key_hash = self.key_hash(key)
        for record in records or ():
            request_id = ""
            raw_ts = record
            if isinstance(record, dict):
                request_id = str(record.get("id") or "").strip()
                raw_ts = record.get("ts")
            try:
                ts = float(raw_ts)
            except (TypeError, ValueError):
                continue
            if not request_id:
                # Stable identity makes repeated migration idempotent while
                # preserving duplicate legacy timestamps by including position.
                request_id = hashlib.sha256(
                    f"legacy|{key_hash}|{model_id}|{ts:.9f}|{len(rows)}".encode("utf-8")
                ).hexdigest()
            rows.append((request_id, key_hash, str(provider or ""), str(model_id), ts))
        if not rows:
            return 0
        with self._connection() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO request_ledger(request_id, key_hash, provider, model_id, started_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )
            return int(conn.total_changes - before)
