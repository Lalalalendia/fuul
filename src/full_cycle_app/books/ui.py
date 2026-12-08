"""Book-first portfolio in Full Cycle App. Existing project dialogs remain the editor.

Only the reader service is used here: the catalog view cannot create or migrate
legacy SQLite databases, and it never selects an account on the user's behalf.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .portfolio import BookPortfolioSnapshot, load_book_portfolio, load_china_book_details
from .activation import activate_catalog_book
from .source_bridge import attach_catalog_source
from .account_binding import snapshot_before_account_change
from .funnel import set_funnel_stage
from .export import export_book_catalog_json
from full_cycle_app.ui.preferences import ui_preferences

FUNNEL_OPTIONS = (
    ("found", "\u041d\u0430\u0439\u0434\u0435\u043d\u043d\u044b\u0435"),
    ("selected", "\u041e\u0442\u043e\u0431\u0440\u0430\u043d\u043d\u044b\u0435"),
    ("active", "\u0410\u043a\u0442\u0438\u0432\u043d\u044b\u0435"),
    ("excluded", "\u041d\u0435 \u043d\u0430\u0448\u0438"),
    ("paused", "\u041e\u0442\u043b\u043e\u0436\u0435\u043d\u043d\u044b\u0435"),
)



class BookPortfolioModel(QAbstractTableModel):
    columns = (
        ("title", "Книга"),
        ("cn_title", "Оригинал"),
        ("funnel_label", "Отбор"),
        ("next_action", "Следующее действие"),
        ("toc_count", "Оглавление"),
        ("collected", "Собрано"),
        ("translated", "Переведено"),
        ("rulate_in_db", "Rulate в базе"),
        ("boosty_posts", "Boosty: посты"),
        ("account", "Rulate-аккаунт"),
        ("boosty_account", "Boosty-аккаунт"),
        ("origin", "Данные"),
    )

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.books: tuple[dict, ...] = ()

    def set_books(self, books: tuple[dict, ...]) -> None:
        self.beginResetModel()
        self.books = books
        self.endResetModel()

    def book_at(self, index: int) -> dict | None:
        return self.books[index] if 0 <= index < len(self.books) else None

    def rowCount(self, _parent: QModelIndex = QModelIndex()) -> int:
        return len(self.books)

    def columnCount(self, _parent: QModelIndex = QModelIndex()) -> int:
        return len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section][1]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.books):
            return None
        book = self.books[index.row()]
        field = self.columns[index.column()][0]
        value = book.get(field, "")
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.UserRole):
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            source = book.get("source_url") or "Нет привязанного первоисточника"
            note = "\nВнимание: найдены неоднозначные связи" if book["needs_review"] else ""
            return f"{book['title']}\nПервоисточник: {source}\nRulate ID: {book['rulate_id']}{note}"
        return None


class BookPortfolioFilter(QSortFilterProxyModel):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.query = ""
        self.stage = "all"
        self.setDynamicSortFilter(True)

    def set_search(self, text: str) -> None:
        self.query = str(text or "").strip().casefold()
        self.invalidateFilter()

    def set_stage(self, stage: str) -> None:
        self.stage = str(stage)
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, BookPortfolioModel):
            return False
        book = model.book_at(source_row)
        if book is None:
            return False
        if self.stage != "all" and book.get("funnel_stage") != self.stage:
            return False
        if not self.query:
            return True
        return self.query in " ".join(str(book.get(field) or "") for field in (
            "title", "cn_title", "account", "boosty_account", "source_url", "origin", "rulate_id", "next_action", "funnel_label"
        )).casefold()


class BookPortfolioReader(QThread):
    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, data_dir: Path, external_path: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.data_dir = data_dir
        self.external_path = external_path

    def run(self) -> None:
        try:
            result = load_book_portfolio(self.data_dir, external_china_db=self.external_path or None)
        except Exception as exc:
            self.failed.emit(f"Не удалось прочитать каталог: {exc}")
        else:
            self.loaded.emit(result)


class BookCatalogExportWorker(QThread):
    completed = pyqtSignal(int, str)
    failed = pyqtSignal(str)

    def __init__(self, data_dir: Path, target: str, external_path: str,
                 keys: tuple[str, ...] | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.data_dir = data_dir
        self.target = target
        self.external_path = external_path
        self.keys = keys

    def run(self) -> None:
        try:
            count = export_book_catalog_json(
                self.data_dir, self.target,
                external_china_db=self.external_path or None,
                keys=self.keys,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.completed.emit(count, self.target)


class BookPortfolioTab(QWidget):
    """New first tab; no changes to old Rulate or Boosty modules."""

    def __init__(
        self, data_dir: Path, open_project: Callable[[int], None],
        project_store=None,
        account_change_blocker: Callable[[int], str] | None = None,
        sync_rulate: Callable[[int], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._data_dir = Path(data_dir)
        self._project_store = project_store
        self._account_change_blocker = account_change_blocker
        self._sync_rulate = sync_rulate
        self._external_path = str(ui_preferences.get("books.external_china_db", "") or "")
        self._open_project = open_project
        self._reader: BookPortfolioReader | None = None
        self._export_worker: BookCatalogExportWorker | None = None
        self._refresh_queued = False
        self._model = BookPortfolioModel(self)
        self._filter = BookPortfolioFilter(self)
        self._filter.setSourceModel(self._model)
        self._setup_ui()
        self.refresh()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Все книги — Full Cycle App и China Manager"))
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Поиск книги, оригинала, аккаунта или источника")
        self.search.textChanged.connect(self._filter.set_search)
        toolbar.addWidget(self.search, 1)
        self.stage_filter = QComboBox(self)
        self.stage_filter.addItem("\u0412\u0441\u0435 \u043a\u043d\u0438\u0433\u0438", "all")
        for value, label in FUNNEL_OPTIONS:
            self.stage_filter.addItem(label, value)
        self.stage_filter.currentIndexChanged.connect(
            lambda _index: self._filter.set_stage(str(self.stage_filter.currentData()))
        )
        toolbar.addWidget(self.stage_filter)
        self.external_button = QPushButton("Выбрать БД China Manager…", self)
        self.external_button.setToolTip("Подключить существующую базу без копирования и изменения её содержимого")
        self.external_button.clicked.connect(self._choose_external_db)
        toolbar.addWidget(self.external_button)
        self.clear_external_button = QPushButton("Отключить БД", self)
        self.clear_external_button.clicked.connect(self._clear_external_db)
        self.clear_external_button.setEnabled(bool(self._external_path))
        toolbar.addWidget(self.clear_external_button)
        self.refresh_button = QPushButton("Обновить", self)
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)
        root.addLayout(toolbar)

        self.description = QLabel(
            "Каталоги первоисточников читаются без изменений. "
            "Привязка книги изменяет только базу проектов Full Cycle App после подтверждения. "
            "Совпадения названий не объединяются автоматически.", self
        )
        self.description.setWordWrap(True)
        root.addWidget(self.description)

        self.table = QTableView(self)
        self.table.setModel(self._filter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(self.open_selected_book)
        self.table.setSortingEnabled(True)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setResizeContentsPrecision(24)
        for i in range(len(self._model.columns)):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        funnel_actions = QHBoxLayout()
        funnel_actions.addWidget(QLabel("\u042d\u0442\u0430\u043f \u043a\u043d\u0438\u0433\u0438:", self))
        self.set_stage_combo = QComboBox(self)
        for value, label in FUNNEL_OPTIONS:
            self.set_stage_combo.addItem(label, value)
        funnel_actions.addWidget(self.set_stage_combo)
        self.apply_stage_button = QPushButton(
            "\u041f\u0440\u0438\u043c\u0435\u043d\u0438\u0442\u044c \u043a \u0432\u044b\u0431\u0440\u0430\u043d\u043d\u044b\u043c", self
        )
        self.apply_stage_button.clicked.connect(self._apply_funnel_stage)
        funnel_actions.addWidget(self.apply_stage_button)
        self.export_button = QPushButton(
            "\u0412\u044b\u0433\u0440\u0443\u0437\u0438\u0442\u044c JSON...", self
        )
        self.export_button.clicked.connect(self._export_json)
        funnel_actions.addWidget(self.export_button)
        funnel_actions.addStretch(1)
        root.addLayout(funnel_actions)

        footer = QHBoxLayout()
        self.info = QLabel("Чтение каталога…", self)
        self.info.setWordWrap(True)
        footer.addWidget(self.info, 1)
        self.open_button = QPushButton("Открыть книгу", self)
        self.open_button.clicked.connect(self.open_selected_book)
        footer.addWidget(self.open_button)
        self.change_account_button = QPushButton("Назначить аккаунт Rulate…", self)
        self.change_account_button.setToolTip("Изменить аккаунт доступа к книге без переноса переводов и глав")
        self.change_account_button.clicked.connect(self._change_selected_project_account)
        footer.addWidget(self.change_account_button)
        self.attach_source_button = QPushButton("Подключить источник China Manager…", self)
        self.attach_source_button.clicked.connect(self._attach_selected_catalog_source)
        footer.addWidget(self.attach_source_button)
        root.addLayout(footer)

    def refresh(self) -> None:
        if self._reader is not None:
            self._refresh_queued = True
            return
        self.refresh_button.setEnabled(False)
        self.info.setText("Чтение существующих баз…")
        reader = BookPortfolioReader(self._data_dir, self._external_path, self)
        self._reader = reader
        reader.loaded.connect(self._on_loaded)
        reader.failed.connect(self._on_failed)
        reader.finished.connect(self._on_reader_finished)
        reader.finished.connect(reader.deleteLater)
        reader.start()

    def _choose_external_db(self) -> None:
        name, _file_type = QFileDialog.getOpenFileName(
            self, "Подключить базу China Manager",
            self._external_path or str(self._data_dir),
            "SQLite (*.sqlite3 *.db *.sqlite);;Все файлы (*)",
        )
        if not name:
            return
        self._external_path = str(Path(name).expanduser().resolve())
        ui_preferences.set("books.external_china_db", self._external_path)
        self.clear_external_button.setEnabled(True)
        self.refresh()

    def _clear_external_db(self) -> None:
        self._external_path = ""
        ui_preferences.set("books.external_china_db", "")
        self.clear_external_button.setEnabled(False)
        self.refresh()

    def _on_loaded(self, snapshot: BookPortfolioSnapshot) -> None:
        self._model.set_books(snapshot.books)
        self.info.setText(
            f"Китайский каталог: {snapshot.china_count} · Проекты Full Cycle: "
            f"{snapshot.project_count} · Надёжно связаны: {snapshot.linked_count} · "
            f"Неоднозначные связи: {snapshot.ambiguous_count}"
            + ("\n" + " ".join(snapshot.warnings) if snapshot.warnings else "")
        )

    def _on_failed(self, message: str) -> None:
        # Keep the last known good view, never pretend a failed read is empty.
        self.info.setText(message)
        QMessageBox.warning(self, "Каталог книг", message)

    def _on_reader_finished(self) -> None:
        self._reader = None
        self.refresh_button.setEnabled(True)
        if self._refresh_queued:
            self._refresh_queued = False
            self.refresh()

    def _selected_books(self) -> list[dict]:
        selection = self.table.selectionModel()
        if selection is None:
            return []
        result = []
        for index in selection.selectedRows():
            source_index = self._filter.mapToSource(index)
            book = self._model.book_at(source_index.row())
            if book is not None:
                result.append(book)
        return result

    def _apply_funnel_stage(self) -> None:
        if self._project_store is None:
            return
        books = self._selected_books()
        if not books:
            QMessageBox.information(
                self, "\u041a\u0430\u0442\u0430\u043b\u043e\u0433",
                "\u0412\u044b\u0431\u0435\u0440\u0438\u0442\u0435 \u0445\u043e\u0442\u044f \u0431\u044b \u043e\u0434\u043d\u0443 \u043a\u043d\u0438\u0433\u0443",
            )
            return
        stage = str(self.set_stage_combo.currentData())
        for book in books:
            pid = int(book.get("project_id") or 0)
            if pid > 0 and self._account_change_blocker is not None:
                reason = self._account_change_blocker(pid)
                if reason:
                    QMessageBox.warning(self, "\u041a\u0430\u0442\u0430\u043b\u043e\u0433", reason)
                    return
        try:
            changed, backup = set_funnel_stage(
                self._project_store, data_dir=self._data_dir,
                targets=books, stage=stage,
                external_china_db=self._external_path or None,
            )
        except Exception as exc:
            QMessageBox.warning(self, "\u041a\u0430\u0442\u0430\u043b\u043e\u0433", str(exc))
            return
        if changed:
            self.refresh()
        self.info.setText(
            f"\u041e\u0431\u043d\u043e\u0432\u043b\u0435\u043d\u043e: {changed}. "
            + (f"\u041a\u043e\u043f\u0438\u044f: {backup.name}" if backup else "")
        )

    def _export_json(self) -> None:
        if self._export_worker is not None:
            return
        filtered = self._filter.rowCount()
        all_count = self._model.rowCount()
        keys = None
        if filtered < all_count:
            answer = QMessageBox.question(
                self, "JSON",
                "\u0412\u044b\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u0442\u043e\u043b\u044c\u043a\u043e \u0432\u0438\u0434\u0438\u043c\u044b\u0435 \u043a\u043d\u0438\u0433\u0438? "
                "\u041d\u0435\u0442 \u2014 \u0432\u0441\u0435 \u043a\u043d\u0438\u0433\u0438.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return
            if answer == QMessageBox.StandardButton.Yes:
                keys = tuple(
                    str(self._model.book_at(self._filter.mapToSource(self._filter.index(row, 0)).row())["key"])
                    for row in range(filtered)
                )
        target, _filter = QFileDialog.getSaveFileName(
            self, "\u0412\u044b\u0433\u0440\u0443\u0437\u043a\u0430 \u043a\u0430\u0442\u0430\u043b\u043e\u0433\u0430", 
            str(self._data_dir / "books_catalog.json"), "JSON (*.json)",
        )
        if not target:
            return
        if not Path(target).suffix:
            target += '.json'
        worker = BookCatalogExportWorker(
            self._data_dir, target, self._external_path,
            keys, self,
        )
        self._export_worker = worker
        self.export_button.setEnabled(False)
        worker.completed.connect(self._on_export_done)
        worker.failed.connect(self._on_export_failed)
        worker.finished.connect(self._on_export_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_export_done(self, count: int, path: str) -> None:
        self.info.setText(f"JSON: {count} \u043a\u043d\u0438\u0433. {path}")

    def _on_export_failed(self, message: str) -> None:
        QMessageBox.warning(self, "JSON", message)

    def _on_export_finished(self) -> None:
        self._export_worker = None
        self.export_button.setEnabled(True)

    def _selected_book(self) -> dict | None:
        index = self.table.currentIndex()
        if not index.isValid():
            return None
        source_index = self._filter.mapToSource(index)
        return self._model.book_at(source_index.row())

    def open_selected_book(self, _index: QModelIndex = QModelIndex()) -> None:
        book = self._selected_book()
        if book is None:
            return
        project_id = int(book["project_id"])
        if project_id > 0:
            self._open_project(project_id)
            return
        book_id = int(book["china_book_id"])
        try:
            details = load_china_book_details(
                self._data_dir, book_id, catalog=str(book.get("catalog") or "full"),
                external_china_db=self._external_path or None,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Книга", f"Не удалось открыть карточку источника: {exc}")
            return
        if details is None:
            QMessageBox.information(self, "Книга", "Книга отсутствует в каталоге. Нажмите «Обновить».")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(str(details.get("ru_title") or details.get("cn_title") or f"Книга {book_id}"))
        dialog.resize(790, 620)
        layout = QVBoxLayout(dialog)
        message = QLabel(
            "Эта книга пока не связана с проектом Full Cycle App. "
            "Оглавление и первоисточники доступны без регистрации Rulate. "
            "Сбор, перевод и публикация пока работают через существующую карточку проекта.", dialog
        )
        message.setWordWrap(True)
        layout.addWidget(message)
        body = QPlainTextEdit(dialog)
        body.setReadOnly(True)
        lines = [
            f"Русское название: {details.get('ru_title') or '—'}",
            f"Оригинал: {details.get('cn_title') or '—'}",
            f"Английское название: {details.get('en_title') or '—'}",
            f"Rulate: {details.get('rulate_url') or '—'}",
            f"Статус Rulate: {details.get('rulate_status') or 'не проверено'}",
            "", "Первоисточники:",
        ]
        lines.extend(f"{s.get('domain') or ''}: {s.get('book_url') or ''}" for s in details["sources"])
        lines.extend(["", f"Оглавление (первые {len(details['toc'])} глав):"])
        lines.extend(f"{c['chapter_index']}. {c['chapter_title']}" for c in details["toc"])
        body.setPlainText("\n".join(lines))
        layout.addWidget(body)
        actions = QHBoxLayout()
        actions.addStretch(1)
        if self._project_store is not None and str(details.get("rulate_status") or "").lower() != "taken":
            activate_button = QPushButton("Связать с проектом Rulate…", dialog)
            activate_button.clicked.connect(lambda: self._link_catalog_book(book, details, dialog))
            actions.addWidget(activate_button)
        close_button = QPushButton("Закрыть", dialog)
        close_button.clicked.connect(dialog.accept)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        dialog.exec()

    def _change_selected_project_account(self) -> None:
        """Book -> access account, never account -> ownership of local chapters."""
        book = self._selected_book()
        if book is None or self._project_store is None:
            return
        project_id = int(book.get("project_id") or 0)
        if project_id <= 0:
            QMessageBox.information(
                self, "Аккаунт книги", "Сначала свяжите книгу с Rulate-проектом.",
            )
            return
        if bool(book.get("needs_review")):
            QMessageBox.warning(self, "Аккаунт книги", "Сначала устраните спорную связь книги")
            return
        reason = self._account_change_blocker(project_id) if self._account_change_blocker else ""
        if reason:
            QMessageBox.warning(self, "Аккаунт книги", f"Смена аккаунта сейчас недоступна: {reason}")
            return
        project = self._project_store.get_project(project_id)
        if not project:
            QMessageBox.warning(self, "Аккаунт книги", "Проект больше не найден. Обновите каталог")
            return
        old_account = int(project.get("account_id") or 0)
        dlg = QDialog(self)
        dlg.setWindowTitle("Аккаунт доступа к книге Rulate")
        dlg.resize(490, 230)
        root = QVBoxLayout(dlg)
        note = QLabel(
            "Аккаунт нужен только для работы с этой книгой Rulate. "
            "Тексты, переводы, главы и история проекта не перемещаются. "
            "Убедитесь, что новый аккаунт имеет право изменять эту же книгу.", dlg,
        )
        note.setWordWrap(True)
        root.addWidget(note)
        form = QFormLayout()
        account_box = QComboBox(dlg)
        account_box.addItem("Выберите аккаунт", 0)
        for item in self._project_store.list_accounts():
            aid = int(item.get("id") or 0)
            account_box.addItem(str(item.get("login") or aid), aid)
            if aid == old_account:
                account_box.setCurrentIndex(account_box.count() - 1)
        form.addRow("Назначенный аккаунт:", account_box)
        root.addLayout(form)
        confirmed = QCheckBox(
            "Я проверил доступ нового аккаунта к этой книге на Rulate", dlg,
        )
        root.addWidget(confirmed)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=dlg,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Назначить")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        root.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_account = int(account_box.currentData() or 0)
        if new_account == old_account:
            return
        if new_account <= 0 or not confirmed.isChecked():
            QMessageBox.warning(self, "Аккаунт книги", "Выберите аккаунт и подтвердите право доступа")
            return
        reason = self._account_change_blocker(project_id) if self._account_change_blocker else ""
        if reason:
            QMessageBox.warning(self, "Аккаунт книги", f"Смена отменена: {reason}")
            return
        try:
            backup = snapshot_before_account_change(self._project_store)
            self._project_store.change_project_account(
                project_id, new_account, expected_account_id=old_account,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Аккаунт книги", str(exc))
            return
        self.refresh()
        response = QMessageBox.question(
            self, "Аккаунт назначен",
            f"Аккаунт доступа изменён. Проект #{project_id}, его главы и переводы сохранены.\n"
            f"Копия базы: {backup.name}\n\n"
            "Сверить оглавление этой книги на Rulate перед следующей выкладкой?",
        )
        if response == QMessageBox.StandardButton.Yes and self._sync_rulate is not None:
            self._sync_rulate(project_id)

    def _attach_selected_catalog_source(self) -> None:
        book = self._selected_book()
        if not book or self._project_store is None:
            return
        project_id = int(book.get("project_id") or 0)
        if project_id <= 0 or book.get("catalog") not in ("standalone", "external"):
            QMessageBox.information(
                self, "Источник China Manager",
                "Сначала свяжите книгу China Manager с проектом Rulate. "
                "Для внутреннего каталога источник подключается штатным способом.",
            )
            return
        if book.get("needs_review"):
            QMessageBox.warning(self, "Источник China Manager", "Сначала устраните неоднозначную связь книги")
            return
        if QMessageBox.question(
            self, "Источник China Manager",
            "Подключить оглавление выбранной книги напрямую из China Manager?\n"
            "Внешняя база останется без изменений. Собранные главы и переводы "
            "будут сохраняться в Full Cycle App.",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            result = attach_catalog_source(
                self._project_store, data_dir=self._data_dir, project_id=project_id,
                catalog=str(book["catalog"]), book_id=int(book["china_book_id"]),
                external_china_db=self._external_path or None,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Источник China Manager", str(exc))
            return
        QMessageBox.information(
            self, "Источник China Manager",
            f"Источник {'подключён' if result.created else 'уже подключён'}; глав в оглавлении: "
            f"{result.chapter_count}. Сбор текста доступен в карточке проекта.",
        )
        self.refresh()
        self._open_project(project_id)

    def _link_catalog_book(self, book: dict, details: dict, details_dialog: QDialog) -> None:
        """Explicit human choice; do not auto-pick an account or publish."""
        if self._project_store is None:
            return
        accounts = self._project_store.list_accounts()
        if not accounts:
            QMessageBox.information(
                self, "Связь книги", "Сначала добавьте существующий аккаунт во вкладке «Аккаунты + проекты»."
            )
            return
        dlg = QDialog(details_dialog)
        dlg.setWindowTitle("Привязка книги к Rulate")
        dlg.resize(550, 270)
        root = QVBoxLayout(dlg)
        info = QLabel(
            "Программа не регистрирует книгу на сайте. Укажите адрес уже "
            "зарегистрированной книги и аккаунт, которому она принадлежит. "
            "Если проект с таким Rulate ID существует, его главы и переводы будут сохранены.",
            dlg,
        )
        info.setWordWrap(True)
        root.addWidget(info)
        form = QFormLayout()
        remote_url = QLineEdit(str(details.get("rulate_url") or ""), dlg)
        remote_url.setPlaceholderText("https://tl.rulate.ru/book/123")
        form.addRow("Книга Rulate:", remote_url)
        account_box = QComboBox(dlg)
        account_box.addItem("Выберите аккаунт", 0)
        for account in accounts:
            account_box.addItem(str(account.get("login") or account["id"]), int(account["id"]))
        form.addRow("Аккаунт Rulate:", account_box)
        root.addLayout(form)
        verified = QCheckBox(
            "Я проверил, что указанная книга Rulate принадлежит выбранному аккаунту", dlg,
        )
        root.addWidget(verified)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, parent=dlg,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Связать книгу")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        root.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if not verified.isChecked():
            QMessageBox.warning(self, "Связь книги", "Подтвердите принадлежность книги аккаунту")
            return
        try:
            result = activate_catalog_book(
                self._project_store,
                data_dir=self._data_dir,
                catalog=str(book["catalog"]),
                book_id=int(book["china_book_id"]),
                external_china_db=self._external_path or None,
                rulate_url=remote_url.text(),
                account_id=int(account_box.currentData() or 0),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Связь книги", str(exc))
            return
        QMessageBox.information(self, "Связь книги", result.message)
        if str(book.get("catalog") or "") in ("standalone", "external"):
            if QMessageBox.question(
                self, "Источник China Manager",
                "Подключить оглавление этой книги к сборщику Full Cycle App?\n"
                "Внешняя база останется только для чтения.",
            ) == QMessageBox.StandardButton.Yes:
                try:
                    attached = attach_catalog_source(
                        self._project_store, data_dir=self._data_dir,
                        catalog=str(book["catalog"]), book_id=int(book["china_book_id"]),
                        project_id=result.project_id, external_china_db=self._external_path or None,
                    )
                    QMessageBox.information(
                        self, "Источник China Manager",
                        f"Оглавление подключено: {attached.chapter_count} глав",
                    )
                except Exception as exc:
                    QMessageBox.warning(
                        self, "Источник China Manager",
                        f"Проект создан или связан, но подключение оглавления не завершено: {exc}",
                    )
        details_dialog.accept()
        self.refresh()
        self._open_project(result.project_id)
