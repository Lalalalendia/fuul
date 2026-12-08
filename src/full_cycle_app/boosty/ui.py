from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import QDateTime, QTimer, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from .diagnostics import boosty_logs_dir

from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .builder import DEFAULT_POST_CHAR_LIMIT
from .controller import BoostyController
from .service import BoostyPlanningService
from .file_import import BoostyFileImportActions


_STATUS_LABELS = {
    "ready": "готов",
    "uploading": "загрузка",
    "scheduled": "запланирован",
    "published": "опубликован",
    "failed": "ошибка",
    "uncertain": "проверить вручную",
}

_AUTH_STATUS_LABELS = {
    "authorized": "Статус входа: авторизован",
    "auth_required": "Статус входа: требуется вход",
    "new": "Статус входа: требуется вход",
    "failed": "Статус входа: не удалось проверить",
}


class BoostyPlannerWindow(BoostyFileImportActions, QDialog):
    def __init__(self, *, project_store, selected_project_id: int = 0, account_id: int = 0, parent=None):
        super().__init__(parent)
        self.store = project_store
        self._pinned_account_id = int(account_id or 0)
        if self._pinned_account_id and not self.store.get_boosty_account(self._pinned_account_id):
            raise ValueError("Boosty-аккаунт больше не существует")
        self.service = BoostyPlanningService(project_store)
        self.controller = BoostyController(project_store=project_store, parent=self)
        self._account_id = 0
        self._levels: list[dict] = []
        self._projects: list[dict] = []

        self.setWindowTitle("Boosty — планировщик и публикация")
        self.resize(1080, 760)
        self._build_ui()
        if self._pinned_account_id:
            account = self.store.get_boosty_account(self._pinned_account_id)
            self.creator_slug.setText(account["creator_slug"])
            self.creator_slug.setReadOnly(True)
            self.creator_slug.setToolTip("Общий Boosty-аккаунт для книг всех аккаунтов Rulate")
        self._connect_controller()
        self._load_projects(selected_project_id)
        self._ensure_cached_account()
        if not self._levels and not self._pinned_account_id:
            QTimer.singleShot(250, self._auto_sync_levels_if_needed)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        account_box = QGroupBox("Boosty")
        account_layout = QHBoxLayout(account_box)
        account_layout.addWidget(QLabel("Страница:"))
        self.creator_slug = QLineEdit("ranobemen")
        self.creator_slug.setPlaceholderText("ranobemen")
        self.creator_slug.setMaximumWidth(220)
        self.creator_slug.editingFinished.connect(self._on_slug_changed)
        account_layout.addWidget(self.creator_slug)
        self.open_profile_button = QPushButton("Открыть профиль Boosty")
        self.open_profile_button.setToolTip("Открыть отдельный Chrome-профиль Boosty. В этом режиме программа не управляет вкладкой")
        self.open_profile_button.clicked.connect(self._open_profile)
        account_layout.addWidget(self.open_profile_button)
        self.sync_levels_button = QPushButton("Обновить уровни")
        self.sync_levels_button.clicked.connect(self._sync_levels)
        account_layout.addWidget(self.sync_levels_button)
        self.auth_status_label = QLabel(_AUTH_STATUS_LABELS["new"])
        account_layout.addWidget(self.auth_status_label)
        self.account_status = QLabel("Уровни ещё не загружены")
        account_layout.addWidget(self.account_status, 1)
        root.addWidget(account_box)

        settings_box = QGroupBox("Книга и график")
        settings_root = QHBoxLayout(settings_box)
        left = QFormLayout()
        right = QFormLayout()
        settings_root.addLayout(left, 1)
        settings_root.addLayout(right, 1)

        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        left.addRow("Книга:", self.project_combo)
        self.file_import_button = QPushButton("Готовые главы из файла…")
        self.file_import_button.setToolTip("EPUB, TXT, DOCX и другие готовые тексты. Оригинал или интернет-источник не требуются.")
        self.file_import_button.clicked.connect(self._import_ready_file)
        left.addRow("Текст книги:", self.file_import_button)

        self.start_chapter = QSpinBox()
        self.start_chapter.setRange(1, 10_000_000)
        self.start_chapter.setValue(1)
        left.addRow("Начать с главы:", self.start_chapter)

        self.first_part = QSpinBox()
        self.first_part.setRange(1, 1_000_000)
        self.first_part.setValue(1)
        left.addRow("Первая часть Boosty:", self.first_part)

        self.char_limit = QSpinBox()
        self.char_limit.setRange(10_000, 200_000)
        self.char_limit.setSingleStep(1000)
        self.char_limit.setValue(DEFAULT_POST_CHAR_LIMIT)
        self.char_limit.setSuffix(" симв.")
        left.addRow("Лимит поста:", self.char_limit)

        self.access_mode = QComboBox()
        self.access_mode.addItem("Только подписчики", "subscribers")
        self.access_mode.addItem("Открыт для всех", "public")
        self.access_mode.addItem("Подписчики или разовая оплата", "subscribers_or_once")
        self.access_mode.addItem("Только разовая оплата", "once")
        self.access_mode.currentIndexChanged.connect(self._update_level_enabled)
        right.addRow("Кто может смотреть:", self.access_mode)

        self.level_combo = QComboBox()
        right.addRow("Уровень подписки:", self.level_combo)

        self.first_publish_at = QDateTimeEdit()
        self.first_publish_at.setCalendarPopup(True)
        self.first_publish_at.setDisplayFormat("dd.MM.yyyy HH:mm")
        self.first_publish_at.setDateTime(QDateTime.currentDateTime().addDays(1))
        right.addRow("Первая публикация:", self.first_publish_at)

        self.interval_days = QSpinBox()
        self.interval_days.setRange(1, 365)
        self.interval_days.setValue(1)
        self.interval_days.setSuffix(" дн.")
        right.addRow("Интервал:", self.interval_days)
        root.addWidget(settings_box)

        actions = QHBoxLayout()
        self.preview_button = QPushButton("Добавить новые части в очередь")
        self.preview_button.clicked.connect(self._build_preview)
        actions.addWidget(self.preview_button)
        self.form_test_button = QPushButton("Тест первого поста без публикации")
        self.form_test_button.setToolTip("Заполнить первый пост и календарь в Boosty, но не нажимать кнопку публикации")
        self.form_test_button.clicked.connect(self._test_first_post)
        actions.addWidget(self.form_test_button)
        self.upload_button = QPushButton("Загрузить очередь в Boosty")
        self.upload_button.clicked.connect(self._upload_queue)
        actions.addWidget(self.upload_button)
        self.upload_selected_button = QPushButton("Отправить выбранную часть…")
        self.upload_selected_button.clicked.connect(self._upload_selected)
        actions.addWidget(self.upload_selected_button)
        self.stop_button = QPushButton("Остановить")
        self.stop_button.clicked.connect(self.controller.stop)
        self.stop_button.setEnabled(False)
        actions.addWidget(self.stop_button)
        actions.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedWidth(220)
        actions.addWidget(self.progress)
        root.addLayout(actions)

        self.queue_table = QTableWidget(0, 7)
        self.queue_table.setHorizontalHeaderLabels([
            "Часть", "Главы", "Символов", "Дата", "Уровень", "Статус", "Заголовок",
        ])
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.itemSelectionChanged.connect(self._update_selected_button)
        header = self.queue_table.horizontalHeader()
        for col in range(6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.queue_table, 1)

        log_box = QWidget()
        log_layout = QVBoxLayout(log_box)
        log_layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        header.addWidget(QLabel("Журнал:"))
        header.addStretch(1)
        open_log_btn = QPushButton("Открыть файлы журналов")
        open_log_btn.clicked.connect(self._open_logs_folder)
        header.addWidget(open_log_btn)
        log_layout.addLayout(header)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(145)
        log_layout.addWidget(self.log)
        root.addWidget(log_box)
        self._update_level_enabled()

    def _connect_controller(self) -> None:
        self.controller.log.connect(self._append_log)
        self.controller.progress.connect(self.progress.setValue)
        self.controller.busy.connect(self._set_busy)
        self.controller.auth_status_updated.connect(self._on_auth_status_updated)
        self.controller.levels_updated.connect(self._on_levels_updated)
        self.controller.post_updated.connect(lambda _payload: self._refresh_queue())
        self.controller.finished.connect(self._on_controller_finished)
        self.controller.failed.connect(self._on_controller_failed)

    def _load_projects(self, selected_project_id: int = 0) -> None:
        # Publisher is shared: display books from *every* Rulate account.
        self._projects = [dict(row) for row in self.store.list_projects()]
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        selected_index = -1
        for project in self._projects:
            project_id = int(project.get("id") or 0)
            title = str(project.get("title_ru") or f"Проект {project_id}")
            self.project_combo.addItem(title, project_id)
            if project_id == int(selected_project_id or 0):
                selected_index = self.project_combo.count() - 1
        self.project_combo.blockSignals(False)
        if self.project_combo.count() > 0:
            self.project_combo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
            self._on_project_changed()

    def _ensure_cached_account(self) -> None:
        slug = str(self.creator_slug.text() or "").strip().strip("/")
        account = self.store.get_boosty_account_by_slug(slug)
        if not account:
            self._set_auth_status("new")
            return
        self._account_id = int(account.get("id") or 0)
        self._set_auth_status(str(account.get("auth_status") or "new"))
        self._load_levels()

    def _on_slug_changed(self) -> None:
        if self._pinned_account_id:
            return
        slug = str(self.creator_slug.text() or "").strip().strip("/")
        account = self.store.get_boosty_account_by_slug(slug)
        self._account_id = int(account.get("id") or 0) if account else 0
        self._set_auth_status(str(account.get("auth_status") or "new") if account else "new")
        self._levels = []
        self._load_levels()
        if not self._levels:
            self.account_status.setText("Уровни ещё не загружены")

    def _current_project_id(self) -> int:
        return int(self.project_combo.currentData() or 0)

    def _current_level_id(self) -> int | None:
        value = self.level_combo.currentData()
        return int(value) if value not in (None, "") else None

    def _auto_sync_levels_if_needed(self) -> None:
        if self._levels or self.controller.is_running() or not self.isVisible():
            return
        account = self.store.get_boosty_account_by_slug(self.creator_slug.text())
        auth_status = str(account.get("auth_status") or "new").strip().lower() if account else "new"
        if auth_status == "authorized":
            self._append_log("Boosty уже авторизован: считываю уровни подписки")
            self._sync_levels()
            return
        self._append_log(
            "Первый запуск Boosty: открываю отдельный профиль для ручного входа. "
            "Войдите в Boosty, закройте Chrome и затем нажмите 'Обновить уровни'."
        )
        self._open_profile()

    def _open_profile(self) -> None:
        try:
            account = self.controller.ensure_account(self.creator_slug.text())
            self._account_id = int(account.get("id") or 0)
            self._set_auth_status(str(account.get("auth_status") or "new"))
            self._append_log(f"Открываю отдельный профиль Boosty: {account.get('profile_dir') or ''}")
            self.controller.open_profile(self.creator_slug.text())
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _sync_levels(self) -> None:
        try:
            self.controller.sync_levels(self.creator_slug.text())
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _set_auth_status(self, status: str) -> None:
        value = str(status or "new").strip().lower()
        self.auth_status_label.setText(_AUTH_STATUS_LABELS.get(value, "Статус входа: не удалось проверить"))

    def _refresh_auth_status(self) -> None:
        account = self.store.get_boosty_account_by_slug(self.creator_slug.text())
        if not account:
            self._set_auth_status("new")
            return
        self._account_id = int(account.get("id") or 0)
        self._set_auth_status(str(account.get("auth_status") or "new"))

    def _on_auth_status_updated(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        account = self.store.get_boosty_account_by_slug(self.creator_slug.text())
        if not account:
            return
        account_id = int(account.get("id") or 0)
        if int(data.get("account_id") or 0) != account_id:
            return
        self._account_id = account_id
        self._set_auth_status(str(data.get("status") or account.get("auth_status") or "new"))

    def _on_levels_updated(self, levels: object) -> None:
        account = self.store.get_boosty_account_by_slug(self.creator_slug.text())
        self._account_id = int(account.get("id") or 0) if account else 0
        self._set_auth_status(str(account.get("auth_status") or "authorized") if account else "authorized")
        self._levels = [dict(row) for row in (levels or [])]
        self._populate_level_combo()
        self.account_status.setText(f"Уровней подписки: {len(self._levels)}")
        self._append_log("Уровни Boosty сохранены локально")

    def _load_levels(self, preferred_id: int | None = None) -> None:
        if self._account_id <= 0:
            self._levels = []
        else:
            self._levels = self.store.list_boosty_subscription_levels(self._account_id)
        self._populate_level_combo(preferred_id)
        if self._levels:
            self.account_status.setText(f"Уровней подписки: {len(self._levels)}")

    def _populate_level_combo(self, preferred_id: int | None = None) -> None:
        current = preferred_id if preferred_id is not None else self._current_level_id()
        self.level_combo.blockSignals(True)
        self.level_combo.clear()
        selected = -1
        for level in self._levels:
            level_id = int(level.get("id") or 0)
            name = str(level.get("name") or "")
            price = str(level.get("price_text") or "")
            label = f"{name} — {price}" if price else name
            self.level_combo.addItem(label, level_id)
            if current and level_id == current:
                selected = self.level_combo.count() - 1
        if selected >= 0:
            self.level_combo.setCurrentIndex(selected)
        self.level_combo.blockSignals(False)
        self._update_level_enabled()

    def _on_project_changed(self, *_args) -> None:
        project_id = self._current_project_id()
        if project_id <= 0:
            return
        settings = self.store.get_boosty_project_settings(project_id)
        if settings:
            # When opened from the manager, the Boosty profile is shared across
            # Rulate accounts. A per-book legacy setting cannot silently switch it.
            if not self._pinned_account_id:
                account = self.store.get_boosty_account(int(settings.get("account_id") or 0))
                if account:
                    self.creator_slug.setText(str(account.get("creator_slug") or self.creator_slug.text()))
                    self._account_id = int(account.get("id") or 0)
                    self._set_auth_status(str(account.get("auth_status") or "new"))
                    self._load_levels(int(settings.get("subscription_level_id") or 0) or None)
            self.start_chapter.setValue(max(1, int(settings.get("start_chapter_index") or 1)))
            self.first_part.setValue(max(1, int(settings.get("first_part_number") or 1)))
            self.char_limit.setValue(max(10_000, int(settings.get("char_limit") or DEFAULT_POST_CHAR_LIMIT)))
            mode = str(settings.get("access_mode") or "subscribers")
            idx = self.access_mode.findData(mode)
            if idx >= 0:
                self.access_mode.setCurrentIndex(idx)
            self.interval_days.setValue(max(1, int(settings.get("interval_days") or 1)))
            raw_dt = str(settings.get("first_publish_at") or "")
            if raw_dt:
                qdt = QDateTime.fromString(raw_dt[:16], "yyyy-MM-ddTHH:mm")
                if qdt.isValid():
                    self.first_publish_at.setDateTime(qdt)
        # Suggest the next free range/part when a book already has a history.
        # The user can still override these values to fill an older gap.
        existing = self.store.list_boosty_posts(project_id=project_id)
        external = self.store.list_boosty_external_posts(project_id)
        all_parts = existing + external
        if all_parts:
            self.first_part.setValue(max(int(p.get("part_number") or 0) for p in all_parts) + 1)
            self.start_chapter.setValue(max(int(p.get("last_chapter_index") or 0) for p in all_parts) + 1)
            if self.first_publish_at.dateTime() <= QDateTime.currentDateTime().addSecs(120):
                self.first_publish_at.setDateTime(QDateTime.currentDateTime().addDays(1))
        self._refresh_queue()

    def _save_settings(self) -> dict:
        if self._pinned_account_id:
            account = self.store.get_boosty_account(self._pinned_account_id)
            if not account or str(account["creator_slug"]).casefold() != str(self.creator_slug.text()).strip().casefold():
                raise ValueError("Действия с книгой разрешены только через выбранный аккаунт Boosty")
        previous_account_id = self._account_id
        account = self.controller.ensure_account(self.creator_slug.text())
        self._account_id = int(account.get("id") or 0)
        if self._pinned_account_id and self._account_id != self._pinned_account_id:
            raise ValueError("Нельзя переключать Boosty-аккаунт во время подготовки публикации")
        if self._account_id != previous_account_id or not self._levels:
            self._load_levels()
        access_mode = str(self.access_mode.currentData() or "subscribers")
        level_id = self._current_level_id() if access_mode in {"subscribers", "subscribers_or_once"} else None
        if access_mode in {"subscribers", "subscribers_or_once"} and not level_id:
            raise ValueError("Сначала нажмите 'Обновить уровни' и выберите уровень подписки")
        return self.store.save_boosty_project_settings(
            project_id=self._current_project_id(),
            account_id=self._account_id,
            start_chapter_index=self.start_chapter.value(),
            first_part_number=self.first_part.value(),
            subscription_level_id=level_id,
            first_publish_at=self.first_publish_at.dateTime().toPyDateTime(),
            interval_days=self.interval_days.value(),
            char_limit=self.char_limit.value(),
            access_mode=access_mode,
            enabled=True,
        )

    def _build_preview(self) -> None:
        try:
            settings = self._save_settings()
            posts = self.service.preview_project(
                project_id=self._current_project_id(),
                account_id=int(settings["account_id"]),
                start_chapter_index=int(settings["start_chapter_index"]),
                first_part_number=int(settings["first_part_number"]),
                first_publish_at=datetime.fromisoformat(str(settings["first_publish_at"])),
                interval_days=int(settings["interval_days"]),
                subscription_level_id=(int(settings["subscription_level_id"]) if settings.get("subscription_level_id") else None),
                access_mode=str(settings.get("access_mode") or "subscribers"),
                char_limit=int(settings.get("char_limit") or DEFAULT_POST_CHAR_LIMIT),
            )
            saved = self.service.save_preview(project_id=self._current_project_id(), posts=posts)
            self._render_queue(saved)
            if saved:
                self._append_log(
                    f"В реестре: {len(saved)} частей, диапазон {saved[0]['part_number']}–{saved[-1]['part_number']}. Ранее созданные не удаляются"
                )
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — очередь", str(exc))

    def _refresh_queue(self) -> None:
        project_id = self._current_project_id()
        posts = self.store.list_boosty_posts(project_id=project_id) if project_id > 0 else []
        self._render_queue(posts)

    def _render_queue(self, posts: list[dict]) -> None:
        self._queue_post_rows = list(posts)
        self.queue_table.setRowCount(0)
        for post in posts:
            row = self.queue_table.rowCount()
            self.queue_table.insertRow(row)
            values = [
                str(int(post.get("part_number") or 0)),
                f"{int(post.get('first_chapter_index') or 0)}–{int(post.get('last_chapter_index') or 0)}",
                f"{int(post.get('char_count') or 0):,}".replace(",", " "),
                self._format_dt(str(post.get("scheduled_at") or "")),
                str(post.get("subscription_level_name") or "—"),
                _STATUS_LABELS.get(str(post.get("status") or ""), str(post.get("status") or "")),
                str(post.get("title") or ""),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(post.get("id") or 0))
                if col in {0, 1, 2, 5}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.queue_table.setItem(row, col, item)
            error = str(post.get("last_error") or "")
            if error:
                for col in range(self.queue_table.columnCount()):
                    item = self.queue_table.item(row, col)
                    if item is not None:
                        item.setToolTip(error)
        self._update_selected_button()

    @staticmethod
    def _format_dt(value: str) -> str:
        try:
            return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M")
        except Exception:
            return value

    def _test_first_post(self) -> None:
        project_id = self._current_project_id()
        posts = self.store.list_boosty_posts(project_id=project_id, statuses=("ready",))
        if not posts:
            QMessageBox.information(self, "Boosty", "Сначала добавьте новые части в очередь.")
            return
        try:
            self.controller.test_first_post(project_id)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _upload_queue(self) -> None:
        project_id = self._current_project_id()
        posts = self.store.list_boosty_posts(project_id=project_id, statuses=("ready",))
        if not posts:
            QMessageBox.information(self, "Boosty", "Нет готовых постов для загрузки. Сначала добавьте новые части в очередь.")
            return
        first = self._format_dt(str(posts[0].get("scheduled_at") or ""))
        last = self._format_dt(str(posts[-1].get("scheduled_at") or ""))
        answer = QMessageBox.question(
            self,
            "Загрузить в Boosty",
            f"Будет создано постов: {len(posts)}\nГрафик: {first} — {last}\n\n"
            "Программа реально нажмёт 'Опубликовать пост' для каждого элемента очереди. Продолжить?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.upload_project_queue(project_id, retry_failed=False)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _selected_ready_post(self) -> dict | None:
        row = self.queue_table.currentRow()
        if row < 0:
            return None
        item = self.queue_table.item(row, 0)
        post_id = int(item.data(Qt.ItemDataRole.UserRole) or 0) if item is not None else 0
        if post_id <= 0:
            return None
        return next((post for post in getattr(self, "_queue_post_rows", ())
            if post.get("status") == "ready" and int(post.get("id") or 0) == post_id), None)

    def _update_selected_button(self, *_args) -> None:
        if hasattr(self, "upload_selected_button"):
            # Do not issue SQL reads while the queue is actively publishing.
            self.upload_selected_button.setEnabled(
                not self.controller.is_running() and self._selected_ready_post() is not None
            )

    def _upload_selected(self) -> None:
        post = self._selected_ready_post()
        if post is None or self.controller.is_running():
            QMessageBox.information(self, "Boosty", "Выберите готовую часть в таблице.")
            return
        if QMessageBox.question(
            self, "Отправить только эту часть",
            f"Часть {post.get('part_number')}, главы {post.get('first_chapter_index')}–{post.get('last_chapter_index')}\n"
            f"Дата: {post.get('scheduled_at')}\n\nОтправить только выбранную часть?"
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.controller.upload_project_queue(self._current_project_id(), post_id=int(post["id"]))
            self._append_log("Журнал отправки: " + self.controller.journal_path)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))

    def _open_logs_folder(self) -> None:
        directory = boosty_logs_dir(self.store.db_path)
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _update_level_enabled(self, *_args) -> None:
        self.level_combo.setEnabled(str(self.access_mode.currentData() or "") == "subscribers")

    def _append_log(self, message: str) -> None:
        text = str(message or "").strip()
        if text:
            self.log.append(text)

    def _set_busy(self, busy: bool) -> None:
        state = bool(busy)
        for widget in (
            self.creator_slug,
            self.open_profile_button,
            self.sync_levels_button,
            self.project_combo,
            self.file_import_button,
            self.start_chapter,
            self.first_part,
            self.char_limit,
            self.access_mode,
            self.level_combo,
            self.first_publish_at,
            self.interval_days,
            self.preview_button,
            self.form_test_button,
            self.upload_button,
            self.upload_selected_button,
        ):
            widget.setEnabled(not state)
        self.stop_button.setEnabled(state)
        if not state:
            self._update_level_enabled()
            self._update_selected_button()

    def _on_controller_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        self._refresh_auth_status()
        if data.get("mode") == "form_test":
            self._append_log("Тест формы завершён; ни один пост не был опубликован")
        if data.get("mode") == "queue":
            self._append_log(
                f"Готово: загружено {int(data.get('uploaded') or 0)}, ошибок {int(data.get('failed') or 0)}, осталось {int(data.get('remaining') or 0)}"
            )
            self._refresh_queue()
        self.progress.setValue(100 if data.get("mode") == "queue" and not data.get("failed") else self.progress.value())

    def _on_controller_failed(self, message: str) -> None:
        self._refresh_auth_status()
        self._append_log("Ошибка: " + str(message or ""))
        QMessageBox.warning(self, "Boosty", str(message or "Неизвестная ошибка"))

    def closeEvent(self, event) -> None:
        if self.controller.is_running():
            answer = QMessageBox.question(self, "Boosty", "Остановить текущую операцию и закрыть окно?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.controller.shutdown()
        event.accept()


__all__ = ["BoostyPlannerWindow"]
