from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.projects.deletion import delete_projects_with_optional_backup
from full_cycle_app.storage.store import ProjectStore


class ProjectDeletionWorker(QObject):
    """Runs the safety backup and cascading project delete outside the GUI thread."""

    finished = pyqtSignal(object)

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        backup_manager: DatabaseBackupManager,
        project_ids: list[int],
        create_backup: bool = True,
    ) -> None:
        # Фиксирует immutable-на-практике набор проектов до запуска worker thread.
        super().__init__()
        self.project_store = project_store
        self.backup_manager = backup_manager
        self.project_ids = sorted({int(value or 0) for value in project_ids if int(value or 0) > 0})
        self.create_backup = bool(create_backup)
        self.result: dict[str, Any] = {}

    @pyqtSlot()
    def run(self) -> None:
        # Делегирует UI-free core operation, поэтому worker безопасно живёт в отдельном QThread.
        self.result = delete_projects_with_optional_backup(
            project_store=self.project_store,
            backup_manager=self.backup_manager,
            project_ids=self.project_ids,
            create_backup=self.create_backup,
        )
        self.finished.emit(dict(self.result))
