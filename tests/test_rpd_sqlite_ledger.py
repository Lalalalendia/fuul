import json
import sys
import threading
import time
import types
from pathlib import Path


class _Signal:
    def connect(self, *_args, **_kwargs):
        return None

    def emit(self, *_args, **_kwargs):
        return None


class _QTimer:
    def __init__(self):
        self.timeout = _Signal()
        self._active = False

    def setSingleShot(self, *_args):
        pass

    def setInterval(self, *_args):
        pass

    def start(self, *_args):
        self._active = True

    def stop(self):
        self._active = False

    def isActive(self):
        return self._active


def _pyqt_signal(*_args, **_kwargs):
    return _Signal()


def _pyqt_slot(*_args, **_kwargs):
    return lambda fn: fn


qtcore = types.ModuleType("PyQt6.QtCore")
qtcore.QObject = object
qtcore.pyqtSignal = _pyqt_signal
qtcore.pyqtSlot = _pyqt_slot
qtcore.QTimer = _QTimer
qtcore.Qt = types.SimpleNamespace(ConnectionType=types.SimpleNamespace(QueuedConnection=0))
qtwidgets = types.ModuleType("PyQt6.QtWidgets")
qtwidgets.QApplication = types.SimpleNamespace(instance=lambda: None)
pyqt6 = types.ModuleType("PyQt6")
pyqt6.QtCore = qtcore
pyqt6.QtWidgets = qtwidgets
sys.modules.setdefault("PyQt6", pyqt6)
sys.modules.setdefault("PyQt6.QtCore", qtcore)
sys.modules.setdefault("PyQt6.QtWidgets", qtwidgets)

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.utils.rpd_ledger import RpdLedger
from full_cycle_app.translation.gemini.utils.settings import SettingsManager


def _provider_config(shared=False):
    return {
        "display_name": "Gemini",
        "shared_request_counter": bool(shared),
        "reset_policy": {"type": "rolling", "duration_hours": 24},
        "models": {
            "Model": {"id": "model-1"},
            "Model 2": {"id": "model-2"},
        },
    }


def test_settings_migrates_legacy_rpd_history_to_sqlite_and_stops_rewriting_json(tmp_path, monkeypatch):
    monkeypatch.setattr(api_config, "_API_PROVIDERS", {"gemini": _provider_config()}, raising=False)
    config_file = tmp_path / "settings.json"
    now = time.time()
    config_file.write_text(
        json.dumps(
            {
                "api_keys_with_status": [
                    {
                        "key": "secret-key",
                        "provider": "gemini",
                        "status_by_model": {
                            "model-1": {
                                "exhausted_at": None,
                                "exhausted_level": 0,
                                "requests": [now - 20, {"ts": now - 10, "id": "legacy-id"}],
                            }
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = SettingsManager(config_file=str(config_file))
    key_info = manager.get_key_info("secret-key")
    assert manager.get_request_count(key_info, "model-1") == 2

    migrated = json.loads(config_file.read_text(encoding="utf-8"))
    assert migrated["api_keys_with_status"][0]["status_by_model"]["model-1"]["requests"] == []
    assert (tmp_path / "rpd_ledger.sqlite3").exists()

    json_before = config_file.read_bytes()
    allowed, before, after = manager.try_consume_request_budget("secret-key", "model-1", 3, required=1)
    assert (allowed, before, after) == (True, 1, 0)
    assert config_file.read_bytes() == json_before
    assert manager.get_request_count(manager.get_key_info("secret-key"), "model-1") == 3

    allowed, before, after = manager.try_consume_request_budget("secret-key", "model-1", 3, required=1)
    assert (allowed, before, after) == (False, 0, 0)

    second = SettingsManager(config_file=str(config_file))
    assert second.get_request_count(second.get_key_info("secret-key"), "model-1") == 3


def test_rpd_ledger_atomic_admission_across_threads(tmp_path):
    ledger = RpdLedger(tmp_path / "rpd.sqlite3")
    allowed = []
    guard = threading.Lock()
    since = time.time() - 3600

    def consume():
        result = ledger.try_consume(
            "same-key",
            model_id="model-1",
            provider="gemini",
            since=since,
            limit=20,
            required=1,
        )[0]
        with guard:
            allowed.append(result)
        ledger.close_thread_connection()

    threads = [threading.Thread(target=consume) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(bool(value) for value in allowed) == 20
    assert ledger.count_requests(
        "same-key",
        since=since,
        model_id="model-1",
        provider="gemini",
    ) == 20


def test_rpd_ledger_shared_counter_counts_provider_models_together(tmp_path):
    ledger = RpdLedger(tmp_path / "shared.sqlite3")
    since = time.time() - 3600
    assert ledger.try_consume(
        "shared-key", model_id="model-1", provider="gemini", since=since,
        limit=2, required=1, shared_request_counter=True, provider_model_ids=("model-1", "model-2")
    )[0]
    assert ledger.try_consume(
        "shared-key", model_id="model-2", provider="gemini", since=since,
        limit=2, required=1, shared_request_counter=True, provider_model_ids=("model-1", "model-2")
    )[0]
    allowed, before, after, count = ledger.try_consume(
        "shared-key", model_id="model-1", provider="gemini", since=since,
        limit=2, required=1, shared_request_counter=True, provider_model_ids=("model-1", "model-2")
    )
    assert (allowed, before, after, count) == (False, 0, 0, 2)


def test_rpd_ledger_atomic_admission_across_instances(tmp_path):
    path = tmp_path / "multi.sqlite3"
    ledgers = [RpdLedger(path), RpdLedger(path)]
    since = time.time() - 3600
    results = []
    guard = threading.Lock()

    def consume(index):
        allowed = ledgers[index % 2].try_consume(
            "shared-process-key",
            model_id="model-1",
            provider="gemini",
            since=since,
            limit=15,
            required=1,
        )[0]
        with guard:
            results.append(allowed)

    threads = [threading.Thread(target=consume, args=(i,)) for i in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(bool(value) for value in results) == 15
