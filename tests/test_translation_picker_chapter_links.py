from source_contracts import read_feature_source
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"


def test_translation_picker_shows_source_chapter_url_column() -> None:
    # Фиксирует отдельную URL-колонку только в picker-е перевода.
    source = read_feature_source(DIALOGS)
    assert 'TRANSLATE_HEADERS = ["Выбрать", "#", "Глава", "Ссылка", "Источник", "Перевод", "Выкладка"]' in source
    assert 'PUBLISH_HEADERS = ["Выбрать", "#", "Глава", "Источник", "Перевод", "Статус", "Выкладка", "Платно", "Отложка"]' in source
    assert 'entry.get("chapter_url")' in source
    assert 'Двойной клик — открыть главу' in source


def test_translation_picker_opens_chapter_url_through_project_profile_route() -> None:
    # Двойной клик по ссылке должен идти через уже существующий account-profile маршрут карточки.
    source = read_feature_source(DIALOGS)
    assert "url_activated = pyqtSignal(str)" in source
    assert "self.table.doubleClicked.connect(self._open_chapter_url)" in source
    assert "self.url_activated.emit(url)" in source
    assert "dialog.url_activated.connect(lambda url: self.open_project_url_requested.emit(self._project_id, str(url)))" in source


def test_translation_picker_link_click_does_not_toggle_chapter_checkbox() -> None:
    # Обычный клик по URL не должен случайно снимать или ставить выбор главы.
    source = read_feature_source(DIALOGS)
    assert 'index.column() == 0 or (self._action == "translate" and index.column() == 3)' in source
