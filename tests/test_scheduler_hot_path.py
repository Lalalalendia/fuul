from source_contracts import read_feature_source
from pathlib import Path


WORKERS = Path("src/full_cycle_app/translation/gemini/core/workers.py")
TASK_MANAGER = Path("src/full_cycle_app/translation/gemini/core/task_manager.py")


def test_worker_scheduler_is_event_driven_instead_of_100ms_polling() -> None:
    # Защищает hot path: worker ждет completion/queue event и не крутит постоянный sleep(0.1).
    text = WORKERS.read_text(encoding="utf-8")
    loop = text.split("async def _async_processing_loop", 1)[1].split("def check_session", 1)[0]
    assert "await asyncio.sleep(0.1)" not in loop
    assert "await self._wait_for_scheduler_change(active_tasks)" in loop
    assert "wait_for_work_change" in text
    assert "asyncio.FIRST_COMPLETED" in text


def test_scheduler_tick_uses_one_debt_summary_snapshot() -> None:
    # Защищает от старой пары has_pending_translation_debt + translation_debt_summary в одном scheduler tick.
    text = WORKERS.read_text(encoding="utf-8")
    loop = text.split("async def _async_processing_loop", 1)[1].split("def check_session", 1)[0]
    assert "has_pending_translation_debt" not in loop
    assert "debt_summary_getter" in loop
    assert "_should_process_translation_debt(debt_summary)" in loop


def test_task_manager_wakes_async_workers_after_committed_queue_change() -> None:
    # Защищает thread-safe queue revision/wakeup и отсутствие wake до успешного commit.
    text = read_feature_source(TASK_MANAGER)
    write = text.split("def _get_write_conn", 1)[1].split("def _get_read_only_conn", 1)[0]
    assert "committed = False" in write
    assert "conn.commit()" in write
    assert "committed = True" in write
    assert "if committed:" in write
    assert "self._notify_work_change()" in write
    assert "def work_revision" in text
    assert "async def wait_for_work_change" in text
    assert "loop.call_soon_threadsafe(event.set)" in text


def test_translation_debt_summary_is_cached_between_debt_transitions() -> None:
    # Защищает cache debt summary: JSON payload rows не перечитываются на каждом normal task claim.
    text = read_feature_source(TASK_MANAGER)
    summary = text.split("def translation_debt_summary", 1)[1].split("def claim_translation_debt_pack", 1)[0]
    assert "_debt_summary_cache_revision == revision" in summary
    assert "self._debt_summary_cache =" in summary
    assert "self._pending_debt_cache = pending_count > 0" in summary
    assert "def _invalidate_translation_debt_cache" in text
    claim = text.split("def claim_translation_debt_pack", 1)[1].split("def release_translation_debt_pack", 1)[0]
    assert "self._get_write_conn(debt_changed=True)" in claim
    write = text.split("def _get_write_conn", 1)[1].split("def _get_read_only_conn", 1)[0]
    assert "if committed and debt_changed:" in write
    assert write.index("self._invalidate_translation_debt_cache()") < write.index("self._notify_work_change()")


def test_stop_paths_wake_scheduler_immediately() -> None:
    # Защищает stop/graceful responsiveness после удаления 100-мс polling.
    text = WORKERS.read_text(encoding="utf-8")
    graceful = text.split("def initiate_graceful_shutdown", 1)[1].split("def _translation_request_cost", 1)[0]
    cancel = text.split("def cancel", 1)[1]
    assert "self._wake_scheduler()" in graceful
    assert "self._wake_scheduler()" in cancel
