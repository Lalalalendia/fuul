from __future__ import annotations

import atexit
import csv
import functools
import json
import os
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

try:
    import psutil
except ImportError:  # pragma: no cover - optional fallback for already-created venvs
    psutil = None


_WRITE_VERBS = {
    "INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER",
    "VACUUM", "REINDEX", "ANALYZE", "ATTACH", "DETACH",
}
_TX_VERBS = {"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_json(value: Any) -> str:
    try:
        return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        return "{}"


def _clean_text(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").strip().split())
    return text[:limit]


def _metric_name(value: Any, limit: int) -> str:
    """Fast-path already-clean internal metric labels.

    Most profiler call sites pass short constant strings. Running ``split/join``
    normalization for every SQL execute/fetch made the profiler itself one of the
    hottest local code paths. Fall back to the defensive normalizer only for
    dynamic/dirty labels.
    """
    text = str(value or "")
    if (
        text
        and len(text) <= int(limit)
        and text == text.strip()
        and "\n" not in text
        and "\r" not in text
        and "\t" not in text
    ):
        return text
    return _clean_text(text, limit)


@dataclass
class _Metric:
    category: str
    operation: str
    project_id: int = 0
    count: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0
    total_units: float = 0.0
    errors: int = 0
    details: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""

    def add(
        self,
        *,
        duration_ms: float,
        count: int,
        units: float,
        errors: int,
        details: dict[str, Any] | None,
    ) -> None:
        self.count += max(0, int(count or 0))
        self.total_ms += max(0.0, float(duration_ms or 0.0))
        self.max_ms = max(self.max_ms, max(0.0, float(duration_ms or 0.0)))
        self.total_units += max(0.0, float(units or 0.0))
        self.errors += max(0, int(errors or 0))
        if details:
            # Keep only the latest compact metadata; metrics are aggregate rows, not event logs.
            self.details = {str(k): v for k, v in list(details.items())[:12]}

    def as_row(self) -> dict[str, Any]:
        # Timestamp once per flush/snapshot instead of once per measured event.
        # High-rate SQLite instrumentation can emit tens of thousands of events
        # per second, where datetime/isoformat work would otherwise distort the
        # very timings being measured.
        self.updated_at = _utc_now_iso()
        avg_ms = self.total_ms / self.count if self.count else 0.0
        return {
            "category": self.category,
            "operation": self.operation,
            "project_id": self.project_id,
            "count": self.count,
            "total_ms": self.total_ms,
            "avg_ms": avg_ms,
            "max_ms": self.max_ms,
            "total_units": self.total_units,
            "errors": self.errors,
            "details": dict(self.details),
            "updated_at": self.updated_at,
        }


class PerformanceProfiler:
    """Low-overhead aggregate profiler for the desktop application.

    Worker threads only update in-memory counters. SQLite persistence happens on an
    explicit flush (MainWindow timer, diagnostics dialog refresh, shutdown), so the
    profiler itself does not add a disk write to every measured operation.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._configured = False
        self._closed = False
        self._enabled = True
        self._data_dir: Path | None = None
        self._db_path: Path | None = None
        self._session_id = ""
        self._started_at = ""
        self._started_monotonic = 0.0
        self._metrics: dict[tuple[str, str, int], _Metric] = {}
        self._event_count = 0
        self._last_flush_monotonic = 0.0
        self._atexit_registered = False
        self._system_samples_pending: list[dict[str, Any]] = []
        self._latest_system_sample: dict[str, Any] = {}
        self._ps_process = None
        self._browser_cpu_last: dict[int, tuple[float, float]] = {}

    @property
    def configured(self) -> bool:
        with self._lock:
            return self._configured and not self._closed

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled and self._configured and not self._closed

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def db_path(self) -> Path | None:
        with self._lock:
            return self._db_path

    @property
    def report_dir(self) -> Path | None:
        with self._lock:
            return self._db_path.parent if self._db_path else None

    def configure(self, data_dir: str | Path, *, enabled: bool = True) -> None:
        data_dir = Path(data_dir)
        perf_dir = data_dir / "performance"
        perf_dir.mkdir(parents=True, exist_ok=True)
        db_path = perf_dir / "performance.sqlite3"
        with self._lock:
            if self._configured and not self._closed and self._db_path == db_path:
                self._enabled = bool(enabled)
                return
            self._data_dir = data_dir
            self._db_path = db_path
            self._closed = False
            self._enabled = bool(enabled)
            self._configured = True
            self._start_new_session_locked()
            if not self._atexit_registered:
                atexit.register(self.close)
                self._atexit_registered = True
        self._ensure_schema()
        self._persist_session_header()

    def set_enabled(self, value: bool) -> None:
        with self._lock:
            self._enabled = bool(value)

    def _start_new_session_locked(self) -> None:
        self._session_id = uuid.uuid4().hex[:16]
        self._started_at = _utc_now_iso()
        self._started_monotonic = time.monotonic()
        self._metrics = {}
        self._event_count = 0
        self._last_flush_monotonic = 0.0
        self._system_samples_pending = []
        self._latest_system_sample = {}
        self._browser_cpu_last = {}

    def reset_session(self) -> str:
        self.flush()
        self._mark_session_ended()
        with self._lock:
            if not self._configured or self._closed:
                return ""
            self._start_new_session_locked()
            session_id = self._session_id
        self._persist_session_header()
        return session_id

    def _connect(self) -> sqlite3.Connection:
        db_path = self.db_path
        if db_path is None:
            raise RuntimeError("PerformanceProfiler is not configured")
        conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _ensure_schema(self) -> None:
        if not self.configured:
            return
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS perf_sessions (
                    session_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL DEFAULT '',
                    pid INTEGER NOT NULL DEFAULT 0,
                    host TEXT NOT NULL DEFAULT '',
                    cwd TEXT NOT NULL DEFAULT '',
                    event_count INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS perf_metrics (
                    session_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    project_id INTEGER NOT NULL DEFAULT 0,
                    count INTEGER NOT NULL DEFAULT 0,
                    total_ms REAL NOT NULL DEFAULT 0,
                    max_ms REAL NOT NULL DEFAULT 0,
                    total_units REAL NOT NULL DEFAULT 0,
                    errors INTEGER NOT NULL DEFAULT 0,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(session_id, category, operation, project_id),
                    FOREIGN KEY(session_id) REFERENCES perf_sessions(session_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS perf_system_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    sampled_at TEXT NOT NULL,
                    app_rss_mb REAL NOT NULL DEFAULT 0,
                    app_cpu_percent REAL NOT NULL DEFAULT 0,
                    browser_count INTEGER NOT NULL DEFAULT 0,
                    browser_rss_mb REAL NOT NULL DEFAULT 0,
                    browser_cpu_percent REAL NOT NULL DEFAULT 0,
                    os_threads INTEGER NOT NULL DEFAULT 0,
                    python_threads INTEGER NOT NULL DEFAULT 0,
                    projects_db_mb REAL NOT NULL DEFAULT 0,
                    projects_wal_mb REAL NOT NULL DEFAULT 0,
                    diagnostics_db_mb REAL NOT NULL DEFAULT 0,
                    diagnostics_wal_mb REAL NOT NULL DEFAULT 0,
                    prep_source_entries INTEGER NOT NULL DEFAULT 0,
                    prep_provider_entries INTEGER NOT NULL DEFAULT 0,
                    prep_glossary_entries INTEGER NOT NULL DEFAULT 0,
                    prep_target_entries INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(session_id) REFERENCES perf_sessions(session_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_perf_system_samples_session_time
                ON perf_system_samples(session_id, sampled_at DESC);

                CREATE INDEX IF NOT EXISTS idx_perf_sessions_started
                ON perf_sessions(started_at DESC);

                CREATE INDEX IF NOT EXISTS idx_perf_metrics_session_total
                ON perf_metrics(session_id, total_ms DESC);
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _persist_session_header(self) -> None:
        with self._lock:
            if not self._configured or self._closed:
                return
            session_id = self._session_id
            started_at = self._started_at
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO perf_sessions(
                    session_id, started_at, last_seen_at, ended_at, pid, host, cwd, event_count, note
                ) VALUES (?, ?, ?, '', ?, ?, ?, 0, '')
                """,
                (
                    session_id,
                    started_at,
                    _utc_now_iso(),
                    os.getpid(),
                    socket.gethostname(),
                    os.getcwd(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def record(
        self,
        category: str,
        operation: str,
        *,
        duration_ms: float = 0.0,
        count: int = 1,
        units: float = 0.0,
        errors: int = 0,
        project_id: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        category = _metric_name(category, 80) or "other"
        operation = _metric_name(operation, 160) or "unknown"
        self._record_precleaned(
            category,
            operation,
            duration_ms=duration_ms,
            count=count,
            units=units,
            errors=errors,
            project_id=project_id,
            details=details,
        )

    def _record_precleaned(
        self,
        category: str,
        operation: str,
        *,
        duration_ms: float = 0.0,
        count: int = 1,
        units: float = 0.0,
        errors: int = 0,
        project_id: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record a trusted internal metric without repeated string cleaning.

        SQLite cursor wrappers use this path because their category/operation
        labels are generated by application code and have already been bounded.
        """
        pid = max(0, int(project_id or 0))
        with self._lock:
            if not self._configured or self._closed or not self._enabled:
                return
            key = (category, operation, pid)
            metric = self._metrics.get(key)
            if metric is None:
                metric = _Metric(category=category, operation=operation, project_id=pid)
                self._metrics[key] = metric
            metric.add(
                duration_ms=duration_ms,
                count=count,
                units=units,
                errors=errors,
                details=details,
            )
            self._event_count += max(1, int(count or 1))

    @contextmanager
    def span(
        self,
        category: str,
        operation: str,
        *,
        units: float = 0.0,
        project_id: int | None = None,
        details: dict[str, Any] | None = None,
    ):
        if not self.enabled:
            yield
            return
        started = time.perf_counter()
        try:
            yield
        except Exception:
            self.record(
                category,
                operation,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                units=units,
                errors=1,
                project_id=project_id,
                details=details,
            )
            raise
        else:
            self.record(
                category,
                operation,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                units=units,
                project_id=project_id,
                details=details,
            )

    @staticmethod
    def _file_size_mb(path: Path | None) -> float:
        # Возвращает размер файла в MiB без исключения, если файл ещё не создан.
        if path is None:
            return 0.0
        try:
            return float(path.stat().st_size) / (1024.0 * 1024.0)
        except OSError:
            return 0.0

    def sample_system_metrics(self) -> dict[str, Any]:
        # Снимает лёгкий runtime snapshot RAM/CPU/threads/DB/cache и складывает его в пакет для следующего profiler flush.
        with self._lock:
            if not self._configured or self._closed or not self._enabled:
                return {}
            data_dir = self._data_dir
            session_id = self._session_id
        sample: dict[str, Any] = {
            "session_id": session_id,
            "sampled_at": _utc_now_iso(),
            "app_rss_mb": 0.0,
            "app_cpu_percent": 0.0,
            "browser_count": 0,
            "browser_rss_mb": 0.0,
            "browser_cpu_percent": 0.0,
            "os_threads": 0,
            "python_threads": threading.active_count(),
            "projects_db_mb": self._file_size_mb(data_dir / "projects.sqlite3" if data_dir else None),
            "projects_wal_mb": self._file_size_mb(data_dir / "projects.sqlite3-wal" if data_dir else None),
            "diagnostics_db_mb": self._file_size_mb(data_dir / "diagnostics.sqlite3" if data_dir else None),
            "diagnostics_wal_mb": self._file_size_mb(data_dir / "diagnostics.sqlite3-wal" if data_dir else None),
            "prep_source_entries": 0,
            "prep_provider_entries": 0,
            "prep_glossary_entries": 0,
            "prep_target_entries": 0,
        }
        if psutil is not None:
            try:
                process = self._ps_process
                if process is None or not process.is_running():
                    process = psutil.Process(os.getpid())
                    process.cpu_percent(None)
                    self._ps_process = process
                sample["app_rss_mb"] = float(process.memory_info().rss) / (1024.0 * 1024.0)
                sample["app_cpu_percent"] = max(0.0, float(process.cpu_percent(None)))
                sample["os_threads"] = max(0, int(process.num_threads()))
                browser_count = 0
                browser_rss = 0.0
                browser_cpu = 0.0
                sampled_mono = time.monotonic()
                current_browser_cpu: dict[int, tuple[float, float]] = {}
                for child in process.children(recursive=True):
                    try:
                        name = str(child.name() or "").casefold()
                        cmdline = " ".join(child.cmdline()).casefold()
                        is_browser = any(token in name for token in ("chrome", "chromium", "msedge", "yandex", "opera"))
                        if not is_browser and "--remote-debugging-port" in cmdline:
                            is_browser = True
                        if not is_browser:
                            continue
                        browser_count += 1
                        browser_rss += float(child.memory_info().rss) / (1024.0 * 1024.0)
                        cpu_times = child.cpu_times()
                        total_cpu = float(cpu_times.user) + float(cpu_times.system)
                        previous = self._browser_cpu_last.get(int(child.pid))
                        if previous is not None:
                            elapsed = max(0.001, sampled_mono - float(previous[0]))
                            browser_cpu += max(0.0, (total_cpu - float(previous[1])) * 100.0 / elapsed)
                        current_browser_cpu[int(child.pid)] = (sampled_mono, total_cpu)
                    except (psutil.Error, OSError):
                        continue
                self._browser_cpu_last = current_browser_cpu
                sample["browser_count"] = browser_count
                sample["browser_rss_mb"] = browser_rss
                sample["browser_cpu_percent"] = browser_cpu
            except (psutil.Error, OSError):
                pass
        try:
            from full_cycle_app.translation.gemini.core.prepared_chapter import prepared_chapter_cache_metrics
            cache = prepared_chapter_cache_metrics()
            sample["prep_source_entries"] = int(cache.get("source.entries") or 0)
            sample["prep_provider_entries"] = int(cache.get("provider.entries") or 0)
            sample["prep_glossary_entries"] = int(cache.get("glossary.entries") or 0)
            sample["prep_target_entries"] = int(cache.get("target.entries") or 0)
        except Exception:
            pass
        with self._lock:
            if self._configured and not self._closed and session_id == self._session_id:
                self._latest_system_sample = dict(sample)
                self._system_samples_pending.append(dict(sample))
                if len(self._system_samples_pending) > 240:
                    del self._system_samples_pending[:-240]
        return sample

    def flush(self) -> None:
        # Сбрасывает агрегаты операций и накопленные системные samples одной короткой SQLite-транзакцией.
        with self._lock:
            if not self._configured or self._closed:
                return
            session_id = self._session_id
            event_count = self._event_count
            metrics = [metric.as_row() for metric in self._metrics.values()]
            system_samples = self._system_samples_pending
            self._system_samples_pending = []
        conn = self._connect()
        try:
            now = _utc_now_iso()
            with conn:
                conn.execute(
                    "UPDATE perf_sessions SET last_seen_at=?, event_count=? WHERE session_id=?",
                    (now, event_count, session_id),
                )
                conn.executemany(
                    """
                    INSERT INTO perf_metrics(
                        session_id, category, operation, project_id, count, total_ms,
                        max_ms, total_units, errors, details_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id, category, operation, project_id) DO UPDATE SET
                        count=excluded.count,
                        total_ms=excluded.total_ms,
                        max_ms=excluded.max_ms,
                        total_units=excluded.total_units,
                        errors=excluded.errors,
                        details_json=excluded.details_json,
                        updated_at=excluded.updated_at
                    """,
                    [
                        (
                            session_id,
                            row["category"],
                            row["operation"],
                            row["project_id"],
                            row["count"],
                            row["total_ms"],
                            row["max_ms"],
                            row["total_units"],
                            row["errors"],
                            _safe_json(row["details"]),
                            row["updated_at"],
                        )
                        for row in metrics
                    ],
                )
                if system_samples:
                    conn.executemany(
                        """
                        INSERT INTO perf_system_samples(
                            session_id, sampled_at, app_rss_mb, app_cpu_percent, browser_count,
                            browser_rss_mb, browser_cpu_percent, os_threads, python_threads,
                            projects_db_mb, projects_wal_mb, diagnostics_db_mb, diagnostics_wal_mb,
                            prep_source_entries, prep_provider_entries, prep_glossary_entries, prep_target_entries
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                str(item.get("session_id") or session_id),
                                str(item.get("sampled_at") or now),
                                float(item.get("app_rss_mb") or 0.0),
                                float(item.get("app_cpu_percent") or 0.0),
                                int(item.get("browser_count") or 0),
                                float(item.get("browser_rss_mb") or 0.0),
                                float(item.get("browser_cpu_percent") or 0.0),
                                int(item.get("os_threads") or 0),
                                int(item.get("python_threads") or 0),
                                float(item.get("projects_db_mb") or 0.0),
                                float(item.get("projects_wal_mb") or 0.0),
                                float(item.get("diagnostics_db_mb") or 0.0),
                                float(item.get("diagnostics_wal_mb") or 0.0),
                                int(item.get("prep_source_entries") or 0),
                                int(item.get("prep_provider_entries") or 0),
                                int(item.get("prep_glossary_entries") or 0),
                                int(item.get("prep_target_entries") or 0),
                            )
                            for item in system_samples
                        ],
                    )
            with self._lock:
                self._last_flush_monotonic = time.monotonic()
        except Exception:
            with self._lock:
                if session_id == self._session_id and system_samples:
                    self._system_samples_pending = system_samples + self._system_samples_pending
            raise
        finally:
            conn.close()

    def _mark_session_ended(self) -> None:
        with self._lock:
            if not self._configured:
                return
            session_id = self._session_id
            event_count = self._event_count
        try:
            conn = self._connect()
        except Exception:
            return
        try:
            with conn:
                conn.execute(
                    "UPDATE perf_sessions SET last_seen_at=?, ended_at=?, event_count=? WHERE session_id=?",
                    (_utc_now_iso(), _utc_now_iso(), event_count, session_id),
                )
        finally:
            conn.close()

    def close(self) -> None:
        with self._lock:
            if not self._configured or self._closed:
                return
        try:
            self.flush()
            self._mark_session_ended()
        except Exception:
            # Profiling must never prevent the application from shutting down.
            pass
        with self._lock:
            self._closed = True

    def current_snapshot(self) -> dict[str, Any]:
        with self._lock:
            rows = [metric.as_row() for metric in self._metrics.values()]
            return {
                "session_id": self._session_id,
                "started_at": self._started_at,
                "elapsed_seconds": max(0.0, time.monotonic() - self._started_monotonic),
                "event_count": self._event_count,
                "rows": sorted(rows, key=lambda row: row["total_ms"], reverse=True),
                "system": dict(self._latest_system_sample),
            }

    def list_sessions(self, *, limit: int = 40) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        # Session selection is a read-only UI query: periodic background flushing
        # persists pending metrics without stalling the GUI on every Settings open.
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT s.session_id, s.started_at, s.last_seen_at, s.ended_at, s.event_count,
                       COALESCE(SUM(m.total_ms), 0) AS total_ms,
                       COALESCE(SUM(m.errors), 0) AS errors,
                       COUNT(m.operation) AS metric_count
                FROM perf_sessions s
                LEFT JOIN perf_metrics m ON m.session_id=s.session_id
                GROUP BY s.session_id
                ORDER BY s.started_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def load_session(self, session_id: str | None = None) -> dict[str, Any]:
        target = str(session_id or "").strip()
        with self._lock:
            current = self._session_id
        if not target or target == current:
            return self.current_snapshot()
        conn = self._connect()
        try:
            session = conn.execute(
                "SELECT * FROM perf_sessions WHERE session_id=?",
                (target,),
            ).fetchone()
            if session is None:
                return {"session_id": target, "rows": [], "event_count": 0, "elapsed_seconds": 0.0}
            rows = conn.execute(
                """
                SELECT category, operation, project_id, count, total_ms,
                       CASE WHEN count > 0 THEN total_ms / count ELSE 0 END AS avg_ms,
                       max_ms, total_units, errors, details_json, updated_at
                FROM perf_metrics
                WHERE session_id=?
                ORDER BY total_ms DESC
                """,
                (target,),
            ).fetchall()
            parsed_rows = []
            for row in rows:
                item = dict(row)
                try:
                    item["details"] = json.loads(item.pop("details_json") or "{}")
                except Exception:
                    item["details"] = {}
                parsed_rows.append(item)
            started = str(session["started_at"] or "")
            ended = str(session["ended_at"] or session["last_seen_at"] or "")
            elapsed = 0.0
            try:
                elapsed = max(0.0, (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds())
            except Exception:
                pass
            system_row = conn.execute(
                """
                SELECT sampled_at, app_rss_mb, app_cpu_percent, browser_count, browser_rss_mb,
                       browser_cpu_percent, os_threads, python_threads, projects_db_mb, projects_wal_mb,
                       diagnostics_db_mb, diagnostics_wal_mb, prep_source_entries, prep_provider_entries,
                       prep_glossary_entries, prep_target_entries
                FROM perf_system_samples
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (target,),
            ).fetchone()
            return {
                "session_id": target,
                "started_at": started,
                "ended_at": ended,
                "elapsed_seconds": elapsed,
                "event_count": int(session["event_count"] or 0),
                "rows": parsed_rows,
                "system": dict(system_row) if system_row is not None else {},
            }
        finally:
            conn.close()

    def export_csv(self, destination: str | Path, *, session_id: str | None = None) -> Path:
        snapshot = self.load_session(session_id)
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow([
                "category", "operation", "project_id", "count", "total_ms",
                "avg_ms", "max_ms", "total_units", "errors", "details",
            ])
            for row in snapshot.get("rows", []):
                writer.writerow([
                    row.get("category", ""),
                    row.get("operation", ""),
                    row.get("project_id", 0),
                    row.get("count", 0),
                    f"{float(row.get('total_ms') or 0.0):.3f}",
                    f"{float(row.get('avg_ms') or 0.0):.3f}",
                    f"{float(row.get('max_ms') or 0.0):.3f}",
                    f"{float(row.get('total_units') or 0.0):.3f}",
                    row.get("errors", 0),
                    _safe_json(row.get("details") or {}),
                ])
        return destination


performance_profiler = PerformanceProfiler()


def configure_performance_profiler(data_dir: str | Path) -> PerformanceProfiler:
    performance_profiler.configure(data_dir)
    return performance_profiler


class ProfilingCursor(sqlite3.Cursor):
    def _label(self) -> str:
        conn = getattr(self, "connection", None)
        # Connection labels are normalized once in profiled_sqlite_connect().
        return str(getattr(conn, "_perf_label", "sqlite") or "sqlite")

    def execute(self, sql: str, parameters: Iterable[Any] = ()):
        statement = str(sql or "").lstrip()
        verb = statement.split(None, 1)[0].upper() if statement else "SQL"
        category = "db.write" if verb in _WRITE_VERBS else "db.tx" if verb in _TX_VERBS else "db.read"
        started = time.perf_counter()
        try:
            result = super().execute(sql, parameters)
        except Exception:
            performance_profiler._record_precleaned(
                category,
                f"{self._label()}.{verb.lower()}",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                errors=1,
            )
            raise
        performance_profiler._record_precleaned(
            category,
            f"{self._label()}.{verb.lower()}",
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return result

    def executemany(self, sql: str, seq_of_parameters):
        statement = str(sql or "").lstrip()
        verb = statement.split(None, 1)[0].upper() if statement else "SQL"
        category = "db.write" if verb in _WRITE_VERBS else "db.tx" if verb in _TX_VERBS else "db.read"
        try:
            row_count = len(seq_of_parameters)
        except Exception:
            row_count = 1
        started = time.perf_counter()
        try:
            result = super().executemany(sql, seq_of_parameters)
        except Exception:
            performance_profiler._record_precleaned(
                category,
                f"{self._label()}.{verb.lower()}_many",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                count=max(1, row_count),
                units=max(0, row_count),
                errors=1,
            )
            raise
        performance_profiler._record_precleaned(
            category,
            f"{self._label()}.{verb.lower()}_many",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            count=max(1, row_count),
            units=max(0, row_count),
        )
        return result

    def executescript(self, sql_script: str):
        started = time.perf_counter()
        try:
            result = super().executescript(sql_script)
        except Exception:
            performance_profiler._record_precleaned(
                "db.write", f"{self._label()}.script",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                errors=1,
            )
            raise
        performance_profiler._record_precleaned(
            "db.write", f"{self._label()}.script",
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
        return result

    def fetchone(self):
        started = time.perf_counter()
        row = super().fetchone()
        performance_profiler._record_precleaned(
            "db.fetch", f"{self._label()}.fetchone",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            units=1 if row is not None else 0,
        )
        return row

    def fetchmany(self, size=None):
        started = time.perf_counter()
        rows = super().fetchmany() if size is None else super().fetchmany(size)
        performance_profiler._record_precleaned(
            "db.fetch", f"{self._label()}.fetchmany",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            units=len(rows),
        )
        return rows

    def fetchall(self):
        started = time.perf_counter()
        rows = super().fetchall()
        performance_profiler._record_precleaned(
            "db.fetch", f"{self._label()}.fetchall",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            units=len(rows),
        )
        return rows


class ProfilingConnection(sqlite3.Connection):
    _perf_label = "sqlite"

    def cursor(self, factory=None):
        return super().cursor(factory or ProfilingCursor)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script):
        return self.cursor().executescript(sql_script)

    def commit(self):
        started = time.perf_counter()
        try:
            return super().commit()
        finally:
            performance_profiler._record_precleaned(
                "db.tx", f"{_clean_text(getattr(self, '_perf_label', 'sqlite'), 80)}.commit",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )

    def rollback(self):
        started = time.perf_counter()
        try:
            return super().rollback()
        finally:
            performance_profiler._record_precleaned(
                "db.tx", f"{_clean_text(getattr(self, '_perf_label', 'sqlite'), 80)}.rollback",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )


def profiled_sqlite_connect(database, *args, profile_label: str = "sqlite", **kwargs) -> sqlite3.Connection:
    kwargs = dict(kwargs)
    kwargs.setdefault("factory", ProfilingConnection)
    conn = sqlite3.connect(database, *args, **kwargs)
    if isinstance(conn, ProfilingConnection):
        conn._perf_label = _clean_text(profile_label, 80) or "sqlite"
    return conn



def profiled_operation(category: str, operation: str):
    """Decorator for coarse synchronous spans (UI refreshes, preparation stages)."""
    def decorator(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            with performance_profiler.span(category, operation):
                return func(*args, **kwargs)
        return wrapped
    return decorator

def profiled_page_goto(page, url: str, *args, operation: str = "browser.goto", project_id: int | None = None, **kwargs):
    host = urlparse(str(url or "")).netloc or "unknown"
    with performance_profiler.span(
        "browser.goto",
        _clean_text(operation, 120) or "browser.goto",
        project_id=project_id,
        details={"host": host},
    ):
        response = page.goto(url, *args, **kwargs)
        # Page is already open; read Rulate bookmarks without another request.
        # All Rulate/publisher browser workers use this wrapper for navigation.
        if host.casefold() in {"tl.rulate.ru", "rulate.ru"}:
            from full_cycle_app.rulate.bookmark_monitor import (
                main_rulate_book_id, record_bookmark_from_page,
            )
            if main_rulate_book_id(url) is not None:
                record_bookmark_from_page(page, url)
        return response
