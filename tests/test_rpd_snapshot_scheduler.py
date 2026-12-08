from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.translation.gemini.api.managers import ApiKeyManager


WORKERS = Path("src/full_cycle_app/translation/gemini/core/workers.py")
ENGINE = Path("src/full_cycle_app/translation/gemini/core/translation_engine.py")
SETTINGS = Path("src/full_cycle_app/translation/gemini/utils/settings.py")


def test_worker_scheduler_reads_one_multi_key_rpd_snapshot_per_burst() -> None:
    # Защищает scheduler hot path от повторных per-key budget lookup на каждом claim.
    text = WORKERS.read_text(encoding="utf-8")
    loop = text.split("async def _async_processing_loop", 1)[1].split("def check_session", 1)[0]
    budget = text.split("def _scheduler_rpd_snapshot", 1)[1].split("def _debt_packing_budget", 1)[0]
    assert loop.count("rpd_snapshot = self._scheduler_rpd_snapshot()") == 1
    assert "rpd_snapshot=rpd_snapshot" in loop
    assert "debt_summary=debt_summary" in loop
    assert "get_remaining_request_budget_snapshot" in budget
    assert "get_remaining_request_budget'" not in budget


def test_debt_runway_uses_same_rpd_snapshot_without_settings_lookup() -> None:
    # Защищает распределение recovery reserve от N budget lookups по числу API-ключей.
    text = WORKERS.read_text(encoding="utf-8")
    method = text.split("def _assigned_translation_debt_runway", 1)[1].split("def _new_translation_budget_status", 1)[0]
    assert "rpd_snapshot.get(key)" in method
    assert "get_remaining_request_budget" not in method
    assert "get_usable_keys" in method


def test_rpd_counter_events_wake_event_driven_scheduler() -> None:
    # Гарантирует refresh snapshot сразу после provider start, а не по аварийному timeout.
    text = WORKERS.read_text(encoding="utf-8")
    on_event = text.split("def on_event", 1)[1].split("def run", 1)[0]
    assert "request_count_updated" in on_event
    assert "key_statuses_updated" in on_event
    assert "self._wake_scheduler()" in on_event


def test_api_key_manager_returns_one_stable_usable_key_snapshot() -> None:
    # Проверяет один lock-acquisition для фильтрации paused/exhausted ключей scheduler-а.
    manager = ApiKeyManager(["key-a", "key-b", "key-c"])
    manager.pause_key("key-b")
    manager.mark_key_exhausted("key-c")
    assert manager.get_usable_keys() == ("key-a",)


def test_recovery_key_selection_uses_one_snapshot_for_all_candidates() -> None:
    # Защищает редкий recovery-key scan от возврата линейного per-key SettingsManager lookup.
    text = read_feature_source(ENGINE)
    method = text.split("def _try_auto_add_recovery_key", 1)[1].split("def _try_launch_replacement", 1)[0]
    assert "get_remaining_request_budget_snapshot" in method
    assert "get_remaining_request_budget'" not in method
    assert "remaining_by_key" in method


def test_settings_budget_snapshot_does_not_deepcopy_request_histories() -> None:
    # Защищает snapshot API от копирования всех nested request histories на каждый scheduler wakeup.
    text = read_feature_source(SETTINGS)
    method = text.split("def get_remaining_request_budget_snapshot", 1)[1].split("def get_request_timestamps", 1)[0]
    assert "copy.deepcopy" not in method
    assert "self._rpd_key_snapshot" in method
    assert "_get_request_count_for_snapshot_key_info" in method
    assert "_get_status_for_model" not in method
