import os
import json
import time
import unicodedata
import copy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from PyQt6 import QtWidgets, QtCore
from PyQt6.QtCore import QObject, pyqtSlot, pyqtSignal
import threading
from ..api import config as api_config
from .atomic_io import atomic_write_json
from .rpd_ledger import RpdLedger
from full_cycle_app.translation.gemini.locking import PatientLock
from .settings_store.persistence import PersistenceOperations
from .settings_store.keys import KeysOperations
from .settings_store.projects import ProjectsOperations
from .settings_store.usage import UsageOperations
from .settings_store.presets import PresetsOperations

class SettingsManager(PersistenceOperations, KeysOperations, ProjectsOperations, UsageOperations, PresetsOperations, QObject):
    _save_requested = pyqtSignal()
    _save_finished = pyqtSignal(object, object, object)
    def __init__(self, event_bus=None, config_file=None):
        # Инициализирует settings cache, debounce timer и неблокирующий background persistence.
        super().__init__()
        # --- 1. Сначала настраиваем внутреннее состояние (Пути) ---
        if config_file:
            self.config_file = config_file
            self.config_dir = os.path.dirname(config_file)
        else:
            # Используем более современный способ (или оставляем ваш expanduser)
            self.config_dir = os.path.expanduser("~/.epub_translator")
            self.config_file = os.path.join(self.config_dir, "settings.json")
        # ВАЖНО: Гарантируем, что папка существует сразу при инициализации
        try:
            os.makedirs(self.config_dir, exist_ok=True)
        except Exception as e:
            print(f"[CRITICAL] SettingsManager не может создать папку конфига: {e}")
        # --- 2. Получаем внешние зависимости ---
        app = QtWidgets.QApplication.instance()
        # Добавляем проверку на существование app для безопасности в тестах
        self.bus = event_bus or (getattr(app, 'event_bus', None) if app else None)
        # --- 3. И в самом конце — подключаем связь (Безопасность) ---
        if self.bus:
            self.bus.event_posted.connect(self.on_event)
        else:
            # Вместо print лучше использовать логирование, но для начала сойдет
            print("[WARN] SettingsManager не получил event_bus.")
        self.ensure_config_dir()
        # --- КЛЮЧЕВЫЕ КОМПОНЕНТЫ КЭШИРУЮЩЕЙ АРХИТЕКТУРЫ ---
        self.file_lock = PatientLock()
        self._rpd_ledger = RpdLedger(os.path.join(self.config_dir, "rpd_ledger.sqlite3"))
        self._rpd_snapshot_lock = threading.Lock()
        self._rpd_key_snapshot = {}
        self._cache = {}
        self._is_dirty = False
        self._save_generation = 0
        self._save_thread = None
        self._save_thread_generation = None
        self._save_state_lock = threading.Lock()
        self._disk_save_lock = threading.Lock()
        self._save_finished.connect(self._on_background_save_finished, QtCore.Qt.ConnectionType.QueuedConnection)
        # Таймер для отложенной записи (debouncing)
        self._save_timer = QtCore.QTimer()
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(2500) # Задержка в 2.5 секунды
        self._save_timer.timeout.connect(self._perform_save)
        self._save_requested.connect(self._save_timer.start)
        # Первоначальная загрузка кэша
        with self.file_lock:
            self._load_from_disk_unsafe()
            self._migrate_legacy_rpd_history_unsafe()
            self._publish_rpd_snapshot_unsafe()
        # Гарантированное сохранение при выходе из приложения
        if app:
            app.aboutToQuit.connect(self.flush)
    def _post_event(self, name: str, data: dict = None):
        if not self.bus: return
        event = {'event': name, 'source': 'SettingsManager', 'data': data or {}}
        self.bus.event_posted.emit(event)
    # --- ВНУТРЕННИЕ МЕТОДЫ УПРАВЛЕНИЯ КЭШЕМ И ФАЙЛОМ ---







    # --- ПУБЛИЧНЫЕ МЕТОДЫ: Адаптированы для работы с кэшем ---


    # --- ОСТАЛЬНЫЕ МЕТОДЫ, РАБОТАЮЩИЕ С КЭШЕМ ---


