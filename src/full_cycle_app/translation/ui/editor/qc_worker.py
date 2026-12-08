from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal
from full_cycle_app.quality import QcService
from full_cycle_app.quality.fingerprint import attach_qc_fingerprint

class _ProjectQcWorker(QObject):
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, chapters: list[dict], *, stale_ids: set[int] | None = None):
        # Сохраняет immutable snapshot книги и optional stale-set для фонового incremental builder-QC.
        super().__init__()
        self._chapters = [dict(chapter) for chapter in chapters]
        self._stale_ids = None if stale_ids is None else {int(value) for value in stale_ids if int(value or 0) > 0}

    def run(self) -> None:
        # Выполняет полный либо incremental builder-QC без доступа к Qt UI и SQLite-соединению.
        try:
            service = QcService()
            if self._stale_ids is None:
                result = service.run_for_project(self._chapters)
            else:
                cached = {
                    int(chapter.get("id") or 0): dict(chapter.get("qc_fast") or {})
                    for chapter in self._chapters
                    if int(chapter.get("id") or 0) > 0
                }
                result = service.run_for_project_incremental(
                    self._chapters,
                    stale_ids=self._stale_ids,
                    cached_qc=cached,
                )
            for chapter in self._chapters:
                chapter_id = int(chapter.get("id") or 0)
                fingerprint = chapter.get("_fingerprint")
                if chapter_id in result and isinstance(fingerprint, dict):
                    result[chapter_id] = attach_qc_fingerprint(result[chapter_id], fingerprint)
        except (RuntimeError, TypeError, ValueError) as exc:
            self.failed.emit(str(exc))
            return
        self.finished.emit(result)


__all__ = [name for name in globals() if not name.startswith('__')]
