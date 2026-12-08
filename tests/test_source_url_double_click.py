from source_contracts import read_feature_source
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROJECT_DIALOGS = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"
MAIN_WINDOW = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"


def test_source_row_double_click_opens_selected_source_url() -> None:
    # Защищает открытие URL источника двойным кликом по любой ячейке строки.
    text = read_feature_source(PROJECT_DIALOGS)
    method = text.split("def _on_source_double_clicked", 1)[1].split("def _on_source_selection_changed", 1)[0]
    assert "self._open_selected_source()" in method
    assert "index.column()" not in method


def test_project_card_routes_source_url_to_project_browser_profile() -> None:
    # Проверяет подключение source URL к существующему браузерному обработчику проекта.
    text = read_feature_source(MAIN_WINDOW)
    method = text.split("def _open_project_card", 1)[1].split("def _add_source_for_project", 1)[0]
    assert "dialog.open_project_url_requested.connect(self._open_project_rulate_in_account_profile)" in method
