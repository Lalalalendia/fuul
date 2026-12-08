from __future__ import annotations

import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.rulate.constants import BASE_URL


_ACCOUNT_URL_RE = re.compile(r"(?:^|/)users/(\d+)(?:/|$|[?#])", re.IGNORECASE)


def extract_site_user_id_from_url(value: str) -> int:
    # Извлекает numeric Rulate user id из публичной ссылки аккаунта.
    match = _ACCOUNT_URL_RE.search(str(value or "").strip())
    return int(match.group(1)) if match else 0


class AddRulateAccountDialog(QDialog):
    def __init__(self, parent=None):
        # Добавляет аккаунт без сетевой проверки: ссылка профиля, ник и optional User-Agent.
        super().__init__(parent)
        self.setWindowTitle("➕ Аккаунт Rulate")
        self.setModal(True)
        self.resize(560, 340)
        self._parsed_login = ""
        self._parsed_site_user_id = 0

        layout = QFormLayout(self)
        self.account_url_edit = QLineEdit()
        self.account_url_edit.setPlaceholderText("Например: https://tl.rulate.ru/users/6578")
        layout.addRow("Ссылка на аккаунт:", self.account_url_edit)

        hint = QLabel(
            "ℹ️ Укажите ссылку на профиль и ник Rulate. Прямые HTTP-запросы к Rulate здесь не используются.\n"
            "Пароль не сохраняется — после добавления откроется отдельный Chrome-профиль для ручного входа."
        )
        hint.setWordWrap(True)
        layout.addRow("", hint)

        self.login_edit = QLineEdit()
        self.login_edit.setPlaceholderText("Ник Rulate")
        layout.addRow("Ник:", self.login_edit)

        self.detected_site_user_id_label = QLabel("—")
        self.detected_site_user_id_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addRow("site_user_id:", self.detected_site_user_id_label)

        self.user_agent_edit = QTextEdit()
        self.user_agent_edit.setMaximumHeight(70)
        self.user_agent_edit.setPlaceholderText("User-Agent (опционально)")
        layout.addRow("User-Agent:", self.user_agent_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.account_url_edit.textChanged.connect(self._on_account_url_changed)

    def _on_account_url_changed(self, text: str) -> None:
        # Обновляет разобранный site_user_id и сбрасывает кэш локальной валидации.
        site_user_id = extract_site_user_id_from_url(text)
        self._parsed_site_user_id = int(site_user_id or 0)
        self._parsed_login = ""
        self.detected_site_user_id_label.setText(str(site_user_id) if site_user_id else "—")

    def _resolve_account_data(self) -> tuple[str, int]:
        # Валидирует локально URL/ник. Сеть не используется: авторизация выполняется только через Chrome.
        raw_url = (self.account_url_edit.text() or "").strip()
        site_user_id = extract_site_user_id_from_url(raw_url)
        if not site_user_id:
            raise ValueError("Укажите корректную ссылку вида https://tl.rulate.ru/users/6578")
        login = (self.login_edit.text() or "").strip()
        if not login:
            raise ValueError("Укажите ник Rulate")
        if len(login) > 100:
            raise ValueError("Ник Rulate слишком длинный")
        self._parsed_login = login
        self._parsed_site_user_id = int(site_user_id)
        self.detected_site_user_id_label.setText(str(site_user_id))
        return login, int(site_user_id)

    def accept(self) -> None:
        # Не закрывает диалог, пока локально не валидированы URL профиля и ник.
        try:
            self._resolve_account_data()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Аккаунт Rulate", str(exc))
            return
        super().accept()

    def get_data(self) -> dict:
        # Возвращает account projection для общего ProjectStore без секретов/пароля.
        login = (self._parsed_login or "").strip()
        site_user_id = int(self._parsed_site_user_id or 0)
        if not login or not site_user_id:
            login, site_user_id = self._resolve_account_data()
        return {
            "login": login,
            "site_user_id": site_user_id,
            "user_agent": (self.user_agent_edit.toPlainText() or "").strip(),
            "account_url": f"{BASE_URL}/users/{site_user_id}",
        }



class RulateAccountsWidget(QWidget):
    add_requested = pyqtSignal()
    authorize_requested = pyqtSignal(int)
    books_requested = pyqtSignal(int)
    sync_requested = pyqtSignal(int)
    source_discovery_requested = pyqtSignal(int)
    source_discovery_stop_requested = pyqtSignal()
    source_toc_requested = pyqtSignal(int)
    source_toc_stop_requested = pyqtSignal()
    full_sync_requested = pyqtSignal(int)
    full_sync_stop_requested = pyqtSignal()
    delete_requested = pyqtSignal(int)
    account_selected = pyqtSignal(int)
    open_profile_requested = pyqtSignal(int, str)

    COL_ID = 0
    COL_LOGIN = 1
    COL_PROJECTS = 2
    COL_AUTH = 3

    def __init__(self, parent=None):
        # Строит левую account-панель по модели uploader: выбранный аккаунт определяет список проектов справа.
        super().__init__(parent)
        self._accounts: list[dict] = []
        self._orphan_project_count = 0
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        title = QLabel("Аккаунты Rulate")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)

        actions = QHBoxLayout()
        self.add_button = QPushButton("➕")
        self.add_button.setToolTip("Добавить аккаунт")
        self.authorize_button = QPushButton("🌐")
        self.authorize_button.setToolTip("Авторизовать выбранный аккаунт")
        self.sync_button = QPushButton("🔄")
        self.sync_button.setToolTip("Синхронизировать оглавления и состояния проектов аккаунта с учётом галочек Активные / Завершённые / Архив")
        self.books_button = QPushButton("📚")
        self.books_button.setToolTip("Собрать все книги выбранного аккаунта со страницы статистики")
        self.sources_button = QPushButton("🔗")
        self.sources_button.setToolTip("Собрать ссылки на оригиналы для всех проектов аккаунта")
        self.source_toc_button = QPushButton("📖")
        self.source_toc_button.setToolTip("Собрать оглавления найденных источников для всех проектов аккаунта")
        self.full_sync_button = QPushButton("⚡")
        self.full_sync_button.setToolTip("Полная синхронизация аккаунта: книги → Rulate → источники → Source TOC → статистика")
        self._source_discovery_running = False
        self._source_toc_running = False
        self._full_sync_running = False
        self.delete_button = QPushButton("🗑️")
        self.delete_button.setToolTip("Удалить аккаунт")
        self.add_button.clicked.connect(self.add_requested.emit)
        self.authorize_button.clicked.connect(self._request_authorize)
        self.sync_button.clicked.connect(self._request_sync)
        self.books_button.clicked.connect(self._request_books)
        self.sources_button.clicked.connect(self._request_source_discovery)
        self.source_toc_button.clicked.connect(self._request_source_toc)
        self.full_sync_button.clicked.connect(self._request_full_sync)
        self.delete_button.clicked.connect(self._request_delete)
        for button in (self.add_button, self.authorize_button, self.sync_button, self.books_button, self.sources_button, self.source_toc_button, self.full_sync_button, self.delete_button):
            actions.addWidget(button)
        actions.addStretch(1)
        root.addLayout(actions)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["ID", "Логин", "Проектов", "Статус"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnHidden(self.COL_ID, True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(self._on_item_double_clicked)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_LOGIN, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_PROJECTS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_AUTH, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, 1)
        self._update_actions()

    def selected_account_id(self) -> int:
        # Возвращает account id выбранной строки; 0 означает только legacy-псевдоаккаунт непривязанных проектов.
        row = self.table.currentRow()
        if row < 0:
            return -1
        item = self.table.item(row, self.COL_ID)
        try:
            return int((item.text() if item else "-1") or -1)
        except (TypeError, ValueError):
            return -1

    def set_accounts(self, accounts: list[dict], *, orphan_project_count: int = 0) -> None:
        # Перерисовывает account list, сохраняя выбор и добавляя legacy-группу только при наличии старых orphan projects.
        selected_id = self.selected_account_id()
        self._accounts = [dict(account) for account in accounts]
        self._orphan_project_count = max(0, int(orphan_project_count or 0))
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        selected_row = -1
        for account in self._accounts:
            row = self.table.rowCount()
            self.table.insertRow(row)
            account_id = int(account.get("id") or 0)
            auth_text = {"new": "Не входили", "authorized": "OK", "failed": "Ошибка"}.get(
                str(account.get("auth_status") or "new"), str(account.get("auth_status") or "")
            )
            values = (str(account_id), str(account.get("login") or ""), str(int(account.get("project_count") or 0)), auth_text)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in {self.COL_PROJECTS, self.COL_AUTH}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
            login_item = self.table.item(row, self.COL_LOGIN)
            if login_item is not None:
                login_item.setToolTip(
                    f"Rulate user ID: {int(account.get('site_user_id') or 0)}\n"
                    f"Последний вход: {str(account.get('last_auth') or '—')}\n"
                    "Двойной щелчок по логину открывает профиль Rulate."
                )
            if account_id == selected_id:
                selected_row = row
        if self._orphan_project_count > 0:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, self.COL_ID, QTableWidgetItem("0"))
            orphan = QTableWidgetItem("⚠ Непривязанные")
            orphan.setToolTip("Старые проекты, созданные до введения account hierarchy. Их можно привязать к аккаунту только один раз.")
            self.table.setItem(row, self.COL_LOGIN, orphan)
            self.table.setItem(row, self.COL_PROJECTS, QTableWidgetItem(str(self._orphan_project_count)))
            self.table.setItem(row, self.COL_AUTH, QTableWidgetItem("legacy"))
            if selected_id == 0:
                selected_row = row
        self.table.blockSignals(False)
        if selected_row >= 0:
            self.table.selectRow(selected_row)
        elif self._accounts:
            self.table.selectRow(0)
        elif self._orphan_project_count > 0:
            self.table.selectRow(self.table.rowCount() - 1)
        self._update_actions()
        self.account_selected.emit(self.selected_account_id())

    def select_account(self, account_id: int) -> None:
        # Выделяет указанный реальный аккаунт после добавления/обновления account registry.
        target = int(account_id or 0)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.COL_ID)
            if item and int(item.text() or 0) == target:
                self.table.selectRow(row)
                return

    def set_busy(self, busy: bool) -> None:
        # Блокирует account actions на время ручной Chrome-авторизации.
        is_busy = bool(busy)
        self.add_button.setEnabled(not is_busy)
        self.table.setEnabled(not is_busy)
        if is_busy:
            self.authorize_button.setEnabled(False)
            self.sync_button.setEnabled(False)
            self.books_button.setEnabled(False)
            if not self._source_discovery_running:
                self.sources_button.setEnabled(False)
            if not self._source_toc_running:
                self.source_toc_button.setEnabled(False)
            self.full_sync_button.setEnabled(self._full_sync_running)
            self.delete_button.setEnabled(False)
        else:
            self._update_actions()

    def _selected_account(self) -> dict | None:
        # Возвращает только реальный selected account; legacy id=0 не считается аккаунтом.
        account_id = self.selected_account_id()
        return next((row for row in self._accounts if int(row.get("id") or 0) == account_id), None)

    def _on_selection_changed(self) -> None:
        # Обновляет account actions и сообщает MainWindow, какой account/project container выбран.
        self._update_actions()
        self.account_selected.emit(self.selected_account_id())

    def _update_actions(self) -> None:
        # Во время полного pipeline доступна только его кнопка Stop; отдельные сборщики
        # нельзя запускать параллельно на том же Chrome-профиле/SQLite состоянии.
        enabled = self._selected_account() is not None
        if self._full_sync_running:
            self.authorize_button.setEnabled(False)
            self.sync_button.setEnabled(False)
            self.books_button.setEnabled(False)
            self.sources_button.setEnabled(False)
            self.source_toc_button.setEnabled(False)
            self.full_sync_button.setEnabled(True)
            self.delete_button.setEnabled(False)
            return
        self.authorize_button.setEnabled(enabled)
        self.sync_button.setEnabled(enabled)
        self.books_button.setEnabled(enabled)
        self.sources_button.setEnabled(enabled or self._source_discovery_running)
        self.source_toc_button.setEnabled(enabled or self._source_toc_running)
        self.full_sync_button.setEnabled(enabled)
        self.delete_button.setEnabled(enabled)

    def _request_authorize(self) -> None:
        # Делегирует ручную Chrome-авторизацию выбранного аккаунта MainWindow.
        account_id = self.selected_account_id()
        if account_id > 0:
            self.authorize_requested.emit(account_id)


    def _request_sync(self) -> None:
        # Запускает массовую TOC/status синхронизацию всех проектов выбранного аккаунта.
        account_id = self.selected_account_id()
        if account_id > 0:
            self.sync_requested.emit(account_id)

    def _on_item_double_clicked(self, item: QTableWidgetItem) -> None:
        # Профиль открывается только двойным щелчком по ячейке логина, отдельная кнопка больше не нужна.
        if item is None or int(item.column()) != self.COL_LOGIN:
            return
        self._open_profile()

    def _request_books(self) -> None:
        # Открывает массовый импорт книг только для реального выбранного аккаунта.
        account_id = self.selected_account_id()
        if account_id > 0:
            self.books_requested.emit(account_id)

    def _request_source_discovery(self) -> None:
        # Компактная 🔗 запускает crawler; во время работы превращается в ⏹.
        if self._source_discovery_running:
            self.source_discovery_stop_requested.emit()
            return
        account_id = self.selected_account_id()
        if account_id > 0:
            self.source_discovery_requested.emit(account_id)

    def set_source_discovery_running(self, running: bool) -> None:
        self._source_discovery_running = bool(running)
        self.sources_button.setText("⏹" if self._source_discovery_running else "🔗")
        self.sources_button.setToolTip(
            "Остановить сбор ссылок на оригиналы"
            if self._source_discovery_running
            else "Собрать ссылки на оригиналы для всех проектов аккаунта"
        )
        if self._source_discovery_running:
            self.sources_button.setEnabled(True)
        else:
            self._update_actions()

    def _request_source_toc(self) -> None:
        # Компактная 📖 запускает последовательный сбор TOC найденных web-источников.
        if self._source_toc_running:
            self.source_toc_stop_requested.emit()
            return
        account_id = self.selected_account_id()
        if account_id > 0:
            self.source_toc_requested.emit(account_id)

    def set_source_toc_running(self, running: bool) -> None:
        self._source_toc_running = bool(running)
        self.source_toc_button.setText("⏹" if self._source_toc_running else "📖")
        self.source_toc_button.setToolTip(
            "Остановить сбор оглавлений источников"
            if self._source_toc_running
            else "Собрать оглавления найденных источников для всех проектов аккаунта"
        )
        if self._source_toc_running:
            self.source_toc_button.setEnabled(True)
        else:
            self._update_actions()

    def _request_full_sync(self) -> None:
        if self._full_sync_running:
            self.full_sync_stop_requested.emit()
            return
        account_id = self.selected_account_id()
        if account_id > 0:
            self.full_sync_requested.emit(account_id)

    def set_full_sync_running(self, running: bool) -> None:
        self._full_sync_running = bool(running)
        self.full_sync_button.setText("⏹" if self._full_sync_running else "⚡")
        self.full_sync_button.setToolTip(
            "Остановить полную синхронизацию аккаунта"
            if self._full_sync_running else
            "Полная синхронизация аккаунта: книги → Rulate → источники → Source TOC → статистика"
        )
        self._update_actions()

    def _request_delete(self) -> None:
        # Делегирует удаление выбранного реального аккаунта MainWindow.
        account_id = self.selected_account_id()
        if account_id > 0:
            self.delete_requested.emit(account_id)

    def _open_profile(self) -> None:
        # Публичная страница аккаунта открывается в его собственном shared Chrome-профиле.
        account = self._selected_account()
        if not account:
            return
        account_id = int(account.get("id") or 0)
        if account_id <= 0:
            return
        url = str(account.get("account_url") or "").strip() or f"{BASE_URL}/users/{int(account.get('site_user_id') or 0)}"
        self.open_profile_requested.emit(account_id, url)
