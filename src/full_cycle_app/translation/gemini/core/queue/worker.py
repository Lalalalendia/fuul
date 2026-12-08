from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class TaskDBWorker(QThread):
    finished = pyqtSignal()

    def __init__(self, target_func, *args, **kwargs):
        super().__init__()
        self.target_func = target_func
        self.args = args
        self.kwargs = kwargs
        self.result = None

    def run(self):
        try:
            self.result = self.target_func(*self.args, **self.kwargs)
        except Exception as exc:
            print(f"[CRITICAL DB WORKER ERROR] Ошибка в фоновой задаче: {exc}")
            self.result = None
        finally:
            self.finished.emit()
