from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, QThread, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from full_cycle_app.common.activity import activity_registry
from full_cycle_app.storage.backup import DatabaseBackupError, DatabaseBackupManager


_REASON_LABELS = {
    "manual": "Вручную",
    "startup": "Авто: запуск",
    "periodic": "Авто: периодический",
    "pre_delete_project": "Перед удалением проекта",
    "pre_delete_account": "Перед удалением аккаунта",
    "pre_restore": "Перед восстановлением",
}


def _format_size(value: int) -> str:
    size = float(max(0, int(value or 0)))
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024.0 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} ГБ"


def _format_time(value: str) -> str:
    try:
        dt = datetime.fromisoformat(str(value or ""))
        return dt.astimezone().strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return str(value or "")


class _BackupOperationWorker(QObject):
    # SQLite snapshot, ZIP compression and restore verification must never run in the GUI thread.
    finished = pyqtSignal(object, str)

    def __init__(self, manager: DatabaseBackupManager, operation: str, path: Path | None = None, *, reason: str = "manual"):
        super().__init__()
        self.manager = manager
        self.operation = operation
        self.path = path
        self.reason = reason

    def run(self) -> None:
        try:
            with activity_registry.track("backup"):
                if self.operation == "create":
                    result = self.manager.create_backup(reason=self.reason, skip_if_unchanged=False)
                elif self.operation == "restore" and self.path is not None:
                    result = self.manager.schedule_restore(self.path)
                else:
                    raise ValueError(f"Unknown backup operation: {self.operation}")
        except Exception as exc:
            self.finished.emit(None, str(exc))
        else:
            self.finished.emit(result, "")


class SafetyBackupProgressDialog(QDialog):
    """Wait for a required snapshot while keeping the Qt event loop responsive."""

    def __init__(self, manager: DatabaseBackupManager, reason: str, parent=None):
        super().__init__(parent)
        self.result_info = None
        self.error = ""
        self.setWindowTitle("Резервная копия")
        root = QVBoxLayout(self)
        root.addWidget(QLabel("Создаётся защитная копия перед удалением…"))
        from PyQt6.QtWidgets import QProgressBar
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        root.addWidget(progress)
        self._thread = QThread(self)
        self._worker = _BackupOperationWorker(manager, "create", reason=reason)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._completed)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.finished.connect(self._thread.quit)
        self._thread.finished.connect(self.accept)
        self._thread.start()

    def _completed(self, result, error: str) -> None:
        self.result_info = result
        self.error = error

    def reject(self) -> None:
        if not self._thread.isRunning():
            super().reject()

    def closeEvent(self, event) -> None:
        if self._thread.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)


def create_safety_backup_with_progress(manager: DatabaseBackupManager, reason: str, parent=None):
    dialog = SafetyBackupProgressDialog(manager, reason, parent)
    dialog.exec()
    dialog._thread.wait()
    if dialog.error:
        raise DatabaseBackupError(dialog.error)
    return dialog.result_info


class DatabaseBackupsDialog(QDialog):
    def __init__(self, *, manager: DatabaseBackupManager, parent=None, embedded: bool = False):
        # Строит менеджер бэкапов как отдельное окно или встроенную страницу настроек.
        super().__init__(parent)
        self.manager = manager
        self._embedded = bool(embedded)
        self._operation_thread: QThread | None = None
        self._operation_worker: _BackupOperationWorker | None = None
        self._operation_kind = ""
        self._operation_result = None
        self._operation_error = ""
        if not self._embedded:
            self.setWindowTitle("Бэкапы базы данных")
            self.resize(920, 520)

        root = QVBoxLayout(self)
        note = QLabel(
            "Бэкап создаётся через SQLite backup API, поэтому он консистентен даже при WAL. "
            "Восстановление выполняется при следующем запуске до открытия баз приложением."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(["Дата", "Тип", "Баз", "Размер", "Файл"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        root.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.create_button = QPushButton("💾 Создать сейчас")
        self.restore_button = QPushButton("↩ Восстановить при запуске")
        self.delete_button = QPushButton("🗑 Удалить бэкап")
        self.folder_button = QPushButton("📁 Папка")
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        buttons.addWidget(self.folder_button)
        if not self._embedded:
            close_button = QPushButton("Закрыть")
            buttons.addWidget(close_button)
            close_button.clicked.connect(self.reject)
        root.addLayout(buttons)
        self.operation_status = QLabel("")
        root.addWidget(self.operation_status)

        self.create_button.clicked.connect(self._create_backup)
        self.restore_button.clicked.connect(self._schedule_restore)
        self.delete_button.clicked.connect(self._delete_backup)
        self.folder_button.clicked.connect(self._open_folder)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self._reload()

    def _selected_path(self) -> Path | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return Path(str(value)) if value else None

    def _reload(self) -> None:
        infos = self.manager.list_backups()
        self.table.setRowCount(len(infos))
        for row, info in enumerate(infos):
            first = QTableWidgetItem(_format_time(info.created_at))
            first.setData(Qt.ItemDataRole.UserRole, str(info.path))
            self.table.setItem(row, 0, first)
            self.table.setItem(row, 1, QTableWidgetItem(_REASON_LABELS.get(info.reason, info.reason)))
            self.table.setItem(row, 2, QTableWidgetItem(str(info.database_count)))
            self.table.setItem(row, 3, QTableWidgetItem(_format_size(info.total_bytes)))
            self.table.setItem(row, 4, QTableWidgetItem(info.path.name))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        if infos:
            self.table.selectRow(0)
        self._update_actions()

    def is_busy(self) -> bool:
        return self._operation_thread is not None

    def _update_actions(self) -> None:
        selected = self._selected_path() is not None
        busy = self.is_busy()
        self.create_button.setEnabled(not busy)
        self.restore_button.setEnabled(selected and not busy)
        self.delete_button.setEnabled(selected and not busy)

    def _start_operation(self, kind: str, path: Path | None = None) -> None:
        if self.is_busy():
            return
        self._operation_kind = kind
        self._operation_result = None
        self._operation_error = ""
        self.operation_status.setText(
            "Создание резервной копии в фоне…" if kind == "create"
            else "Проверка архива перед восстановлением в фоне…"
        )
        thread = QThread(self)
        worker = _BackupOperationWorker(self.manager, kind, path)
        worker.moveToThread(thread)
        self._operation_thread = thread
        self._operation_worker = worker
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_operation_result)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(thread.quit)
        thread.finished.connect(self._on_operation_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self._update_actions()
        thread.start()

    def _on_operation_result(self, result: object, error: str) -> None:
        # Store result only. Re-enable actions when QThread has actually stopped.
        self._operation_result = result
        self._operation_error = str(error or "")

    def _on_operation_thread_finished(self) -> None:
        kind, info, error = self._operation_kind, self._operation_result, self._operation_error
        self._operation_thread = None
        self._operation_worker = None
        self._operation_kind = ""
        self._operation_result = None
        self._operation_error = ""
        self.operation_status.setText("Ошибка операции" if error else "Готово")
        if kind == "create":
            self._reload()
            if error:
                QMessageBox.warning(self, "Бэкап БД", f"Не удалось создать бэкап:\n{error}")
            elif info is None:
                QMessageBox.information(self, "Бэкап БД", "Базы данных пока не созданы.")
            else:
                QMessageBox.information(
                    self, "Бэкап БД",
                    f"Бэкап создан:\n{info.path.name}\n\nБаз: {info.database_count}, размер: {_format_size(info.total_bytes)}",
                )
        elif kind == "restore":
            self._update_actions()
            if error:
                QMessageBox.warning(self, "Восстановить базы", error)
            else:
                QMessageBox.information(
                    self, "Восстановление назначено",
                    f"На следующем запуске будет восстановлен:\n{info.path.name}\n\n"
                    "Закройте приложение и запустите его снова.",
                )
        self._update_actions()

    def _create_backup(self) -> None:
        self._start_operation("create")

    def _schedule_restore(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        answer = QMessageBox.warning(
            self,
            "Восстановить базы",
            "При следующем запуске текущие базы будут заменены выбранным снимком.\n\n"
            "Перед заменой программа автоматически попробует создать аварийный бэкап текущего состояния.\n"
            "queue_snapshot.db намеренно не восстанавливается.\n\nПродолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_operation("restore", path)

    def _delete_backup(self) -> None:
        if self.is_busy():
            return
        path = self._selected_path()
        if path is None:
            return
        answer = QMessageBox.question(
            self,
            "Удалить бэкап",
            f"Удалить файл бэкапа?\n{path.name}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.manager.delete_backup(path)
        except (OSError, DatabaseBackupError) as exc:
            QMessageBox.warning(self, "Удалить бэкап", str(exc))
            return
        self._reload()

    def _open_folder(self) -> None:
        self.manager.backup_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.manager.backup_dir)))

    def reject(self) -> None:
        if self.is_busy():
            QMessageBox.information(self, "Резервная копия", "Дождитесь завершения операции с базами данных")
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if self.is_busy():
            event.ignore()
            QMessageBox.information(self, "Резервная копия", "Дождитесь завершения операции с базами данных")
            return
        super().closeEvent(event)
