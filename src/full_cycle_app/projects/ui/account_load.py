"""Safe background read for the left account selector.

The worker never touches Qt widgets and only borrows a pooled reader connection
through ProjectStore.list_projects(). The UI owns the request generation and is
responsible for discarding responses from a previously selected account.
"""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal
from time import perf_counter


class AccountProjectsLoadThread(QThread):
    loaded = pyqtSignal(int, int, object, str, float)

    def __init__(self, project_store, account_id: int, generation: int, parent=None):
        super().__init__(parent)
        self._project_store = project_store
        self._account_id = int(account_id)
        self._generation = int(generation)

    def run(self) -> None:
        started = perf_counter()
        try:
            rows = self._project_store.list_projects(self._account_id) if self._account_id >= 0 else []
            error = ""
        except Exception as exc:
            rows = []
            error = str(exc)
        self.loaded.emit(self._generation, self._account_id, rows, error, (perf_counter() - started) * 1000.0)


def is_current_account_result(
    *, generation: int, current_generation: int, account_id: int, selected_account_id: int
) -> bool:
    """Never paint a stale account's rows after another click or full refresh."""
    return (
        int(generation) == int(current_generation)
        and int(account_id) == int(selected_account_id)
    )
