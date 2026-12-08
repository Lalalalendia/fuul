from source_contracts import read_feature_source
from pathlib import Path


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")
PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")


def test_translated_editor_uses_reimport_style_split_model() -> None:
    # Защищает перенос удобной модели reimport live-editor без Rulate fetch/upload зависимостей.
    text = read_feature_source(EDITOR)
    assert 'QSplitter(Qt.Orientation.Horizontal)' in text
    assert '["№", "Название", "Тип", "", "QC"]' in text
    assert 'self.editor_tabs.addTab(self.preview_edit, "Визуальный просмотр")' in text
    assert 'self.editor_tabs.addTab(rich_page, "Редактор")' in text
    assert 'self.editor_tabs.addTab(self.code_edit, "Код (Источник)")' in text
    assert 'QPushButton("💾 Сохранить в БД")' in text
    assert "save_chapter_translation_edit" in text
    assert "ChapterFetchWorker" not in text
    assert "ChapterUploadWorker" not in text


def test_clicking_translation_status_opens_db_editor() -> None:
    # Проверяет контракт TOC: нажатие по колонке Перевод открывает редактор сохранённой главы.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    assert "translated_chapter_open_requested = pyqtSignal(object)" in dialogs
    assert "self.toc_table.itemClicked.connect(self._on_toc_clicked)" in dialogs
    assert "if item.column() != 4" in dialogs
    assert "translated_chapter_open_requested.emit" in dialogs
    assert "TranslatedChapterEditorDialog" in main
    assert "dialog.translated_chapter_open_requested.connect(self._open_translated_chapter_editor)" in main


def test_translation_payload_keeps_exact_selected_rows() -> None:
    # Проверяет, что translator получает exact выбранные chapter_indexes, а не min..max диапазон.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    method = dialogs.split("def _translation_request_payload", 1)[1].split("def _request_translation", 1)[0]
    assert "_selected_translation_chapter_indexes()" in method
    assert '"chapter_indexes": chapter_indexes' in method
    assert '"start_chapter_index"' not in method


def test_editor_connects_tab_change_after_all_editors_exist() -> None:
    # Защищает startup редактора от currentChanged до создания rich/code widgets.
    text = read_feature_source(EDITOR)
    connect_pos = text.index("self.editor_tabs.currentChanged.connect")
    assert text.index("self.rich_edit = QTextEdit()") < connect_pos
    assert text.index("self.code_edit = QPlainTextEdit()") < connect_pos
    assert 'getattr(self, name, None)' in text


def test_translated_editor_embeds_builder_qc_panels_and_background_project_check() -> None:
    # Проверяет UI-контракт: builder QC живёт на той же странице редактора и имеет current/global панели.
    text = read_feature_source(EDITOR)
    assert "QcService" in text
    assert "STRUCTURE_QC_KEYS" in text
    assert 'QPushButton("Проверить книгу")' in text
    assert 'QLabel("⚠ Проблемы текущей главы:")' in text
    assert 'QLabel("🌍 Глобальные проблемы книги:")' in text
    assert "_ProjectQcWorker" in text
    assert "save_translation_qc_batch" in text
    assert "self._live_qc_timer.start()" in text


def test_translated_editor_exposes_special_chapter_type_only_in_table() -> None:
    # Оставляет тип особой главы в таблице, но не дублирует его отдельной строкой под заголовком.
    text = read_feature_source(EDITOR)
    assert 'HEADERS = ["№", "Название", "Тип", "", "QC"]' in text
    assert "classify_chapter_title_pair" in text
    assert "extract_translated_title_from_html" in text
    assert 'self.chapter_type_label = QLabel("Тип главы: —")' not in text
    assert 'self.book_label = QLabel(f"Книга: {self._project_title}")' not in text


def test_translated_editor_has_compact_rulate_actions_zoom_and_periodic_qc() -> None:
    # Защищает компактный editor UX: icon-only Rulate actions, Ctrl+wheel zoom и настраиваемый auto-QC.
    text = read_feature_source(EDITOR)
    assert 'QPushButton("♻")' in text
    assert 'QPushButton("🗑")' in text
    assert 'setFixedWidth(36)' in text
    assert "Qt.KeyboardModifier.ControlModifier" in text
    assert "translated_editor.zoom_steps" in text
    assert 'QCheckBox("Авто QC")' in text
    assert "translated_editor.auto_qc.period_min" in text
    assert "_run_periodic_project_qc" in text


def test_manual_save_advances_but_internal_saves_stay_on_current_chapter() -> None:
    # Ручная кнопка Save должна листать вперёд, а общий helper сохраняет прежнее безопасное поведение по умолчанию.
    text = read_feature_source(EDITOR)
    assert "advance_after_save: bool = False" in text
    assert "_save_current_to_db(show_status=True, advance_after_save=True)" in text
    assert "next_row = current_row + 1" in text
    assert "target = self._chapters_model.chapter_index_at(next_row)" in text


def test_scroll_auto_advance_requires_a_separate_second_gesture_at_bottom() -> None:
    # Инерционный хвост одного wheel-жеста не должен перескочить на следующую главу.
    text = read_feature_source(EDITOR)
    assert "_auto_advance_edge_quiet_s = 0.55" in text
    assert "same_edge and quiet_elapsed >= self._auto_advance_edge_quiet_s" in text
    assert "self._auto_advance_edge_last_input_at = now" in text
    assert "def _reset_auto_advance_edge" in text


def test_search_replace_is_seeded_from_current_text_selection() -> None:
    # Выделенное слово/фраза автоматически попадает в поле «Найти» при открытии поиска/замены.
    text = read_feature_source(EDITOR)
    assert "def _selected_text_for_search_replace" in text
    assert "cursor.hasSelection()" in text
    assert "dialog.search_edit.setText(selected_text)" in text
    assert "dialog.search_edit.selectAll()" in text
