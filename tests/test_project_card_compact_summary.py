from source_contracts import read_feature_source
from pathlib import Path


PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")


def test_project_card_hides_internal_stage_status_and_last_error_rows() -> None:
    # Карточка показывает пользовательское состояние проекта, но не внутренние pipeline-поля.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    build_ui = card.split("def _build_ui", 1)[1].split("def _on_main_tab_changed", 1)[0]
    assert 'info.addRow("Этап:"' not in build_ui
    assert 'info.addRow("Статус операции:"' not in build_ui
    assert 'info.addRow("Последняя ошибка:"' not in build_ui
    assert 'info.addRow("Состояние проекта:", self.lifecycle_combo)' in build_ui
    assert "self.stage_label = QLabel()" not in build_ui
    assert "self.status_label = QLabel()" not in build_ui
    assert "self.error_label = QLabel()" not in build_ui


def test_project_card_hides_project_and_sources_group_titles() -> None:
    # В компактной карточке не показываем лишние подписи group box.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    build_ui = card.split("def _build_ui", 1)[1].split("def _on_main_tab_changed", 1)[0]
    assert 'QGroupBox("Проект")' not in build_ui
    assert 'QGroupBox("Источники")' not in build_ui
    assert 'project_group = QGroupBox()' in build_ui
    assert 'sources_group = QGroupBox()' in build_ui


def test_project_card_hides_rulate_book_id_row() -> None:
    # В компактной карточке не показываем технический ID книги на Rulate.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    build_ui = card.split("def _build_ui", 1)[1].split("def _on_main_tab_changed", 1)[0]
    refresh = card.split("def refresh", 1)[1].split("def _load_source_chapters", 1)[0]
    assert 'info.addRow("ID на Rulate:", self.rulate_id_label)' not in build_ui
    assert 'self.rulate_id_label = QLabel()' not in build_ui
    assert 'self.rulate_id_label.setText(' not in refresh
    assert 'info.addRow("Rulate:", rulate_url_widget)' in build_ui


def test_project_card_uses_more_compact_top_summary_height() -> None:
    # Верхняя сводка должна занимать меньше места, чтобы оглавление начиналось выше.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    build_ui = card.split("def _build_ui", 1)[1].split("def _on_main_tab_changed", 1)[0]
    assert 'self.sources_table.setMinimumHeight(72)' in build_ui
    assert 'self.sources_table.setMaximumHeight(120)' in build_ui
    assert 'top_widget.setMinimumHeight(170)' in build_ui
    assert 'project_splitter.setSizes([180, 625])' in build_ui
    assert 'top_widget.setMinimumHeight(225)' not in build_ui
    assert 'project_splitter.setSizes([245, 560])' not in build_ui
