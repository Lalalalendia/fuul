from source_contracts import read_feature_source
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"
KEYS = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "settings.py"
MAIN = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"
PUBLISHER = ROOT / "src" / "full_cycle_app" / "publishing" / "controller.py"


def test_manual_translate_and_publish_use_explicit_chapter_picker() -> None:
    source = read_feature_source(CARD)
    assert "class ChapterActionSelectionDialog(QDialog):" in source
    assert 'action="translate"' in source
    assert 'action="publish"' in source
    assert '"Выбрать диапазон"' in source
    assert '"Выбрать все"' in source
    assert '"Снять всё"' in source
    assert '"Источник", "Перевод", "Выкладка"' in source


def test_project_card_does_not_duplicate_title_or_close_button_inside_body() -> None:
    source = read_feature_source(CARD)
    assert 'self.title_label = QLabel()' not in source
    assert 'self.close_button = QPushButton("Закрыть")' not in source
    assert 'title_row = QHBoxLayout()' not in source
    assert 'self.setWindowTitle(f"Проект #{self._project_id} — {title}")' in source
    assert 'self._project_title = title' in source
    assert "QDialogButtonBox(QDialogButtonBox.StandardButton.Close)" not in source


def test_paid_ads_are_opt_in_by_default_everywhere() -> None:
    card = read_feature_source(CARD)
    main = read_feature_source(MAIN)
    publisher = read_feature_source(PUBLISHER)
    assert 'self.publish_ads_paid_check.setChecked(False)' in card
    assert 'ads_paid = bool(data.get("ads_paid", False))' in main
    assert 'ads_paid=False,' in main
    assert 'ads_paid: bool = False' in publisher


def test_api_key_dialog_uses_dark_theme_and_unavailable_keys_are_red() -> None:
    source = read_feature_source(KEYS)
    assert "background-color: #2d2f33" in source
    assert 'self.setStyleSheet(_API_DIALOG_STYLE)' in source
    assert 'QtGui.QColor("#FF6B6B")' in source
    assert 'QtGui.QColor("#90EE90")' in source
