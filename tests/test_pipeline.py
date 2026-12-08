import pytest

from full_cycle_app.common.pipeline import PipelineContext


def test_pipeline_context_keeps_run_id_when_binding_chapter():
    # Проверяет, что переход к главе не создаёт новый pipeline run.
    context = PipelineContext.create("project-1")
    chapter = context.for_chapter("chapter-7")

    assert chapter.project_id == "project-1"
    assert chapter.run_id == context.run_id
    assert chapter.chapter_id == "chapter-7"


def test_pipeline_context_rejects_empty_project_id():
    # Проверяет диагностичный отказ при создании контекста без project_id.
    with pytest.raises(ValueError, match="project_id is required"):
        PipelineContext.create("   ")
