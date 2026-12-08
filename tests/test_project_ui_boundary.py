from source_contracts import read_feature_source
from pathlib import Path


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")


def test_main_window_keeps_project_actions_out_of_global_toolbar() -> None:
    # Защищает правило: source/Rulate/delete/stop живут в карточке, а не в общем toolbar.
    text = read_feature_source(MAIN_WINDOW)
    toolbar_block = text.split("toolbar = QHBoxLayout()", 1)[1].split("self.projects_table =", 1)[0]
    assert "Добавить проект" in toolbar_block
    assert "Добавить источник" not in toolbar_block
    assert "Открыть Rulate" not in toolbar_block
    assert "Удалить проект" not in toolbar_block
    assert 'QPushButton("Стоп")' not in toolbar_block


def test_double_click_opens_project_card_for_any_column() -> None:
    # Защищает правило: двойной клик по строке открывает карточку независимо от колонки.
    text = read_feature_source(MAIN_WINDOW)
    method = text.split("def _on_project_double_clicked", 1)[1].split("def _open_project_card", 1)[0]
    assert "item.column()" not in method
    assert "self._open_project_card(project_id)" in method


def test_project_card_owns_source_actions() -> None:
    # Проверяет наличие source-действий внутри карточки проекта.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    assert "➕ Добавить источник" in card
    assert "Открыть Rulate" in card
    assert 'self.collect_source_toc_button.setText("⏹ Стоп TOC")' in card
    assert 'QPushButton("Стоп (текст)")' in card
    assert "Удалить проект" in card


def test_project_card_contains_source_toc_workspace() -> None:
    # Проверяет новую рабочую область карточки: source справа сверху, TOC и сбор текста ниже.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    assert 'sources_group = QGroupBox()' in card
    assert 'QGroupBox("Источники")' not in card
    assert 'QGroupBox("Оглавление источника")' in card
    assert "SelectionMode.ExtendedSelection" in card
    assert 'QPushButton("Собрать текст")' in card
    assert "def _get_selected_toc_range" in card
    assert "parse_text_requested" in card


def test_source_text_flow_persists_to_db_without_txt_result_dialog() -> None:
    # Защищает правило: собранные source-главы сохраняются в SQLite, а не предлагаются как TXT.
    main_text = read_feature_source(MAIN_WINDOW)
    dialogs_text = read_feature_source(PROJECT_DIALOGS)
    assert "save_source_chapters" in main_text
    assert "map_parse_pages_to_toc" in main_text
    assert "SourceTextResultDialog" not in main_text
    assert "Сохранить в .txt" not in dialogs_text
    assert '["#", "Глава", "Источник", "Симв.", "Перевод", "Рус. симв.", "Выкладка", "URL"]' in dialogs_text


SOURCE_EDITOR = Path("src/full_cycle_app/sources/ui/chapter_editor.py")


def test_source_chapter_double_click_opens_editor_only_from_title_column() -> None:
    # Защищает требование: редактор source-главы открывается двойным кликом именно по названию главы.
    dialogs_text = read_feature_source(PROJECT_DIALOGS)
    method = dialogs_text.split("def _on_toc_double_clicked", 1)[1].split("def _get_selected_toc_range", 1)[0]
    assert "item.column() != 1" in method
    assert "source_chapter_open_requested.emit" in method


def test_source_chapter_editor_saves_copy_and_keeps_txt_export() -> None:
    # Проверяет UI-контракт редактора: ручная копия отдельно от parser source и явный TXT export.
    text = read_feature_source(SOURCE_EDITOR)
    assert 'QPushButton("Сохранить копию")' in text
    assert 'QPushButton("Экспорт TXT")' in text
    assert "save_source_chapter_edit" in text
    assert "Path(out_path).write_text(text, encoding=\"utf-8\")" in text


def test_project_card_is_clamped_to_current_screen_work_area() -> None:
    # Защищает карточку от появления с заголовком за пределами текущего дисплея.
    text = read_feature_source(PROJECT_DIALOGS)
    card = text.split("class ProjectCardDialog", 1)[1]
    assert "def showEvent" in card
    assert "QTimer.singleShot(0, self._fit_to_available_screen)" in card
    assert "screen.availableGeometry()" in card
    assert "self.frameGeometry()" in card
    assert "self.move(frame.topLeft())" in card


def test_project_card_is_positioned_before_native_show() -> None:
    # Защищает карточку от автоматического QDialog-центрирования с заголовком за экраном до showEvent.
    text = read_feature_source(PROJECT_DIALOGS)
    init = text.split("class ProjectCardDialog", 1)[1].split("def showEvent", 1)[0]
    assert "self.refresh(project=project, sources=sources)" in init
    assert "self._fit_to_available_screen()" in init
