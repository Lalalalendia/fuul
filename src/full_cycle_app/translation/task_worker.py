from __future__ import annotations

import traceback

from PyQt6 import QtCore


class TranslationTaskWorker(QtCore.QThread):
    def __init__(self, target, *args, parent=None, **kwargs):
        # Сохраняет callable и его аргументы для одного диагностичного background шага translator adapter.
        super().__init__(parent)
        self.target = target
        self.args = args
        self.kwargs = kwargs
        self.result = None
        self.error = ""

    def run(self) -> None:
        # Выполняет callable и сохраняет полный traceback вместо проглатывания ошибки existing TaskDBWorker.
        try:
            self.result = self.target(*self.args, **self.kwargs)
        except Exception:
            self.error = traceback.format_exc()


__all__ = ["TranslationTaskWorker"]
