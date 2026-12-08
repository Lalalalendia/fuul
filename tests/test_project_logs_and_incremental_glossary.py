from source_contracts import read_feature_source
from pathlib import Path


PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
PROJECT_GLOSSARY = Path("src/full_cycle_app/translation/ui/glossary.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
CONTROLLER = Path("src/full_cycle_app/translation/controller.py")


def test_logs_are_a_separate_tab_after_glossary() -> None:
    # Защищает порядок Project -> Tasks -> Glossary -> Logs и удаление большого лога с основной вкладки.
    text = read_feature_source(PROJECT_DIALOGS)
    project_pos = text.index('self.tabs.addTab(project_tab, "Проект")')
    tasks_pos = text.index('self.tabs.addTab(self.translation_tasks, "Задачи")')
    glossary_pos = text.index('self.tabs.addTab(self.project_glossary, "Глоссарий")')
    logs_pos = text.index('self.tabs.addTab(logs_tab, "Логи")')
    assert project_pos < tasks_pos < glossary_pos < logs_pos
    project_block = text[project_pos:tasks_pos]
    assert "self.log = QPlainTextEdit()" not in project_block


def test_glossary_has_incremental_new_chapters_action() -> None:
    # Skip-set now also requires a current semantic snapshot, so legacy glossary coverage migrates safely.
    glossary = read_feature_source(PROJECT_GLOSSARY)
    dialogs = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    controller = read_feature_source(CONTROLLER)
    assert 'QPushButton("✨ Обновить по новым главам")' in glossary
    assert "generate_new_requested" in glossary
    assert "glossary_generate_new_requested" in dialogs
    assert "load_glossary_generation_map" in main
    assert 'f"OEBPS/chapters/chapter_{raw_index:06d}.xhtml"' in main
    assert "generated.update" in controller
    assert "save_glossary_generation_map(generated)" in controller
    assert "mark_glossary_chapters_processed" in controller
    assert "list_glossary_processed_chapter_indexes" in main
    assert "load_chapter_context(internal_path)" in main
    assert "CHAPTER_CONTEXT_SCHEMA_VERSION" in main
    assert "CHAPTER_CONTEXT_PROMPT_VERSION" in main


def test_translation_result_import_runs_fast_qc_before_sqlite_commit() -> None:
    # Защищает автоматический unified QC сразу после Gemini, без ожидания открытия редактора.
    controller = read_feature_source(CONTROLLER)
    assert "qc_service = QcService()" in controller
    assert "qc_by_chapter_index[chapter_index] = qc_service.run_chapter_checks" in controller
    assert "save_translation_qc_batch" in controller
    assert 'current.get("translation_edited_at")' in controller


def test_project_logs_accept_alice_raw_stream_and_filter_category() -> None:
    root = Path(__file__).resolve().parents[1]
    logs = (root / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "logs.py").read_text(encoding="utf-8")
    events = (root / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "log_events.py").read_text(encoding="utf-8")
    main_projects = (root / "src" / "full_cycle_app" / "ui" / "main_window" / "projects.py").read_text(encoding="utf-8")
    assert '"Alice"' in logs
    assert 'if "[ALICE]" in upper' in events
    assert "dialog.project_log_requested.connect(card.append_log)" in main_projects

