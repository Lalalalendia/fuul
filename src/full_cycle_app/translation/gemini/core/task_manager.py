# ======================================== Файл: .\full_cycle_app.translation.gemini\core\task_manager.py (ФИНАЛЬНАЯ ВЕРСИЯ) ========================================
from full_cycle_app.translation.gemini.locking import PatientLock
import os
import re
import asyncio
import uuid
import io
import json
import time
import sqlite3
from full_cycle_app.common.performance import profiled_sqlite_connect
import hashlib
import math
import contextlib
import tempfile
from pathlib import Path
import threading
from collections import Counter
from PyQt6.QtCore import pyqtSlot, pyqtSignal, QObject, QThread, QTimer
from PyQt6 import QtWidgets
from ..api.config import SHARED_DB_URI
from ..utils.glossary_discovery import normalize_source_key
from .queue.helpers import (
    _payload_json_default,
    _encode_payload,
    _decode_payload,
    _task_type_from_payload,
    _payload_with_recovery_checkpoint,
    _translation_debt_source_chars,
    _glossary_task_phase,
    _compact_task_state_diagnostic_data,
    _task_ui_projection,
)
from .queue.recovery import RecoveryOperations
from .queue.tasks import TasksOperations
from .queue.glossary import GlossaryOperations
from .queue.debt import DebtOperations
from .queue.status import StatusOperations
from .queue.snapshots import SnapshotsOperations
from .queue.worker import TaskDBWorker

class ChapterQueueManager(RecoveryOperations, TasksOperations, GlossaryOperations, DebtOperations, StatusOperations, SnapshotsOperations, QObject):
    """
    Менеджер очереди задач на базе In-Memory SQLite.
    ARCHITECTURE NOTE: IN-MEMORY STATE MANAGEMENT
    ---------------------------------------------
    SQLite здесь используется НЕ для персистентного хранения на диске, а как
    общая структура состояния очереди в оперативной памяти.
    * Write: один application-level writer authority + короткие BEGIN IMMEDIATE транзакции.
    * Read: короткоживущие query-only соединения к той же shared-memory базе.
    * Integrity: foreign keys включены на каждом рабочем соединении.
    """
    _ui_update_requested = pyqtSignal()
    def __init__(self, event_bus=None):
        # Инициализирует shared-memory queue и отключенный по умолчанию recovery checkpoint.
        super().__init__()
        app = QtWidgets.QApplication.instance()
        if not hasattr(app, 'main_db_connection'):
            raise RuntimeError("Главное подключение к БД не найдено в QApplication!")
        main_conn = app.main_db_connection
        self._create_schema(main_conn)
        self.bus = event_bus
        if self.bus is None:
            if not hasattr(app, 'event_bus'): raise RuntimeError("EventBus не найден.")
            self.bus = app.event_bus
        self.session_id = None
        self.run_diagnostics = None
        self.bus.event_posted.connect(self.on_event)
        self.master_uri = SHARED_DB_URI
        self._chancellor_lock = PatientLock()
        # Shared-cache in-memory SQLite can raise SQLITE_LOCKED immediately when a
        # reader touches a table held by another connection's write transaction;
        # busy_timeout does not reliably wait for this class of lock.  Keep the
        # short queue DB transactions coordinated at application level.  RLock is
        # intentional: a same-thread helper may perform a read while already inside
        # a coordinated DB section.
        self._db_access_gate = threading.RLock()
        self._ui_state_list_cache = []
        self._ui_state_revision = 0
        self._diagnostic_task_state_signatures = {}
        self._diagnostic_task_state_session_id = None
        self._is_updating_cache = False
        # If a new UI invalidation arrives while a cache read is already running,
        # remember it and perform one more read afterwards instead of dropping it.
        self._cache_update_pending = False
        self._cache_update_worker = None
        # Воркер для фоновой очистки при завершении сессии
        self._cleanup_worker = None
        # Особый воркер для глоссария, чтобы не блокировать основной поток
        self._glossary_cleanup_worker = None 
        self._recovery_snapshot_path = None
        self._recovery_epub_path = None
        self._materialized_bytes_cache: dict[str, str] = {}
        self._checkpoint_state_lock = threading.Lock()
        self._checkpoint_write_lock = threading.Lock()
        self._checkpoint_timer = None
        self._checkpoint_dirty = False
        self._checkpoint_interval_seconds = 0.75
        self._work_waiters_lock = threading.Lock()
        self._work_revision = 0
        self._work_waiters = set()
        self._debt_cache_lock = threading.Lock()
        self._debt_state_revision = 0
        self._pending_debt_cache_revision = -1
        self._pending_debt_cache = False
        self._debt_summary_cache_revision = -1
        self._debt_summary_cache = None
        # Deferred-recovery scheduler state.  Recovery debt stays durable, but
        # provider repairs are normally postponed until the main translation
        # queue is drained.  A bounded safety flush prevents debt from growing
        # without limit on very large books.
        self._recovery_policy_lock = threading.RLock()
        self._recovery_policy_session_id = None
        self._recovery_policy = {
            'enabled': False,
            'high_water': 240,
            'low_water': 60,
            'translation_interval': 75,
            'max_age_seconds': 1800.0,
            'rpd_ratio': 0.15,
            'max_packs': 12,
        }
        self._recovery_primary_progress = 0
        self._recovery_last_flush_progress = 0
        self._recovery_safety_active = False
        self._recovery_safety_owner = None
        self._recovery_safety_target = 0
        self._recovery_safety_pack_budget = 0
        self._recovery_safety_packs_used = 0
        self._recovery_safety_reason = ''
        self._recovery_final_announced = False
        self._primary_work_cache_revision = -1
        self._primary_work_cache_value = False
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.setInterval(100) # Задержка для сбора нескольких быстрых запросов в один
        self._update_timer.timeout.connect(self._trigger_cache_update)
        self._ui_update_requested.connect(self._notify_ui_of_change)
    def _get_conn(self):
        # Создает соединение с единым SQLite-контрактом очереди.
        conn = profiled_sqlite_connect(
            self.master_uri,
            uri=True,
            check_same_thread=False,
            timeout=15.0,
            profile_label="translation_queue",
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        return conn
    @contextlib.contextmanager
    def _get_write_conn(self, *, debt_changed: bool = False):
        # Сериализует writer-операцию; debt cache инвалидируется до scheduler wake после commit.
        """
        Выдает эксклюзивное соединение на запись.
        Все production writer-path ChapterQueueManager должны проходить через этот context manager.
        """
        self._db_access_gate.acquire()
        self._chancellor_lock.acquire()
        conn = None
        checkpoint_requested = False
        committed = False
        try:
            conn = self._get_conn()
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
            committed = True
            checkpoint_requested = bool(self._recovery_snapshot_path and self._recovery_epub_path)
        except Exception:
            if conn:
                conn.rollback()
            raise
        finally:
            if conn:
                conn.close()
            self._chancellor_lock.release()
            self._db_access_gate.release()
        if committed and debt_changed:
            self._invalidate_translation_debt_cache()
        if committed:
            self._notify_work_change()
        if checkpoint_requested:
            self._schedule_recovery_checkpoint()
    # В файле core/task_manager.py
    @contextlib.contextmanager
    def _get_read_only_conn(self):
        # Выдает короткоживущее query-only соединение с теми же connection PRAGMA.
        """
        Создает прямое read-only подключение к shared-memory базе.
        Чтения должны оставаться короткими; это не отдельный snapshot-клон.
        """
        self._db_access_gate.acquire()
        conn = self._get_conn()
        try:
            conn.execute("PRAGMA query_only = 1;")
            yield conn
        finally:
            conn.close()
            self._db_access_gate.release()
    def work_revision(self) -> int:
        # Возвращает текущую revision scheduler-state для event-driven ожидания worker.
        with self._work_waiters_lock:
            return self._work_revision
    def _notify_work_change(self) -> None:
        # Увеличивает revision и безопасно пробуждает asyncio waiters во всех worker loops.
        with self._work_waiters_lock:
            self._work_revision += 1
            waiters = tuple(self._work_waiters)
        for loop, event in waiters:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                continue
    async def wait_for_work_change(self, since_revision: int, timeout: float = 2.0) -> int:
        # Ждет commit очереди/debt без 100-мс polling и оставляет редкий timeout как fail-safe.
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        waiter = (loop, event)
        with self._work_waiters_lock:
            if self._work_revision != int(since_revision or 0):
                return self._work_revision
            self._work_waiters.add(waiter)
            if self._work_revision != int(since_revision or 0):
                event.set()
        try:
            await asyncio.wait_for(event.wait(), timeout=max(0.25, float(timeout or 0.0)))
        except asyncio.TimeoutError:
            pass
        finally:
            with self._work_waiters_lock:
                self._work_waiters.discard(waiter)
        with self._work_waiters_lock:
            return self._work_revision
    def _invalidate_translation_debt_cache(self) -> None:
        # Инвалидирует только debt snapshot, не связывая его с обычными task transitions.
        with self._debt_cache_lock:
            self._debt_state_revision += 1
            self._pending_debt_cache_revision = -1
            self._debt_summary_cache_revision = -1
            self._debt_summary_cache = None








    def _create_schema(self, conn: sqlite3.Connection):
        # Создает queue/glossary schema и индексы для runtime lookup/dedup запросов.
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    worker_id TEXT,
                    sequence INTEGER,
                    priority INTEGER DEFAULT 0 NOT NULL,
                    estimated_request_cost INTEGER NOT NULL DEFAULT 1,
                    task_type TEXT NOT NULL DEFAULT ''
                );
            """)
            task_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if 'estimated_request_cost' not in task_columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN estimated_request_cost INTEGER NOT NULL DEFAULT 1")
            if 'task_type' not in task_columns:
                conn.execute("ALTER TABLE tasks ADD COLUMN task_type TEXT NOT NULL DEFAULT ''")
            # Старые recovery snapshots не имели task_type. Backfill выполняется один раз при additive schema upgrade.
            legacy_type_rows = conn.execute("SELECT task_id, payload FROM tasks WHERE task_type = ''").fetchall()
            if legacy_type_rows:
                backfill = []
                for row in legacy_type_rows:
                    try:
                        payload = _decode_payload(row['payload'] if isinstance(row, sqlite3.Row) else row[1])
                        task_type = _task_type_from_payload(payload)
                    except (json.JSONDecodeError, TypeError, IndexError):
                        task_type = 'unknown'
                    task_id = row['task_id'] if isinstance(row, sqlite3.Row) else row[0]
                    backfill.append((task_type, task_id))
                conn.executemany("UPDATE tasks SET task_type = ? WHERE task_id = ?", backfill)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_status_seq ON tasks (status, priority DESC, sequence ASC);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_type_status ON tasks (task_type, status);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_errors (
                    error_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    error_type TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_errors_task_id ON task_errors (task_id);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunk_results (
                    task_id TEXT PRIMARY KEY,
                    translated_content TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS translation_debts (
                    debt_id TEXT PRIMARY KEY,
                    parent_task_id TEXT NOT NULL,
                    debt_kind TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    chapter_path TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    source_chars INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    status TEXT NOT NULL,
                    worker_id TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    error TEXT,
                    FOREIGN KEY (parent_task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
                );
            """)
            debt_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(translation_debts)").fetchall()}
            source_chars_added = 'source_chars' not in debt_columns
            if source_chars_added:
                conn.execute("ALTER TABLE translation_debts ADD COLUMN source_chars INTEGER NOT NULL DEFAULT 0")
                legacy_rows = conn.execute("SELECT debt_id, payload_json FROM translation_debts").fetchall()
                backfill_rows = []
                for row in legacy_rows:
                    try:
                        payload = json.loads(row['payload_json']) if row['payload_json'] else {}
                    except (json.JSONDecodeError, TypeError):
                        payload = {}
                    backfill_rows.append((_translation_debt_source_chars(payload), row['debt_id']))
                if backfill_rows:
                    conn.executemany("UPDATE translation_debts SET source_chars = ? WHERE debt_id = ?", backfill_rows)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_translation_debt_status ON translation_debts (status, created_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_translation_debt_parent ON translation_debts (parent_task_id, status);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS glossary_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    chapters_json TEXT,
                    original TEXT NOT NULL,
                    rus TEXT,
                    note TEXT
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_glossary_original ON glossary_results (original);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_glossary_original_normalized ON glossary_results (LOWER(TRIM(original)));")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS glossary_discovery_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    candidate_order INTEGER NOT NULL,
                    normalized_original TEXT NOT NULL,
                    partial INTEGER NOT NULL DEFAULT 0,
                    candidate_json TEXT NOT NULL,
                    UNIQUE(task_id, normalized_original),
                    FOREIGN KEY (task_id) REFERENCES tasks (task_id) ON DELETE CASCADE
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_glossary_discovery_normalized ON glossary_discovery_results (normalized_original);")
    def _log(self, message):
        self._post_event('log_message', {'message': message})
    @pyqtSlot(dict)
    def on_event(self, event_data: dict):
        """
        Обработчик событий.
        Для 'session_finished' запускает фоновый поток очистки,
        чтобы не блокировать UI ожиданием замка.
        """
        if event_data.get('event') == 'session_finished':
            # Запускаем "спасательную операцию" в отдельном потоке.
            if self._cleanup_worker and self._cleanup_worker.isRunning():
                pass
            else:
                self._cleanup_worker = TaskDBWorker(self._handle_session_finished_background)
                self._cleanup_worker.start()
    def _post_event(self, name: str, data: dict = None):
        # Публикует queue event и сохраняет его в diagnostics текущей session, если архив активен.
        event = {
            'event': name, 'source': 'ChapterQueueManager', 'session_id': self.session_id, 'data': data or {}
        }
        if self.run_diagnostics:
            diagnostic_event = event
            if name == 'task_state_changed':
                full_state = event['data'].get('snapshot', event['data'].get('full_state'))
                if full_state is None:
                    compact_data = {
                        key: event['data'][key]
                        for key in ('revision', 'total_tasks', 'status_counts', 'changed_task_ids', 'removed_task_ids')
                        if key in event['data']
                    }
                else:
                    if self._diagnostic_task_state_session_id != self.session_id:
                        self._diagnostic_task_state_signatures = {}
                        self._diagnostic_task_state_session_id = self.session_id
                    compact_data, signatures = _compact_task_state_diagnostic_data(
                        full_state,
                        self._diagnostic_task_state_signatures,
                        event['data'].get('revision', self._ui_state_revision),
                    )
                    self._diagnostic_task_state_signatures = signatures
                diagnostic_event = {**event, 'data': compact_data}
            self.run_diagnostics.record_event(diagnostic_event)
        self.bus.event_posted.emit(event)
    def _handle_session_finished_background(self):
        # Возвращает незавершенные task/debt jobs в durable pending после session shutdown.
        """
        Фоновая версия обработчика завершения сессии.
        Выполняется в отдельном потоке TaskDBWorker.
        """
        rescued_tasks = []
        rescued_debts = 0
        # --- ЭТАП 1: БЫСТРАЯ ТРАНЗАКЦИЯ ---
        # Заходим, быстро читаем и обновляем, и мгновенно выходим, освобождая замок.
        with self._get_write_conn(debt_changed=True) as conn:
            cursor = conn.execute("SELECT task_id, payload FROM tasks WHERE status = 'in_progress'")
            rescued_tasks = cursor.fetchall()
            if rescued_tasks:
                rescued_ids = [row['task_id'] for row in rescued_tasks]
                placeholders = ','.join('?' for _ in rescued_ids)
                conn.execute(f"UPDATE tasks SET status = 'pending', priority = 1, worker_id = NULL WHERE task_id IN ({placeholders})", rescued_ids)
            debt_cursor = conn.execute("UPDATE translation_debts SET status = 'pending', worker_id = NULL, updated_at = ? WHERE status = 'in_progress'", (time.time(),))
            rescued_debts = debt_cursor.rowcount
        # --- ЭТАП 2: ЛОГИРОВАНИЕ И UI (БЕЗ БЛОКИРОВОК) ---
        if rescued_tasks or rescued_debts:
            self._log(f"[TASK MANAGER RESCUE] Сессия завершена. Спасено {len(rescued_tasks)} задач; debt_jobs={rescued_debts}.")
        # Always force one terminal cache refresh. Even a completely successful
        # session may have its final task_done UI invalidation coalesced with an
        # older in-flight read. Without this refresh the DB is already completed
        # while the card still shows the last row as ``in_progress``.
        self._safe_request_ui_update()
