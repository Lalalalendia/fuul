"""Per-book Boosty management UI. Never guesses that an external post exists."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, QSettings, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from full_cycle_app.projects.ui.table_model import ProjectTableModel
from full_cycle_app.projects.ui.status import _LIFECYCLE_LABELS, _STATUS_LABELS
from .manager import boosty_book_color_kind, canonical_boosty_post_url, compact_chapter_ranges
from .controller import BoostyController
from .diagnostics import boosty_logs_dir
from .txt_export import DEFAULT_TXT_EXPORT_STATUSES
from .txt_export_ui import BoostyTxtExportWorker


class ExistingBoostyPostDialog(QDialog):
    """Manual inventory of posts made outside the app, including historical ones."""

    def __init__(self, *, book_title: str, creator_slug: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Добавить существующий пост Boosty")
        self.resize(620, 310)
        root = QVBoxLayout(self)
        root.addWidget(QLabel(f"Книга: {book_title}"))
        form = QFormLayout()
        self.slug = QLineEdit(creator_slug)
        self.title = QLineEdit()
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://boosty.to/автор/posts/идентификатор")
        self.part = QSpinBox()
        self.part.setRange(1, 1_000_000)
        self.start = QSpinBox()
        self.start.setRange(1, 10_000_000)
        self.end = QSpinBox()
        self.end.setRange(1, 10_000_000)
        self.status = QComboBox()
        self.status.addItem("Опубликован", "published")
        self.status.addItem("Отложен", "scheduled")
        self.confirm = QCheckBox("Я лично проверил(а) этот пост на Boosty и его диапазон глав")
        self.scheduled_at = QLineEdit()
        self.scheduled_at.setPlaceholderText("Необязательно: ГГГГ-ММ-ДД ЧЧ:ММ")
        self.notes = QLineEdit()
        for label, field in (
            ("Автор Boosty:", self.slug), ("Заголовок поста:", self.title),
            ("Ссылка:", self.url), ("№ части:", self.part),
            ("Первая глава:", self.start), ("Последняя глава:", self.end),
            ("Публикация:", self.status), ("Дата на Boosty:", self.scheduled_at),
            ("Комментарий:", self.notes),
        ):
            form.addRow(label, field)
        root.addLayout(form)
        root.addWidget(self.confirm)
        info = QLabel("Без отметки о проверке запись будет считаться неподтверждённой и не закроет пропущенные главы.")
        info.setWordWrap(True)
        root.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)


class LinkPlannedPostDialog(QDialog):
    def __init__(self, *, title: str, initial_url: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Привязать ссылку к части")
        self.resize(570, 175)
        root = QVBoxLayout(self)
        label = QLabel(f"Часть: {title}")
        label.setWordWrap(True)
        root.addWidget(label)
        self.url = QLineEdit(initial_url)
        self.url.setPlaceholderText("https://boosty.to/автор/posts/идентификатор")
        root.addWidget(self.url)
        form = QFormLayout()
        self.state = QComboBox()
        self.state.addItem("Опубликован", "published")
        self.state.addItem("Отложен", "scheduled")
        form.addRow("Состояние на Boosty:", self.state)
        root.addLayout(form)
        self.confirm = QCheckBox("Пост проверен мной на Boosty (заголовок, главы, доступ)")
        root.addWidget(self.confirm)
        root.addWidget(QLabel("Без подтверждения часть останется «требует проверки» и не будет отправлена повторно."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)


class _BoostyReadWorker(QThread):
    """Bounded read-only work on a separate SQLite reader connection."""
    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, store, kind: str, rulate_account_id: int = 0, project_id: int = 0):
        super().__init__()
        self.store = store
        self.kind = kind
        self.rulate_account_id = int(rulate_account_id)
        self.project_id = int(project_id)

    def run(self):
        try:
            if self.kind == "books":
                result = self.store.list_boosty_book_summaries(
                    self.rulate_account_id or None
                )
            else:
                result = self.store.get_boosty_book_detail(self.project_id)
            self.loaded.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class BoostyBookManagerWindow(QDialog):
    """One Boosty publisher, Rulate-account filtering, lazy details and safe publishing."""

    def __init__(self, *, project_store, selected_project_id: int = 0,
                 preferred_rulate_account_id: int = 0, parent=None):
        super().__init__(parent)
        self.store = project_store
        self._selected_project_id = int(selected_project_id or 0)
        self._account_id = 0  # Shared Boosty publishing identity
        self._rulate_account_id = int(preferred_rulate_account_id or 0)  # Optional source filter
        self._book_rows: list[dict] = []
        self._link_rows: list[dict] = []
        self._detail_loaded = False
        self._current_detail: dict = {}
        self._planner_window = None
        self._export_worker = None
        self._workers: list[_BoostyReadWorker] = []
        self._book_request = 0
        self._detail_request = 0
        self._closing = False
        self.controller = BoostyController(project_store=self.store, parent=self)
        self.setWindowTitle("Boosty — книги и публикации")
        self.resize(1320, 790)
        self._build_ui()
        self.controller.busy.connect(self._set_busy)
        self.controller.progress.connect(self.progress.setValue)
        self.controller.post_updated.connect(lambda _result: self.activity_label.setText("Публикация: обновляю статус очереди…"))
        self.controller.log.connect(self._append_activity_log)
        self.controller.failed.connect(self._on_upload_failed)
        self.controller.finished.connect(self._on_upload_finished)
        self._load_accounts(preferred_project_id=self._selected_project_id)
        self._load_rulate_accounts(preferred_project_id=self._selected_project_id)
        QTimer.singleShot(0, self.refresh_books)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Boosty-аккаунт:"))
        self.account_combo = QComboBox()
        self.account_combo.setMinimumWidth(190)
        self.account_combo.currentIndexChanged.connect(self._on_account_changed)
        toolbar.addWidget(self.account_combo)
        add_account = QPushButton("+ Аккаунт")
        add_account.clicked.connect(self.add_account)
        self.add_account_btn = add_account
        toolbar.addWidget(add_account)
        toolbar.addWidget(QLabel("Книги Rulate:"))
        self.rulate_combo = QComboBox()
        self.rulate_combo.setMinimumWidth(200)
        self.rulate_combo.setToolTip("Это только фильтр книг; все аккаунты Rulate публикуются в один Boosty")
        self.rulate_combo.currentIndexChanged.connect(self._on_rulate_account_changed)
        toolbar.addWidget(self.rulate_combo)
        toolbar.addStretch(1)
        exporter = QPushButton("CSV…")
        exporter.clicked.connect(self.export_csv)
        toolbar.addWidget(exporter)
        refresh = QPushButton("Обновить")
        refresh.clicked.connect(self.refresh_books)
        toolbar.addWidget(refresh)
        root.addLayout(toolbar)

        info = QLabel(
            "1. Выберите книгу из нужного Rulate-аккаунта.  2. Подготовьте части.  "
            "3. Проверьте план.  4. Отправьте через общий Boosty."
        )
        info.setWordWrap(True)
        root.addWidget(info)
        self.account_status = QLabel("Загружаю книги…")
        root.addWidget(self.account_status)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        filter_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск книги по названию или ID")
        self.search.textChanged.connect(self._filter_books)
        filter_row.addWidget(self.search, 1)
        self.book_filter = QComboBox()
        self.book_filter.addItem("Все", "all")
        self.book_filter.addItem("В очереди", "queue")
        self.book_filter.addItem("Нужна сверка", "review")
        self.book_filter.addItem("Есть части", "tracked")
        self.book_filter.currentIndexChanged.connect(self._filter_books)
        filter_row.addWidget(self.book_filter)
        left_layout.addLayout(filter_row)
        # One palette across the main project table and the Boosty manager.
        legend_row = QHBoxLayout()
        for state in ("active", "completed", "archive", "translation"):
            label = (_STATUS_LABELS["translation_running"] if state == "translation"
                     else _LIFECYCLE_LABELS[state])
            color = (QColor("#fff4cc") if state == "translation"
                     else ProjectTableModel._LIFECYCLE_COLORS[state])
            legend_label = QLabel(label)
            legend_label.setStyleSheet(
                "background-color: " + color.name()
                + "; color: #202020; border: 1px solid #cccccc;"
                  " border-radius: 3px; padding: 2px 5px;"
            )
            legend_row.addWidget(legend_label)
        legend_row.addStretch(1)
        left_layout.addLayout(legend_row)
        self.books = QTableWidget(0, 5)
        self.books.setHorizontalHeaderLabels(["Название книги", "Глав в книге", "Частей", "Готово", "Проверить"])
        self.books.horizontalHeaderItem(1).setToolTip("Число глав на Rulate — как на главной странице")
        self.books.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.books.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.books.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.books.verticalHeader().setVisible(False)
        h1 = self.books.horizontalHeader()
        h1.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.books.setColumnWidth(0, 340)
        for col in (1, 2, 3, 4):
            h1.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        h1.setStretchLastSection(False)
        self.books.itemSelectionChanged.connect(self._on_book_selected)
        left_layout.addWidget(self.books)
        splitter.addWidget(left)

        right = QWidget()
        detail = QVBoxLayout(right)
        detail.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel("Выберите книгу")
        self.title_label.setWordWrap(True)
        detail.addWidget(self.title_label)
        self.coverage = QLabel("Подробности загружаются только для выбранной книги.")
        self.coverage.setWordWrap(True)
        detail.addWidget(self.coverage)
        primary = QHBoxLayout()
        self.prepare_btn = QPushButton("1. Подготовить следующие части…")
        self.prepare_btn.setMinimumHeight(39)
        self.prepare_btn.clicked.connect(self.prepare_next)
        primary.addWidget(self.prepare_btn)
        self.send_btn = QPushButton("2. Отправить готовые части…")
        self.send_btn.setMinimumHeight(39)
        self.send_btn.clicked.connect(self.send_ready)
        primary.addWidget(self.send_btn)
        detail.addLayout(primary)
        one_row = QHBoxLayout()
        self.send_single_btn = QPushButton("Отправить одну выбранную часть…")
        self.send_single_btn.setToolTip("Выберите готовую часть в таблице ниже. Другие части не затрагиваются.")
        self.send_single_btn.clicked.connect(self.send_selected)
        one_row.addWidget(self.send_single_btn)
        self.test_single_btn = QPushButton("Проверить форму выбранной части")
        self.test_single_btn.setToolTip("Заполнить форму в браузере, но не нажимать «Опубликовать»")
        self.test_single_btn.clicked.connect(self.test_selected)
        one_row.addWidget(self.test_single_btn)
        self.stop_btn = QPushButton("Стоп")
        self.stop_btn.clicked.connect(self.controller.stop)
        one_row.addWidget(self.stop_btn)
        detail.addLayout(one_row)
        export_row = QHBoxLayout()
        self.export_all_txt_btn = QPushButton("Выгрузить все готовые части в TXT…")
        self.export_all_txt_btn.setToolTip(
            "Один TXT на часть плюс файл с заголовками и датами. Только готовые и ошибочные; "
            "никакой публикации или изменения статусов."
        )
        self.export_all_txt_btn.clicked.connect(self.export_all_txt)
        export_row.addWidget(self.export_all_txt_btn)
        self.export_one_txt_btn = QPushButton("TXT выбранной части…")
        self.export_one_txt_btn.setToolTip("Сохранить текст выбранной части, даже если у неё статус ошибки")
        self.export_one_txt_btn.clicked.connect(self.export_selected_txt)
        export_row.addWidget(self.export_one_txt_btn)
        self.link_manual_btn = QPushButton("После ручной публикации: привязать ссылку…")
        self.link_manual_btn.setToolTip(
            "Вставьте ссылку на опубликованную часть и подтвердите проверку, чтобы избежать дублей"
        )
        self.link_manual_btn.clicked.connect(self.link_planned_post)
        export_row.addWidget(self.link_manual_btn)
        detail.addLayout(export_row)
        detail.addWidget(QLabel("Части книги и ссылки на Boosty (двойной щелчок — открыть пост)"))
        self.posts = QTableWidget(0, 7)
        self.posts.setHorizontalHeaderLabels([
            "Часть", "Главы", "Статус", "Дата", "Источник", "Ссылка", "Заголовок",
        ])
        self.posts.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.posts.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.posts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.posts.verticalHeader().setVisible(False)
        h2 = self.posts.horizontalHeader()
        for col in range(5):
            h2.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        h2.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.posts.setColumnWidth(5, 240)
        h2.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.posts.cellDoubleClicked.connect(lambda *_: self.open_selected_link())
        self.posts.itemSelectionChanged.connect(self._update_selected_actions)
        detail.addWidget(self.posts, 1)

        advanced_toggle = QPushButton("Дополнительные действия с постами ▾")
        advanced_toggle.setCheckable(True)
        detail.addWidget(advanced_toggle)
        self.advanced = QGroupBox("Работа со ссылками, датами и ручной сверкой")
        self.advanced.hide()
        advanced_toggle.toggled.connect(self.advanced.setVisible)
        controls = QGridLayout(self.advanced)
        for index, (label, handler, tooltip) in enumerate((
            ("Привязать старый пост…", self.add_existing_post, "Внести созданную ранее публикацию"),
            ("Привязать ссылку…", self.link_planned_post, "Указать ссылку на запланированную часть"),
            ("Подтвердить вручную", self.confirm_external, "Подтвердить проверенный пост"),
            ("Открыть пост", self.open_selected_link, "Открыть ссылку в браузере"),
            ("Изменить дату…", self.reschedule_selected, "Только для неотправленного плана"),
            ("Повторить после проверки", self.manual_retry, "Только после проверки отсутствия поста на Boosty"),
            ("Удалить план", self.delete_ready, "Удалить ещё не отправленную часть"),
            ("Расширенный планировщик…", self.open_planner, "Дополнительные настройки и тест формы"),
        )):
            button = QPushButton(label)
            button.setToolTip(tooltip)
            button.clicked.connect(handler)
            controls.addWidget(button, index // 4, index % 4)
        detail.addWidget(self.advanced)
        self.activity_label = QLabel("Готов к работе. Отправка запускается только отдельной кнопкой.")
        self.activity_label.setWordWrap(True)
        detail.addWidget(self.activity_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        detail.addWidget(self.progress)
        log_header = QHBoxLayout()
        log_header.addWidget(QLabel("Журнал отправки Boosty (без текстов глав и cookies)"))
        log_header.addStretch(1)
        self.open_logs_btn = QPushButton("Открыть папку журналов")
        self.open_logs_btn.clicked.connect(self.open_logs_folder)
        log_header.addWidget(self.open_logs_btn)
        detail.addLayout(log_header)
        self.activity_log = QPlainTextEdit()
        self.activity_log.setReadOnly(True)
        self.activity_log.document().setMaximumBlockCount(400)
        self.activity_log.setMaximumHeight(145)
        detail.addWidget(self.activity_log)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([510, 810])
        self.splitter = splitter
        root.addWidget(splitter, 1)
        self._set_busy(False)
        self.prepare_btn.setEnabled(False)
        self.send_btn.setEnabled(False)
        self._update_selected_actions()
        self._restore_layout()

    def _restore_layout(self) -> None:
        settings = QSettings("FullCycleApp", "BoostyBookManager")
        saved_split = settings.value("splitter")
        if saved_split:
            self.splitter.restoreState(saved_split)
        saved_header = settings.value("books_header_chapter_count")
        if saved_header:
            self.books.horizontalHeader().restoreState(saved_header)

    def _load_accounts(self, preferred_project_id: int = 0, preferred_account_id: int = 0) -> None:
        accounts = self.store.list_boosty_accounts()
        # A Rulate book must never switch the common Boosty publisher.
        desired = int(preferred_account_id or self._account_id)
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in accounts:
            self.account_combo.addItem(account["creator_slug"], int(account["id"]))
        if self.account_combo.count():
            i = self.account_combo.findData(desired)
            self.account_combo.setCurrentIndex(i if i >= 0 else 0)
        self.account_combo.blockSignals(False)
        self._account_id = int(self.account_combo.currentData() or 0)
        if not accounts:
            self.account_status.setText("Нет Boosty-аккаунтов. Нажмите «+ Аккаунт», чтобы создать локальный профиль.")

    def _on_account_changed(self, *_args) -> None:
        aid = int(self.account_combo.currentData() or 0)
        if aid == self._account_id:
            return
        self._account_id = aid
        self.refresh_books()

    def add_account(self) -> None:
        if self.controller.is_running():
            return
        slug, ok = QInputDialog.getText(self, "Новый Boosty-аккаунт", "Имя страницы Boosty (без https://boosty.to/):")
        if not ok or not str(slug).strip():
            return
        from .browser import default_boosty_profile_dir
        try:
            account = self.store.ensure_boosty_account(
                creator_slug=slug, profile_dir=default_boosty_profile_dir(str(slug).strip().strip("/"))
            )
            self._load_accounts(preferred_account_id=int(account["id"]))
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _load_rulate_accounts(self, preferred_project_id: int = 0) -> None:
        """Rulate controls which books are visible, not where they are published."""
        if preferred_project_id:
            project = self.store.get_project(preferred_project_id)
            if project:
                self._rulate_account_id = int(project.get("account_id") or 0)
        self.rulate_combo.blockSignals(True)
        self.rulate_combo.clear()
        self.rulate_combo.addItem("Все аккаунты Rulate", 0)
        for account in self.store.list_accounts():
            self.rulate_combo.addItem(
                f"{account['login']} ({account.get('project_count', 0)} книг)", int(account['id'])
            )
        desired = self.rulate_combo.findData(self._rulate_account_id)
        self.rulate_combo.setCurrentIndex(desired if desired >= 0 else 0)
        self.rulate_combo.blockSignals(False)
        self._rulate_account_id = int(self.rulate_combo.currentData() or 0)

    def _on_rulate_account_changed(self, *_args) -> None:
        aid = int(self.rulate_combo.currentData() or 0)
        if aid != self._rulate_account_id:
            self._rulate_account_id = aid
            self._selected_project_id = 0
            self.refresh_books()

    def _launch_read(self, kind: str, callback, *, project_id: int = 0) -> None:
        worker = _BoostyReadWorker(
            store=self.store, kind=kind, rulate_account_id=self._rulate_account_id, project_id=project_id
        )
        self._workers.append(worker)
        worker.loaded.connect(callback)
        worker.failed.connect(lambda error, k=kind: self._on_load_failure(k, error))
        worker.finished.connect(lambda w=worker: self._on_read_finished(w))
        worker.start()

    def _on_read_finished(self, worker: _BoostyReadWorker) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    def _on_load_failure(self, kind: str, message: str) -> None:
        if self._closing:
            return
        self.account_status.setText(f"Ошибка загрузки {kind}: {message}")
        self.activity_label.setText(f"Ошибка SQLite: {message}")

    def refresh_books(self) -> None:
        if self._closing:
            return
        self._book_request += 1
        token, account = self._book_request, self._account_id
        self._book_rows = []
        self.books.blockSignals(True)
        self.books.setRowCount(0)
        self.books.blockSignals(False)
        self._clear_details("Выберите книгу после загрузки списка")
        source_filter = self._rulate_account_id
        self.account_status.setText("Загружаю книги Rulate (без чтения текстов глав)…")
        self._launch_read(
            "books", lambda rows, token=token, aid=account, rid=source_filter:
            self._on_books_loaded(token, aid, rid, rows)
        )

    def _on_books_loaded(self, token: int, account_id: int, rulate_id: int, rows: list[dict]) -> None:
        if (self._closing or token != self._book_request or account_id != self._account_id
                or rulate_id != self._rulate_account_id):
            return
        self._book_rows = list(rows)
        self.books.blockSignals(True)
        self.books.setRowCount(len(rows))
        selected_row = -1
        for i, book in enumerate(rows):
            values = [book["title"], int(book.get("rulate_chapter_count") or 0), book["post_total"],
                      book["ready_parts"], book["review_parts"]]
            color_kind = boosty_book_color_kind(book)
            row_color = (
                QColor("#fff4cc") if color_kind == "translation"
                else ProjectTableModel._LIFECYCLE_COLORS.get(color_kind)
            )
            lifecycle = str(book.get("lifecycle_status") or "active").strip().lower()
            status_tooltip = _LIFECYCLE_LABELS.get(lifecycle, lifecycle)
            if color_kind == "translation":
                technical_status = str(book.get("status") or "translation_running")
                status_tooltip += " / " + _STATUS_LABELS.get(technical_status, technical_status)
            tooltip = str(book["title"]) + "\n" + status_tooltip
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(book["project_id"]))
                if row_color is not None:
                    item.setBackground(QBrush(row_color))
                item.setToolTip(tooltip)
                self.books.setItem(i, col, item)
            if int(book["project_id"]) == self._selected_project_id:
                selected_row = i
        self.books.blockSignals(False)
        self.account_status.setText(
            f"Книг: {len(rows)} · Boosty: {self.account_combo.currentText() or 'не настроен'}. "
            "Главы — из общей карточки книги; подробности загружаются по выбору."
        )
        # Do not briefly open the first book when a different selected book is
        # about to be restored; that caused redundant large chapter queries.
        self._filter_books(select_first=False)
        if selected_row >= 0 and not self.books.isRowHidden(selected_row):
            self.books.selectRow(selected_row)
        else:
            self._select_first_visible_book()

    def _select_first_visible_book(self) -> None:
        for row in range(self.books.rowCount()):
            if not self.books.isRowHidden(row):
                self.books.selectRow(row)
                return
        self._clear_details("По текущему фильтру книг нет")

    def _filter_books(self, *_args, select_first: bool = True) -> None:
        needle = str(self.search.text() or "").strip().casefold()
        mode = str(self.book_filter.currentData() or "all")
        for row, book in enumerate(self._book_rows):
            visible = (not needle or needle in f"{book['title']} {book['rulate_book_id']}".casefold()) and (
                mode == "all" or
                (mode == "queue" and book["ready_parts"] > 0) or
                (mode == "review" and book["review_parts"] > 0) or
                (mode == "tracked" and book["post_total"] > 0)
            )
            self.books.setRowHidden(row, not visible)
        current = self.books.currentRow()
        if select_first and (current < 0 or self.books.isRowHidden(current)):
            self.books.clearSelection()
            self._select_first_visible_book()

    def _on_book_selected(self) -> None:
        items = self.books.selectedItems()
        if not items:
            return
        item = self.books.item(items[0].row(), 0)
        if item is None:
            return
        pid = int(item.data(Qt.ItemDataRole.UserRole) or 0)
        if pid == self._selected_project_id and self._detail_loaded:
            return
        self._selected_project_id = pid
        self.refresh_details()

    def _clear_details(self, message: str) -> None:
        self._detail_request += 1
        self._detail_loaded = False
        self._current_detail = {}
        self._link_rows = []
        self.title_label.setText(message)
        self.coverage.setText("")
        self.posts.setRowCount(0)
        self.prepare_btn.setEnabled(False)
        self.send_btn.setEnabled(False)

    def refresh_details(self) -> None:
        pid, aid = int(self._selected_project_id), self._account_id
        book = next((r for r in self._book_rows if int(r["project_id"]) == pid), None)
        if pid <= 0 or not book:
            self._clear_details("Выберите книгу")
            return
        self._detail_request += 1
        token = self._detail_request
        self._detail_loaded = False
        self._current_detail = {}
        self._link_rows = []
        self.posts.setRowCount(0)
        self.title_label.setText(f"{book['title']} · Rulate #{book['rulate_book_id']} · {book['rulate_account']}")
        self.coverage.setText("Читаю сведения о главах выбранной книги…")
        self.prepare_btn.setEnabled(False)
        self.send_btn.setEnabled(False)
        self._update_selected_actions()
        self._launch_read(
            "details", lambda detail, token=token, aid=aid, pid=pid: self._on_details_loaded(token, aid, pid, detail),
            project_id=pid,
        )

    def _on_details_loaded(self, token: int, aid: int, pid: int, detail: dict) -> None:
        if self._closing or token != self._detail_request or aid != self._account_id or pid != self._selected_project_id:
            return
        self._current_detail = detail
        self._detail_loaded = True
        self.coverage.setText(
            f"Готовых глав: {len(detail['ready'])}  ·  Опубликовано: {len(detail['published'])}  ·  "
            f"Отложено: {len(detail['scheduled'])}  ·  В очереди: {len(detail['queued'])}  ·  "
            f"Проверить: {len(detail['needs_review'])}\n"
            f"Ещё не включены в план: {compact_chapter_ranges(detail['not_planned'])}"
        )
        self._link_rows = []
        self.posts.setRowCount(0)
        for row in detail["post_rows"]:
            status = str(row.get("status") or "")
            method = str(row.get("confirmation_method") or "")
            valid = False
            try:
                canonical_boosty_post_url(str(row.get("remote_url") or ""))
                valid = True
            except ValueError:
                pass
            if status in {"published", "scheduled"}:
                state = ("Опубликовано" if status == "published" else "Отложено") if valid and method else "Старый статус — проверить"
            else:
                state = {"ready": "Готов", "failed": "Ошибка", "uploading": "Отправляется", "uncertain": "Неизвестно — проверить"}.get(status, status)
            self._append_row(
                {"kind": "local", "id": row["id"], "url": row.get("remote_url") or "", "title": row.get("title") or "", "status": status},
                [row.get("part_number"), f"{row.get('first_chapter_index')}–{row.get('last_chapter_index')}",
                 state, row.get("scheduled_at") or "", "Программа" + (" / вручную" if method == "manual" else ""),
                 row.get("remote_url") or "—", row.get("title") or ""], row.get("last_error") or "",
            )
        for row in detail["external_rows"]:
            state = "Подтверждено вручную" if row["confirmation_status"] == "confirmed" else "Ссылка — не проверено"
            if row["publication_state"] == "scheduled":
                state += " (отложен)"
            self._append_row(
                {"kind": "external", "id": row["id"], "url": row["remote_url"], "title": row["title"]},
                [row["part_number"], f"{row['first_chapter_index']}–{row['last_chapter_index']}",
                 state, row.get("scheduled_at") or "—", "Внешний", row["remote_url"], row["title"]], row.get("notes") or "",
            )
        busy = self.controller.is_running()
        self.prepare_btn.setEnabled(bool(detail["not_planned"]) and not busy and self._account_id > 0)
        self.send_btn.setEnabled(any(
            row.get("status") == "ready" and int(row.get("account_id") or 0) == self._account_id
            for row in detail["post_rows"]
        ) and not busy and self._account_id > 0)
        self._update_selected_actions()

    def prepare_next(self) -> None:
        if not self._detail_loaded or self.controller.is_running() or self._export_worker is not None:
            return
        book = next((r for r in self._book_rows if int(r["project_id"]) == self._selected_project_id), None)
        account = self.store.get_boosty_account(self._account_id)
        if not book or not account:
            return
        from .quick_ui import BoostyQuickPublishDialog
        try:
            dialog = BoostyQuickPublishDialog(
                project_store=self.store, book=book, account=account,
                detail=self._current_detail, parent=self,
            )
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — подготовка частей", str(exc))

    def send_ready(self) -> None:
        if not self._detail_loaded or self.controller.is_running() or self._export_worker is not None:
            return
        posts = [p for p in self._current_detail.get("post_rows", ())
                 if p.get("status") == "ready" and int(p.get("account_id") or 0) == self._account_id]
        if not posts:
            QMessageBox.information(self, "Boosty", "В выбранной книге нет готовых частей. Сначала подготовьте план.")
            return
        answer = QMessageBox.question(
            self, "Отправка в Boosty",
            f"Аккаунт: {self.account_combo.currentText()}\nКнига: {self.title_label.text()}\n"
            f"Отправить {len(posts)} готовых частей в Boosty?\n"
            "Это отправит посты НА САЙТ и установит их отложенные даты. "
            "В случае ошибки неопределённые отправки не будут автоматически повторены.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.upload_project_queue(self._selected_project_id, account_id=self._account_id)
            self._append_activity_log("Пакетная отправка. Журнал: " + self.controller.journal_path)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — отправка", str(exc))

    def _set_busy(self, busy: bool) -> None:
        if not hasattr(self, "account_combo"):
            return
        self.account_combo.setEnabled(not busy)
        self.rulate_combo.setEnabled(not busy)
        self.add_account_btn.setEnabled(not busy)
        self.books.setEnabled(not busy)
        self.prepare_btn.setEnabled(not busy and self._account_id > 0 and self._detail_loaded
                                    and bool(self._current_detail.get("not_planned")))
        self.send_btn.setEnabled(not busy and self._account_id > 0 and self._detail_loaded and any(
            row.get("status") == "ready" and int(row.get("account_id") or 0) == self._account_id
            for row in self._current_detail.get("post_rows", ())
        ))
        self.stop_btn.setEnabled(busy)
        self._update_selected_actions()
        if busy:
            self._append_activity_log("Операция Boosty выполняется. В журнале ниже отображаются её этапы.")

    def _on_upload_failed(self, message: str) -> None:
        self._append_activity_log("Ошибка публикации: " + str(message))
        QMessageBox.warning(self, "Boosty — публикация", str(message))
        self.refresh_books()

    def _on_upload_finished(self, result) -> None:
        self._append_activity_log("Операция завершена. Проверяю обновлённый локальный реестр.")
        self.refresh_books()

    def _append_row(self, row_info: dict, values: list, tooltip: str) -> None:
        row = self.posts.rowCount()
        self.posts.insertRow(row)
        self._link_rows.append(row_info)
        for col, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            if tooltip:
                item.setToolTip(str(tooltip))
            self.posts.setItem(row, col, item)

    def _selected_entry(self) -> dict | None:
        row = self.posts.currentRow()
        return self._link_rows[row] if 0 <= row < len(self._link_rows) else None

    def _selected_ready_post(self) -> dict | None:
        entry = self._selected_entry()
        if not entry or entry.get("kind") != "local" or entry.get("status") != "ready":
            return None
        return next((post for post in self._current_detail.get("post_rows", ())
                     if int(post.get("id") or 0) == int(entry.get("id") or 0)
                     and post.get("status") == "ready"
                     and int(post.get("account_id") or 0) == self._account_id), None)

    def _update_selected_actions(self, *_args) -> None:
        idle = not self.controller.is_running() and self._export_worker is None
        available = (idle and self._detail_loaded
                     and self._selected_project_id > 0 and self._account_id > 0
                     and self._selected_ready_post() is not None)
        if hasattr(self, "send_single_btn"):
            self.send_single_btn.setEnabled(available)
        if hasattr(self, "test_single_btn"):
            self.test_single_btn.setEnabled(available)
        if hasattr(self, "export_one_txt_btn"):
            selected = self._selected_entry()
            self.export_one_txt_btn.setEnabled(
                idle and self._detail_loaded and self._account_id > 0
                and bool(selected and selected.get("kind") == "local")
            )
        if hasattr(self, "export_all_txt_btn"):
            self.export_all_txt_btn.setEnabled(
                idle and self._detail_loaded and bool(self._exportable_headers())
            )
        if hasattr(self, "link_manual_btn"):
            selected = self._selected_entry()
            self.link_manual_btn.setEnabled(
                idle and self._detail_loaded and bool(
                    selected and selected.get("kind") == "local"
                    and selected.get("status") in {"ready", "failed", "uncertain"}
                )
            )

    def _exportable_headers(self) -> list[dict]:
        return [
            post for post in self._current_detail.get("post_rows", ())
            if int(post.get("account_id") or 0) == self._account_id
            and str(post.get("status") or "") in DEFAULT_TXT_EXPORT_STATUSES
        ]

    def _export_book(self) -> dict | None:
        return next(
            (book for book in self._book_rows if int(book["project_id"]) == self._selected_project_id),
            None,
        )

    def export_all_txt(self) -> None:
        if not self._detail_loaded or self.controller.is_running() or self._export_worker is not None:
            return
        headers = self._exportable_headers()
        if not headers:
            QMessageBox.information(self, "Boosty — TXT", "Нет готовых или ошибочных частей для выгрузки.")
            return
        other = [
            row for row in self._current_detail.get("post_rows", ())
            if int(row.get("account_id") or 0) == self._account_id
            and str(row.get("status") or "") == "uncertain"
        ]
        if other and QMessageBox.question(
            self, "Дополнительно выгрузить неопределённые части?",
            f"Ещё {len(other)} частей имеют статус «Требует проверки»: "
            "они могли уже попасть на Boosty.\nВключить их в офлайн-выгрузку TXT? "
            "Перед ручной публикацией проверьте сайт, чтобы не создать дубли.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            headers.extend(other)
        self._start_txt_export([int(row["id"]) for row in headers])

    def export_selected_txt(self) -> None:
        if self.controller.is_running() or self._export_worker is not None:
            return
        entry = self._selected_entry()
        if not entry or entry.get("kind") != "local":
            QMessageBox.information(self, "Boosty — TXT", "Выберите часть из локального плана.")
            return
        self._start_txt_export([int(entry["id"])])

    def _start_txt_export(self, ids: list[int]) -> None:
        book = self._export_book()
        if not book or not self._account_id or not ids:
            return
        destination = QFileDialog.getExistingDirectory(
            self, "Куда выгрузить части Boosty в TXT?", str(Path.home())
        )
        if not destination:
            return
        self._export_worker = BoostyTxtExportWorker(
            destination=destination, store=self.store, post_ids=ids,
            book_title=book["title"], rulate_book_id=book.get("rulate_book_id"),
            creator_slug=self._creator_slug(), project_id=self._selected_project_id,
            account_id=self._account_id, parent=self,
        )
        worker = self._export_worker
        worker.progressed.connect(
            lambda completed, total: self.progress.setValue(int(completed * 100 / max(1, total)))
        )
        worker.exported.connect(self._on_txt_exported)
        worker.failed.connect(self._on_txt_export_failed)
        worker.finished.connect(self._on_txt_export_worker_finished)
        self.account_combo.setEnabled(False)
        self.rulate_combo.setEnabled(False)
        self.books.setEnabled(False)
        self.prepare_btn.setEnabled(False)
        self.send_btn.setEnabled(False)
        self._update_selected_actions()
        self._append_activity_log(f"TXT: сохраняю {len(ids)} частей локально, без обращения к Boosty…")
        worker.start()

    def _on_txt_exported(self, result) -> None:
        if self._closing:
            return
        self._append_activity_log(
            f"TXT: выгружено {result.part_count} частей, {result.char_count} символов. "
            f"Папка: {result.directory}"
        )
        QMessageBox.information(
            self, "TXT-файлы готовы",
            f"Готово: {result.part_count} частей.\n"
            "Один TXT на часть, отдельный файл с заголовками и датами.\n"
            "Публикаций на Boosty не было, статусы не изменились.\n\n"
            f"Папка: {result.directory}",
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.directory)))

    def _on_txt_export_failed(self, message: str) -> None:
        if self._closing:
            return
        self._append_activity_log("TXT: ошибка выгрузки: " + str(message))
        QMessageBox.warning(self, "Boosty — TXT", str(message))

    def _on_txt_export_worker_finished(self) -> None:
        worker = self._export_worker
        self._export_worker = None
        if worker is not None:
            worker.deleteLater()
        if not self._closing:
            self._set_busy(self.controller.is_running())

    def _append_activity_log(self, message: str) -> None:
        value = str(message or "").strip()
        if not value:
            return
        self.activity_label.setText(value)
        self.activity_log.appendPlainText(f"[{datetime.now():%H:%M:%S}] {value}")

    def open_logs_folder(self) -> None:
        directory = boosty_logs_dir(self.store.db_path)
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def send_selected(self) -> None:
        post = self._selected_ready_post()
        if post is None or self.controller.is_running() or self._export_worker is not None:
            QMessageBox.information(self, "Boosty", "Выберите готовую часть в таблице публикаций.")
            return
        if QMessageBox.question(
            self, "Отправить одну часть",
            f"Аккаунт: {self.account_combo.currentText()}\n"
            f"Часть {post.get('part_number')}: главы {post.get('first_chapter_index')}–{post.get('last_chapter_index')}\n"
            f"Отложенная дата: {post.get('scheduled_at')}\n\n"
            "Будет отправлена ТОЛЬКО эта часть. Продолжить?",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.upload_project_queue(self._selected_project_id,
                account_id=self._account_id, post_id=int(post["id"]))
            self._append_activity_log("Отправка одной части. Журнал: " + self.controller.journal_path)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — одна часть", str(exc))

    def test_selected(self) -> None:
        post = self._selected_ready_post()
        if post is None or self.controller.is_running() or self._export_worker is not None:
            return
        try:
            self.controller.test_first_post(self._selected_project_id, post_id=int(post["id"]),
                                            account_id=self._account_id)
            self._append_activity_log("Тест формы без публикации. Журнал: " + self.controller.journal_path)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — тест формы", str(exc))

    def _creator_slug(self) -> str:
        account = self.store.get_boosty_account(self._account_id)
        return str(account.get("creator_slug") or "") if account else ""

    def add_existing_post(self) -> None:
        book = next((x for x in self._book_rows if x["project_id"] == self._selected_project_id), None)
        if not book:
            return
        dialog = ExistingBoostyPostDialog(book_title=book["title"], creator_slug=self._creator_slug(), parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.store.record_boosty_external_post(
                project_id=self._selected_project_id, creator_slug=dialog.slug.text(),
                title=dialog.title.text(), remote_url=dialog.url.text(), part_number=dialog.part.value(),
                first_chapter_index=dialog.start.value(), last_chapter_index=dialog.end.value(),
                publication_state=str(dialog.status.currentData()),
                confirmation_status="confirmed" if dialog.confirm.isChecked() else "linked",
                notes=dialog.notes.text(), scheduled_at=dialog.scheduled_at.text(),
            )
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — существующий пост", str(exc))

    def link_planned_post(self) -> None:
        row = self._selected_entry()
        if not row or row["kind"] != "local":
            QMessageBox.information(self, "Boosty", "Выберите часть, созданную в локальном планировщике.")
            return
        dialog = LinkPlannedPostDialog(title=row["title"], initial_url=row["url"], parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.confirm.isChecked():
            answer = QMessageBox.question(self, "Ручное подтверждение",
                "Вы действительно открывали этот пост на Boosty и проверили его содержимое, доступ и дату?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            planned = self.store.get_boosty_post(int(row["id"]))
            account = self.store.get_boosty_account(int(planned.get("account_id") or 0)) if planned else None
            creator_slug = str(account.get("creator_slug") or "") if account else self._creator_slug()
            self.store.link_boosty_planned_post(
                int(row["id"]), remote_url=dialog.url.text(), creator_slug=creator_slug,
                manually_confirmed=dialog.confirm.isChecked(),
                publication_state=str(dialog.state.currentData()),
            )
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def confirm_external(self) -> None:
        row = self._selected_entry()
        if not row or row["kind"] != "external":
            QMessageBox.information(self, "Boosty", "Выберите вручную добавленный пост.")
            return
        answer = QMessageBox.question(self, "Подтвердить пост",
            "Вы проверили этот пост и соответствующие главы непосредственно на Boosty? ")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.confirm_boosty_external_post(int(row["id"]))
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def open_selected_link(self) -> None:
        row = self._selected_entry()
        if not row or not row.get("url"):
            QMessageBox.information(self, "Boosty", "У этой записи пока нет ссылки.")
            return
        try:
            url = canonical_boosty_post_url(row["url"])
            QDesktopServices.openUrl(QUrl(url))
        except ValueError as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def reschedule_selected(self) -> None:
        row = self._selected_entry()
        if not row or row["kind"] != "local":
            return
        current = self.store.get_boosty_post(int(row["id"]))
        if not current:
            return
        value, ok = QInputDialog.getText(
            self, "Дата публикации", "Новая дата (ГГГГ-ММ-ДД ЧЧ:ММ):",
            text=str(current.get("scheduled_at") or "").replace("T", " ")[:16],
        )
        if not ok:
            return
        try:
            value = str(value).strip().replace(" ", "T", 1)
            self.store.reschedule_boosty_unpublished_post(int(row["id"]), datetime.fromisoformat(value))
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def manual_retry(self) -> None:
        row = self._selected_entry()
        if not row or row["kind"] != "local" or row.get("status") not in {"uncertain", "failed"}:
            QMessageBox.information(self, "Boosty", "Выберите ошибочную или неопределённую часть.")
            return
        answer = QMessageBox.question(
            self, "Безопасный повтор",
            "Вы проверили на Boosty, что пост с этим текстом НЕ создан и НЕ отложен? "
            "Если он существует, вместо повтора привяжите ссылку. Продолжить?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.retry_boosty_post_after_review(int(row["id"]))
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def delete_ready(self) -> None:
        row = self._selected_entry()
        if not row or row["kind"] != "local":
            return
        if QMessageBox.question(self, "Удаление плана",
            "Удалить эту неотправленную часть? Опубликованные посты не удаляются.") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete_boosty_ready_post(int(row["id"]))
            self.refresh_books()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def shutdown(self) -> None:
        self._closing = True
        if self._export_worker is not None and self._export_worker.isRunning():
            self._export_worker.wait()
        self.controller.shutdown()
        planner = self._planner_window
        if planner is not None:
            planner.controller.shutdown()
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait()

    def closeEvent(self, event) -> None:
        settings = QSettings("FullCycleApp", "BoostyBookManager")
        settings.setValue("splitter", self.splitter.saveState())
        settings.setValue("books_header_chapter_count", self.books.horizontalHeader().saveState())
        self.shutdown()
        super().closeEvent(event)

    def export_csv(self) -> None:
        from .export import export_boosty_ledger_csv
        path, _filter = QFileDialog.getSaveFileName(
            self, "Экспорт реестра Boosty", "boosty_books.csv", "CSV (*.csv)",
        )
        if not path:
            return
        try:
            total = export_boosty_ledger_csv(
                self.store, path, rulate_account_id=self._rulate_account_id or None
            )
            QMessageBox.information(self, "Boosty", f"Сохранено {total} строк. Это локальный реестр, не выгрузка с сервера Boosty.")
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", "Ошибка экспорта: " + str(exc))

    def open_planner(self) -> None:
        if self._selected_project_id <= 0 or self._account_id <= 0 or self.controller.is_running():
            return
        from .ui import BoostyPlannerWindow
        dialog = BoostyPlannerWindow(
            project_store=self.store, selected_project_id=self._selected_project_id,
            account_id=self._account_id, parent=self,
        )
        self._planner_window = dialog
        dialog.exec()
        self._planner_window = None
        self.refresh_books()


__all__ = ["BoostyBookManagerWindow"]
