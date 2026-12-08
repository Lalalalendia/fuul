from __future__ import annotations

import traceback

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from .project_resolver import fetch_rulate_project


class RulateProjectResolveWorker(QObject):
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, raw_url: str, parent=None):
        # Сохраняет URL нового проекта для фонового чтения страницы Rulate.
        super().__init__(parent)
        self.raw_url = str(raw_url or "").strip()

    @pyqtSlot()
    def run(self) -> None:
        # Получает метаданные проекта Rulate вне GUI-потока.
        try:
            self.finished.emit(fetch_rulate_project(self.raw_url))
        except Exception:
            self.failed.emit(traceback.format_exc())
