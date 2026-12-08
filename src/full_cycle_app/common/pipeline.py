from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from uuid import uuid4


class PipelineStage(str, Enum):
    SOURCE = "source"
    TRANSLATOR = "translator"
    CHECKER = "checker"
    PUBLISHER = "publisher"
    ORCHESTRATOR = "orchestrator"


@dataclass(frozen=True, slots=True)
class PipelineContext:
    project_id: str
    run_id: str
    chapter_id: str | None = None

    @classmethod
    def create(cls, project_id: str, *, chapter_id: str | None = None) -> "PipelineContext":
        # Создаёт неизменяемый контекст одного запуска pipeline.
        clean_project_id = str(project_id or "").strip()
        if not clean_project_id:
            raise ValueError("project_id is required")
        return cls(project_id=clean_project_id, run_id=uuid4().hex, chapter_id=chapter_id)

    def for_chapter(self, chapter_id: str) -> "PipelineContext":
        # Возвращает контекст текущего запуска, привязанный к конкретной главе.
        clean_chapter_id = str(chapter_id or "").strip()
        if not clean_chapter_id:
            raise ValueError("chapter_id is required")
        return PipelineContext(project_id=self.project_id, run_id=self.run_id, chapter_id=clean_chapter_id)
