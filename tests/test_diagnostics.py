from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage


def test_diagnostics_store_preserves_pipeline_context_and_details(tmp_path):
    # Проверяет сохранение project/chapter/run context и технических деталей события.
    store = DiagnosticsStore(tmp_path / "diagnostics.db")
    context = PipelineContext.create("project-1").for_chapter("chapter-3")

    event_id = store.record(
        context,
        PipelineStage.TRANSLATOR,
        "completed",
        "translation done",
        details={"chars": 1234, "provider": "gemini"},
    )
    events = store.list_run_events(context.run_id)
    store.close()

    assert event_id > 0
    assert events == [
        {
            "id": event_id,
            "created_at": events[0]["created_at"],
            "project_id": "project-1",
            "run_id": context.run_id,
            "chapter_id": "chapter-3",
            "stage": "translator",
            "status": "completed",
            "message": "translation done",
            "details": {"chars": 1234, "provider": "gemini"},
        }
    ]


def test_diagnostics_store_orders_events_by_creation(tmp_path):
    # Проверяет стабильный порядок диагностической трассы одного запуска.
    store = DiagnosticsStore(tmp_path / "diagnostics.db")
    context = PipelineContext.create("project-1")

    store.record(context, PipelineStage.ORCHESTRATOR, "started")
    store.record(context, PipelineStage.SOURCE, "started")
    store.record(context, PipelineStage.SOURCE, "completed")
    events = store.list_run_events(context.run_id)
    store.close()

    assert [(event["stage"], event["status"]) for event in events] == [
        ("orchestrator", "started"),
        ("source", "started"),
        ("source", "completed"),
    ]
