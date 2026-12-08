from source_contracts import read_feature_source
from pathlib import Path


MAIN = Path("src/full_cycle_app/ui/main_window/window.py")
CARD = Path("src/full_cycle_app/projects/ui/dialogs.py")


def test_project_card_has_compact_rulate_copy_button() -> None:
    text = read_feature_source(CARD)
    card = text.split("class ProjectCardDialog", 1)[1]
    assert 'QPushButton("📋")' in card
    assert 'setToolTip("Копировать ссылку Rulate")' in card
    assert "QApplication.clipboard().setText(url)" in card
    assert 'info.addRow("Rulate:", rulate_url_widget)' in card


def test_project_list_uses_multi_category_filters() -> None:
    text = read_feature_source(MAIN)
    assert 'QCheckBox("Активные")' in text
    assert 'QCheckBox("Завершённые")' in text
    assert 'QCheckBox("Архив")' in text
    assert 'selected_lifecycles.add("active")' in text
    assert 'selected_lifecycles.add("completed")' in text
    assert 'selected_lifecycles.add("archive")' in text
    assert 'in selected_lifecycles' in text
