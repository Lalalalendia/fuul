from __future__ import annotations

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from full_cycle_app.rulate.account_books import RulateAccountBooksWorker
from full_cycle_app.ui.preferences import ui_preferences


class AccountBooksImportDialog(QDialog):
    """Collect all books visible in a Rulate account and import missing ones as projects."""

    COL_PICK = 0
    COL_ID = 1
    COL_TITLE = 2
    COL_STATUS = 3

    def __init__(self, *, project_store, account: dict, parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self.account = dict(account or {})
        self.worker: RulateAccountBooksWorker | None = None
        self.books: list[dict] = []
        self.import_result: dict = {}
        self.catalog_archive_result: dict = {}
        self._loading_selection = False

        login = str(self.account.get("login") or "")
        self.setWindowTitle(f"Книги аккаунта — {login}")
        self.resize(900, 620)

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.summary = QLabel(f"Аккаунт: {login}")
        top.addWidget(self.summary, 1)
        self.reload_button = QPushButton("🔄 Собрать книги")
        self.reload_button.clicked.connect(self.start_scan)
        top.addWidget(self.reload_button)
        root.addLayout(top)

        self.status = QLabel("Открываю статистику аккаунта и собираю список книг…")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Добавить", "Rulate ID", "Название", "Состояние"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemChanged.connect(self._on_item_changed)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_PICK, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_ID, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_TITLE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.select_new_button = QPushButton("Выбрать новые")
        self.select_new_button.clicked.connect(self._select_new)
        buttons.addWidget(self.select_new_button)
        self.clear_button = QPushButton("Снять всё")
        self.clear_button.clicked.connect(self._clear_selection)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        self.import_button = QPushButton("Добавить выбранные проекты")
        self.import_button.clicked.connect(self.import_selected)
        self.import_button.setEnabled(False)
        buttons.addWidget(self.import_button)
        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        root.addLayout(buttons)

        QTimer.singleShot(0, self.start_scan)

    def _set_busy(self, busy: bool) -> None:
        self.reload_button.setEnabled(not busy)
        self.table.setEnabled(not busy)
        self.select_new_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.import_button.setEnabled((not busy) and self._selected_count() > 0)

    def start_scan(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self.books = []
        self.catalog_archive_result = {}
        self.table.setRowCount(0)
        self.progress.setValue(0)
        self.status.setText("Собираю книги со страницы статистики аккаунта…")
        self._set_busy(True)
        self.worker = RulateAccountBooksWorker(account=self.account, headless=False, parent=self)
        self.worker.status.connect(self.status.setText)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.completed.connect(self._on_scan_completed)
        self.worker.failed.connect(self._on_scan_failed)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def _on_scan_completed(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        self.books = [dict(book) for book in (data.get("books") or []) if isinstance(book, dict)]
        try:
            if int(data.get("account_id") or 0) != int(self.account.get("id") or 0):
                raise ValueError("Данные статистики относятся к другому аккаунту")
            # A missing book in this account's catalog is not a missing
            # Rulate book; project lifecycle must not be changed here.
            self.catalog_archive_result = {"archived": 0}
        except Exception as exc:
            self.catalog_archive_result = {"archived": 0, "skipped_reason": str(exc)}
        self._fill_table()
        new_count = self._selected_count()
        summary = (
            f"Найдено книг: {len(self.books)}. Новых проектов: {new_count}. "
            "Статусы проектов не менялись."
        )
        reason = str(self.catalog_archive_result.get("skipped_reason") or "")
        if not bool(data.get("catalog_complete")):
            reason = str(data.get("archive_skip_reason") or "не удалось подтвердить полноту списка")
            summary += f" Внимание: список не подтверждён как полный ({reason})."
        elif reason:
            summary += f" Предупреждение: {reason}"
        self.status.setText(summary)
        self.progress.setValue(100)
        self._set_busy(False)

    def _on_scan_failed(self, message: str) -> None:
        self.progress.setValue(0)
        self.status.setText(str(message or "Ошибка сбора книг"))
        self._set_busy(False)
        QMessageBox.warning(self, "Книги аккаунта", str(message or "Не удалось собрать книги"))

    def _on_worker_finished(self) -> None:
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()

    def _fill_table(self) -> None:
        account_id = int(self.account.get("id") or 0)
        accounts = {int(row.get("id") or 0): str(row.get("login") or "") for row in self.project_store.list_accounts()}
        book_ids = [int(book.get("book_id_site") or 0) for book in self.books]
        existing_by_book = self.project_store.get_projects_by_rulate_ids(book_ids)
        self._loading_selection = True
        self.table.setRowCount(len(self.books))
        for row, book in enumerate(self.books):
            book_id = int(book.get("book_id_site") or 0)
            existing = existing_by_book.get(book_id)

            pick = QTableWidgetItem("")
            pick.setFlags(pick.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            status = "Новый"
            can_import = existing is None
            if existing is not None:
                owner_id = int(existing.get("account_id") or 0)
                if owner_id == account_id:
                    status = "Уже добавлена"
                else:
                    owner = accounts.get(owner_id) or f"ID {owner_id}"
                    status = f"Уже у аккаунта {owner}"
            pick.setCheckState(Qt.CheckState.Checked if can_import else Qt.CheckState.Unchecked)
            pref_key = f"account_books.{account_id}.book.{book_id}.checked"
            if can_import and ui_preferences.has(pref_key):
                remembered = ui_preferences.get_bool(pref_key, True)
                pick.setCheckState(Qt.CheckState.Checked if remembered else Qt.CheckState.Unchecked)
            if not can_import:
                pick.setFlags(pick.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            pick.setData(Qt.ItemDataRole.UserRole, dict(book))
            self.table.setItem(row, self.COL_PICK, pick)

            id_item = QTableWidgetItem(str(book_id))
            id_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, self.COL_ID, id_item)
            self.table.setItem(row, self.COL_TITLE, QTableWidgetItem(str(book.get("book_name") or "")))
            status_item = QTableWidgetItem(status)
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, self.COL_STATUS, status_item)
        self._loading_selection = False
        self.import_button.setEnabled(self._selected_count() > 0)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading_selection or item is None or item.column() != self.COL_PICK:
            return
        if not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        book = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(book, dict):
            return
        account_id = int(self.account.get("id") or 0)
        book_id = int(book.get("book_id_site") or 0)
        if account_id > 0 and book_id > 0:
            ui_preferences.set(
                f"account_books.{account_id}.book.{book_id}.checked",
                item.checkState() == Qt.CheckState.Checked,
            )
        self.import_button.setEnabled(self._selected_count() > 0)

    def _selected_books(self) -> list[dict]:
        selected: list[dict] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_PICK)
            if item is None or not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
                continue
            if item.checkState() != Qt.CheckState.Checked:
                continue
            value = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(value, dict):
                selected.append(dict(value))
        return selected

    def _selected_count(self) -> int:
        return len(self._selected_books())

    def _set_all_new_selection(self, checked: bool) -> None:
        account_id = int(self.account.get("id") or 0)
        updates: dict[str, bool] = {}
        self._loading_selection = True
        try:
            for row in range(self.table.rowCount()):
                item = self.table.item(row, self.COL_PICK)
                if item is None or not bool(item.flags() & Qt.ItemFlag.ItemIsEnabled):
                    continue
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                book = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(book, dict):
                    book_id = int(book.get("book_id_site") or 0)
                    if account_id > 0 and book_id > 0:
                        updates[f"account_books.{account_id}.book.{book_id}.checked"] = bool(checked)
        finally:
            self._loading_selection = False
        ui_preferences.update(updates)
        self.import_button.setEnabled(self._selected_count() > 0)

    def _select_new(self) -> None:
        self._set_all_new_selection(True)

    def _clear_selection(self) -> None:
        self._set_all_new_selection(False)

    def import_selected(self) -> None:
        selected = self._selected_books()
        if not selected:
            QMessageBox.information(self, "Книги аккаунта", "Не выбрано ни одной новой книги")
            return
        try:
            result = self.project_store.import_account_books(int(self.account.get("id") or 0), selected)
        except Exception as exc:
            QMessageBox.warning(self, "Книги аккаунта", str(exc))
            return
        self.import_result = dict(result or {})
        created = int(self.import_result.get("created") or 0)
        skipped = int(self.import_result.get("skipped") or 0)
        conflicts = len(self.import_result.get("conflicts") or [])
        QMessageBox.information(
            self,
            "Книги аккаунта",
            f"Добавлено проектов: {created}\n"
            f"Уже существовало: {skipped}\n"
            f"Конфликтов владельца: {conflicts}\n\n"
            "Оглавления можно собрать обычной синхронизацией Rulate; массовый импорт не открывает каждую книгу отдельно.",
        )
        self.accept()

    def closeEvent(self, event) -> None:
        worker = self.worker
        if worker is not None and worker.isRunning():
            worker.stop()
            worker.wait(3_000)
        super().closeEvent(event)
