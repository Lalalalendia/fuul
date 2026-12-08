from __future__ import annotations

from full_cycle_app.translation.api_keys import filter_valid_api_keys

import sqlite3

from full_cycle_app.common.performance import profiled_sqlite_connect
from pathlib import Path
from threading import Lock

from PyQt6 import QtCore, QtWidgets

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.core.task_manager import ChapterQueueManager
from full_cycle_app.translation.gemini.core.translation_engine import TranslationEngine
from full_cycle_app.translation.gemini.utils.glossary_tools import ContextManager
from full_cycle_app.translation.gemini.utils.settings import SettingsManager
from full_cycle_app.translation.legacy_keys import import_legacy_gemini_keys


class EventBus(QtCore.QObject):
    event_posted = QtCore.pyqtSignal(dict)
    data_changed = QtCore.pyqtSignal(str)

    def __init__(self, parent=None):
        # Создаёт локальную шину Gemini runtime без импорта старого application main.py.
        super().__init__(parent)
        self._data_store: dict[str, object] = {}
        self._lock = Lock()

    def set_data(self, key: str, value) -> None:
        # Потокобезопасно сохраняет runtime-state и сообщает подписчикам об изменении ключа.
        with self._lock:
            self._data_store[str(key)] = value
        self.data_changed.emit(str(key))

    def pop_data(self, key: str, default=None):
        # Потокобезопасно извлекает runtime-state с удалением записи.
        with self._lock:
            return self._data_store.pop(str(key), default)

    def get_data(self, key: str, default=None):
        # Потокобезопасно читает runtime-state без изменения хранилища.
        with self._lock:
            return self._data_store.get(str(key), default)


class GeminiRuntime(QtCore.QObject):
    def __init__(self, *, data_dir: str | Path, parent=None):
        # Инициализирует ленивую оболочку translation core для единого PyQt6 приложения.
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.event_bus: EventBus | None = None
        self.settings_manager: SettingsManager | None = None
        self.task_manager: ChapterQueueManager | None = None
        self.context_manager: ContextManager | None = None
        self.engine: TranslationEngine | None = None
        self.engine_thread: QtCore.QThread | None = None
        self.main_db_connection: sqlite3.Connection | None = None
        self._initialized = False
        self._legacy_key_import_result: dict[str, object] | None = None

    def ensure_settings_started(self) -> None:
        # Лениво поднимает только persistent Gemini config/key store; engine/QThread для вкладки настроек не нужен.
        if self.settings_manager is not None:
            return
        app = QtWidgets.QApplication.instance()
        if app is None:
            raise RuntimeError("Gemini runtime требует активный QApplication")
        api_config.initialize_configs()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.event_bus = EventBus(self)
        app.event_bus = self.event_bus
        current_settings_path = self.data_dir / "settings.json"
        self.settings_manager = SettingsManager(
            event_bus=self.event_bus,
            config_file=str(current_settings_path),
        )
        self._legacy_key_import_result = import_legacy_gemini_keys(
            self.settings_manager,
            current_config_path=current_settings_path,
        )
        app.settings_manager = self.settings_manager
        app.get_settings_manager = lambda: self.settings_manager

    def ensure_started(self) -> None:
        # Достраивает shared-memory queue и TranslationEngine поверх уже готового persistent settings runtime.
        if self._initialized:
            return
        self.ensure_settings_started()
        app = QtWidgets.QApplication.instance()
        if app is None:
            raise RuntimeError("Gemini runtime требует активный QApplication")
        assert self.event_bus is not None
        assert self.settings_manager is not None
        self.main_db_connection = profiled_sqlite_connect(
            api_config.SHARED_DB_URI, uri=True, check_same_thread=False, profile_label="translator_shared"
        )
        self.main_db_connection.row_factory = sqlite3.Row
        app.main_db_connection = self.main_db_connection
        self.task_manager = ChapterQueueManager(event_bus=self.event_bus)
        app.task_manager = self.task_manager
        context_dir = self.data_dir / "context"
        context_dir.mkdir(parents=True, exist_ok=True)
        self.context_manager = ContextManager(str(context_dir))
        app.context_manager = self.context_manager
        self.engine = TranslationEngine(
            context_manager=self.context_manager,
            settings_manager=self.settings_manager,
            task_manager=self.task_manager,
            event_bus=self.event_bus,
        )
        app.engine = self.engine
        self.engine_thread = QtCore.QThread(self)
        self.engine.moveToThread(self.engine_thread)
        self.engine_thread.finished.connect(self.engine.deleteLater)
        self.engine_thread.start()
        self._initialized = True

    def consume_legacy_key_import_result(self) -> dict[str, object] | None:
        # Возвращает результат автоимпорта старых keys ровно один раз для безопасного UI-лога.
        result = self._legacy_key_import_result
        self._legacy_key_import_result = None
        return dict(result) if result else None

    def list_api_keys(self, provider: str = "gemini") -> list[str]:
        # Возвращает structural-valid keys и исключает provider-auth rejected credentials.
        self.ensure_settings_started()
        assert self.settings_manager is not None
        statuses = [
            item for item in self.settings_manager.load_key_statuses()
            if item.get("provider") == provider and item.get("key")
        ]
        keys = [
            str(item.get("key") or "")
            for item in statuses
            if getattr(self.settings_manager, "is_key_auth_usable", lambda _info: True)(item)
        ]
        return filter_valid_api_keys(keys, provider)

    def save_api_keys(self, keys: list[str], provider: str = "gemini") -> int:
        # Добавляет новые API keys в штатный SettingsManager, сохраняя его RPD/status bookkeeping.
        self.ensure_settings_started()
        assert self.settings_manager is not None
        clean = set(filter_valid_api_keys(keys, provider))
        return int(self.settings_manager.add_keys_atomically(clean, provider) or 0)

    def shutdown(self) -> None:
        # Останавливает engine, если он был запущен, и flush-ит settings даже после settings-only использования runtime.
        if self.event_bus is not None and self.engine is not None and self.engine.session_id:
            self.event_bus.event_posted.emit({
                "event": "manual_stop_requested",
                "source": "FullCycleApp",
                "session_id": self.engine.session_id,
                "data": {},
            })
        if self.settings_manager is not None:
            self.settings_manager.flush()
        if self.engine_thread is not None:
            self.engine_thread.quit()
            self.engine_thread.wait(3000)
        if self.main_db_connection is not None:
            self.main_db_connection.close()
        self._initialized = False
