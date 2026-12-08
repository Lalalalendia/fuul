from source_contracts import read_feature_source
from pathlib import Path


MAIN = Path("src/full_cycle_app/ui/main_window/window.py")
CARD = Path("src/full_cycle_app/projects/ui/dialogs.py")
ACCOUNTS = Path("src/full_cycle_app/accounts/ui/rulate.py")


def test_main_window_uses_uploader_style_account_to_projects_hierarchy() -> None:
    # Защищает account hierarchy: выбранный аккаунт слева является контейнером проектов справа.
    text = read_feature_source(MAIN)
    assert 'self.main_tabs.addTab(accounts_tab, "Аккаунты + проекты")' in text
    assert 'splitter = QSplitter(Qt.Orientation.Horizontal)' in text
    assert 'self.accounts_widget.account_selected.connect(self._on_account_selected)' in text
    assert 'self._request_account_projects_load(account_id)' in text
    assert 'AccountProjectsLoadThread(self._project_store, account_id, generation, self)' in text
    assert 'HEADERS = ("ID", "Книга", "Обложка", "Глав", "ID на Rulate", "Источник", "Переведено", "Запас", "Готовность", "Закладки")' in text
    assert 'self.projects_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)' in text
    assert 'self.delete_selected_projects_button = QPushButton("🗑 Удалить")' in text
    assert 'Qt.ItemDataRole.BackgroundRole' in text
    assert '"active": QColor("#e9f7ea")' in text
    assert '"completed": QColor("#e8f1fb")' in text
    assert '"archive": QColor("#eeeeee")' in text
    assert 'COL_LIFECYCLE' not in text
    assert 'COL_CHECK' not in text
    assert 'select_all_projects_button' not in text
    assert 'self.projects_table = QTableView()' in text
    assert '"Этап", "Статус операции"' not in text
    assert 'project_account_filter' not in text
    assert '_assign_project_account' not in text


def test_project_card_has_explicit_selected_or_whole_book_publish_controls() -> None:
    # Проверяет требование: из карточки можно выложить exact selection или всю книгу и остановить uploader.
    text = read_feature_source(CARD)
    assert 'self.publish_mode_combo.addItem("Выбранные главы", "selected")' in text
    assert 'self.publish_mode_combo.addItem("Вся книга", "book")' in text
    assert 'QPushButton("🚀 Выложить")' in text
    assert 'QPushButton("⏹ Стоп выкладки")' in text
    assert 'QCheckBox("Отложенная")' in text
    assert 'QCheckBox("На подписку")' in text
    assert '"Выкладка", "URL"' in text
    assert "publish_requested = pyqtSignal(object)" in text


def test_account_dialog_uses_local_identity_and_manual_chrome_login_model() -> None:
    # Защищает account contract: добавление не ходит в Rulate по HTTP, пароль не хранится, Chrome login отдельный.
    text = read_feature_source(ACCOUNTS)
    assert "self.login_edit = QLineEdit()" in text
    assert "self.login_edit.text()" in text
    assert "urllib.request" not in text
    assert "urlopen(" not in text
    assert 'https://tl.rulate.ru/users/6578' in text
    assert "Пароль не сохраняется" in text
    assert '"site_user_id": site_user_id' in text
    assert '"user_agent":' in text


def test_project_card_shows_account_owner_read_only() -> None:
    # Запрещает возврат произвольного project→account переключателя в карточку проекта.
    text = read_feature_source(CARD)
    assert 'info.addRow("Аккаунт Rulate:", self.account_label)' in text
    assert 'self.account_combo' not in text
    assert 'account_changed = pyqtSignal' not in text
    assert 'account_id = int(self._account_id or 0)' in text
