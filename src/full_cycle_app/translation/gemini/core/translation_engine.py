# full_cycle_app.translation.gemini/core/translation_engine.py
import time
import uuid
import threading
import sqlite3
import zipfile
import hashlib
import os
from PyQt6 import QtWidgets, QtCore 
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from ..core.workers import UniversalWorker
from ..utils.async_helpers import BoundedDaemonExecutor
from ..api import config as api_config
from ..api.managers import ApiKeyManager
from ..core.chunk_assembler import ChunkAssembler
from ..utils.quality_pipeline import configure_quality_pipeline
from ..utils.session_preflight import build_session_preflight
from ..utils.quality_report import write_quality_report
from ..utils.run_diagnostics import RunDiagnostics
from ..utils.text import process_body_tag
from .worker_helpers.translation_completeness import estimate_translation_request_count, strip_source_boilerplate
from .request_packing import PackingBudget, estimated_repair_runway
from .prepared_chapter import clear_prepared_chapter_cache, prepared_chapter_cache_metrics
from .engine.events import EventsOperations
from .engine.planning import PlanningOperations
from .engine.session import SessionOperations
from .engine.workers import WorkersOperations
from .engine.lifecycle import LifecycleOperations

class TranslationEngine(EventsOperations, PlanningOperations, SessionOperations, WorkersOperations, LifecycleOperations, QObject):
    LONG_PAUSE_THRESHOLD_SECONDS = 60
    MAX_REPEATED_WAITS = 5
    RPD_RECOVERY_RESERVE_RATIO = 1.0
    # --- АСИНХРОННЫЕ ИНТЕРВАЛЫ ---
    # Простые числа, близкие к 2 и 5 секундам.
    # НОК(2239, 5557) = 12,442,123 мс (совмещение через ~3.45 часа)
    RAMP_UP_INTERVAL_MS = 2239
    MONITOR_INTERVAL_MS = 5557 
    _worker_finished_signal = pyqtSignal(str, object, str)
    # Сигналы остаются, они нужны для UI
    def __init__(self, context_manager=None, settings_manager=None, task_manager=None, parent=None, event_bus=None):
        # Инициализирует engine только с состоянием, участвующим в runtime-контрактах сессии.
        super().__init__(parent)
        app = QtWidgets.QApplication.instance()
        self.context_manager = context_manager
        if self.context_manager is None:
            if not hasattr(app, 'context_manager'): raise RuntimeError("ContextManager не найден.")
            self.context_manager = app.context_manager
        self.settings_manager = settings_manager
        if self.settings_manager is None:
            if not hasattr(app, 'settings_manager'): raise RuntimeError("SettingsManager не найден.")
            self.settings_manager = app.get_settings_manager()
        self.task_manager = task_manager
        if self.task_manager is None:
            if not hasattr(app, 'task_manager'): raise RuntimeError("TaskManager не был предоставлен и не найден в экземпляре QApplication.")
            self.task_manager = app.task_manager
        self.bus = event_bus
        if self.bus is None:
            if not hasattr(app, 'event_bus'): raise RuntimeError("EventBus не найден.")
            self.bus = app.event_bus
        self.bus.event_posted.connect(self.on_event)
        self.session_id = None
        self.run_diagnostics = None
        self.is_cancelled = False
        self.is_session_finishing = False
        self._pending_end_reason = None
        self._session_finalization_started = False
        self.session_settings = {}
        self.session_chapter_paths = []
        self.session_outcome = None
        self._scheduled_repair_candidate_ids = set()
        self._session_task_results = {}
        self._session_chapter_results = {}
        self._session_initial_tasks = {}
        self._session_request_baseline = {}
        self._rpd_plan_cache = {}
        self.is_starting = False 
        # Менеджеры, создаваемые для каждой сессии
        self.api_key_manager = None
        self.project_manager = None
        self.chunk_assembler = None
        self.key_warning_counters = {}
        self.last_warning_times = {} # Дебаунс для штрафов {worker_id: timestamp}
        self.pending_launches = 0    # Счетчик воркеров, ожидающих запуска в таймере
        self.auto_recovery_keys_added = 0
        self._awaiting_key_replenishment = False
        self.keys_map = {}
        self.shutting_down_workers = set()
        self.ramp_up_timer = QtCore.QTimer()
        self.session_monitor_timer = QtCore.QTimer()
        # Пул потоков и карта для отслеживания задач
        self.executor = None 
        self.active_workers_map = {} # Теперь хранит {worker_id: future}
        self._worker_finished_signal.connect(self._on_worker_finished)


    # --- НАЧАЛО НОВОГО КОДА: Слоты для управления таймерами ---
