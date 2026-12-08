from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import Lock, Timer
from typing import Any

from .pipeline import PipelineContext, PipelineStage
from .performance import profiled_sqlite_connect


_IMMEDIATE_FLUSH_STATUSES = {"failed", "fatal", "crashed", "shutdown", "error"}


class DiagnosticsStore:
    def __init__(self, db_path: str | Path):
        # Открывает потокобезопасное SQLite-хранилище и небольшую write-behind очередь событий.
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._conn = profiled_sqlite_connect(str(self.db_path), check_same_thread=False, profile_label="diagnostics")
        self._conn.row_factory = sqlite3.Row
        self._pending: list[tuple[int, str, str, str | None, str, str, str, str]] = []
        self._next_event_id = 1
        self._flush_delay_sec = 0.15
        self._flush_batch_size = 100
        self._flush_timer: Timer | None = None
        self._closed = False
        self._init_schema()

    def _init_schema(self) -> None:
        # Создаёт минимальную схему диагностических событий и индексы поиска.
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA synchronous = NORMAL;

                CREATE TABLE IF NOT EXISTS diagnostic_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    project_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    chapter_id TEXT,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    details_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_diagnostic_events_run
                ON diagnostic_events(run_id, id);

                CREATE INDEX IF NOT EXISTS idx_diagnostic_events_project_chapter
                ON diagnostic_events(project_id, chapter_id, id);
                """
            )
            row = self._conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM diagnostic_events").fetchone()
            self._next_event_id = int(row[0] if row else 1)

    def _schedule_flush_locked(self) -> None:
        # Планирует один debounce-flush вместо отдельного SQLite commit на каждое diagnostic event.
        if self._closed or self._flush_timer is not None:
            return
        timer = Timer(self._flush_delay_sec, self.flush)
        timer.daemon = True
        self._flush_timer = timer
        timer.start()

    def _flush_locked(self) -> int:
        # Пишет накопленные события одним executemany+commit под уже захваченным lock.
        if not self._pending:
            return 0
        rows = self._pending
        self._pending = []
        self._conn.executemany(
            """
            INSERT INTO diagnostic_events(id, project_id, run_id, chapter_id, stage, status, message, details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def flush(self) -> int:
        # Немедленно сохраняет pending queue; используется fatal/shutdown/read paths и timer-ом.
        with self._lock:
            timer = self._flush_timer
            self._flush_timer = None
            if timer is not None:
                timer.cancel()
            if self._closed:
                return 0
            return self._flush_locked()

    def record(
        self,
        context: PipelineContext,
        stage: PipelineStage | str,
        status: str,
        message: str = "",
        *,
        details: dict[str, Any] | None = None,
    ) -> int:
        # Ставит событие в write-behind очередь, а fatal/large batch сбрасывает сразу.
        stage_value = stage.value if isinstance(stage, PipelineStage) else str(stage or "").strip()
        clean_status = str(status or "").strip()
        if not stage_value:
            raise ValueError("stage is required")
        if not clean_status:
            raise ValueError("status is required")
        details_json = json.dumps(details or {}, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._lock:
            if self._closed:
                return 0
            event_id = self._next_event_id
            self._next_event_id += 1
            row = (
                event_id,
                context.project_id,
                context.run_id,
                context.chapter_id,
                stage_value,
                clean_status,
                str(message or ""),
                details_json,
            )
            self._pending.append(row)
            if len(self._pending) >= self._flush_batch_size or clean_status.casefold() in _IMMEDIATE_FLUSH_STATUSES:
                timer = self._flush_timer
                self._flush_timer = None
                if timer is not None:
                    timer.cancel()
                self._flush_locked()
            else:
                self._schedule_flush_locked()
        return event_id

    def list_run_events(self, run_id: str) -> list[dict[str, Any]]:
        # Возвращает полную трассу запуска, предварительно сбросив ещё не записанный debounce-batch.
        clean_run_id = str(run_id or "").strip()
        if not clean_run_id:
            return []
        self.flush()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, created_at, project_id, run_id, chapter_id, stage, status, message, details_json
                FROM diagnostic_events
                WHERE run_id = ?
                ORDER BY id ASC
                """,
                (clean_run_id,),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def _row_to_event(self, row: sqlite3.Row) -> dict[str, Any]:
        # Преобразует SQLite-строку диагностического события в обычный словарь.
        try:
            details = json.loads(str(row["details_json"] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            details = {}
        return {
            "id": int(row["id"]),
            "created_at": str(row["created_at"]),
            "project_id": str(row["project_id"]),
            "run_id": str(row["run_id"]),
            "chapter_id": str(row["chapter_id"]) if row["chapter_id"] is not None else None,
            "stage": str(row["stage"]),
            "status": str(row["status"]),
            "message": str(row["message"] or ""),
            "details": details,
        }

    def close(self) -> None:
        # Гарантированно сбрасывает pending events перед закрытием SQLite connection.
        with self._lock:
            if self._closed:
                return
            timer = self._flush_timer
            self._flush_timer = None
            if timer is not None:
                timer.cancel()
            self._flush_locked()
            self._closed = True
            self._conn.close()
