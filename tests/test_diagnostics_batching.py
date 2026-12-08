import sqlite3

from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage


def _count(path) -> int:
    # Читает persisted rows отдельным connection, не видящим in-memory очередь store.
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute("SELECT COUNT(*) FROM diagnostic_events").fetchone()[0])
    finally:
        conn.close()


def test_diagnostics_batches_normal_events_until_flush(tmp_path) -> None:
    # Защищает write-behind: обычная серия не делает commit на каждое событие.
    path = tmp_path / "diagnostics.sqlite3"
    store = DiagnosticsStore(path)
    store._flush_delay_sec = 10.0
    context = PipelineContext.create("p1")
    for index in range(8):
        store.record(context, PipelineStage.SOURCE, "progress", details={"index": index})
    assert _count(path) == 0
    assert store.flush() == 8
    assert _count(path) == 8
    store.close()


def test_diagnostics_failed_event_flushes_immediately(tmp_path) -> None:
    # Гарантирует durable fatal-path без ожидания debounce timer.
    path = tmp_path / "diagnostics.sqlite3"
    store = DiagnosticsStore(path)
    store._flush_delay_sec = 10.0
    context = PipelineContext.create("p1")
    store.record(context, PipelineStage.SOURCE, "progress")
    store.record(context, PipelineStage.SOURCE, "failed", "boom")
    assert _count(path) == 2
    store.close()
