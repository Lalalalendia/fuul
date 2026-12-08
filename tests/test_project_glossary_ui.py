from source_contracts import read_feature_source
from pathlib import Path


PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
PROJECT_GLOSSARY = Path("src/full_cycle_app/translation/ui/glossary.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
CONTROLLER = Path("src/full_cycle_app/translation/controller.py")


def test_project_card_has_donor_style_glossary_tab() -> None:
    # Защищает третью вкладку project glossary и donor-style table/pagination/actions.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    glossary = read_feature_source(PROJECT_GLOSSARY)
    assert 'self.tabs.addTab(self.project_glossary, "Глоссарий")' in dialogs
    assert '["Оригинал", "Перевод", "Примечание (Контекст)"]' in glossary
    assert 'self.items_per_page = 100' in glossary
    assert 'QPushButton("<< В начало")' in glossary
    assert 'QPushButton("< Назад")' in glossary
    assert 'QPushButton("Вперед >")' in glossary
    assert 'QPushButton("В конец >>")' in glossary
    assert 'QPushButton("🛠️ Менеджер…")' in glossary
    assert 'QPushButton("✨ Генерация AI…")' in glossary


def test_glossary_import_and_manager_keep_old_gemini_contracts() -> None:
    # Защищает четыре donor import strategy и штатный GlossaryLogic вместо самодельной проверки терминов.
    glossary = read_feature_source(PROJECT_GLOSSARY)
    for mode in ('"merge"', '"supplement"', '"accumulate"', '"replace"'):
        assert mode in glossary
    assert "GlossaryLogic" in glossary
    assert "find_direct_conflicts" in glossary
    assert "find_reverse_issues" in glossary
    assert "find_overlap_groups" in glossary
    assert "analyze_patterns_for_ui" in glossary


def test_project_glossary_is_persisted_through_donor_project_manager_and_sqlite_mirror() -> None:
    # Защищает project-local project_glossary.json как authority и SQLite только как mirror/fallback.
    main = read_feature_source(MAIN_WINDOW)
    assert "TranslationProjectManager" in main
    assert "manager.save_project_glossary(rows)" in main
    assert "replace_project_glossary(pid, rows)" in main
    assert "manager.project_glossary_path" in main
    assert "list_project_glossary(project_id)" in main
    assert '"glossary_manual_saved"' in main


def test_ai_glossary_button_uses_same_donor_engine_flow_without_translation_phase() -> None:
    # Защищает glossary-only режим: TaskPreparer/TranslationEngine остаются прежними, translation plan не стартует.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    controller = read_feature_source(CONTROLLER)
    assert "glossary_generate_requested" in dialogs
    assert "_start_gemini_project_session(payload, glossary_only=True)" in main
    assert "glossary_only: bool = False" in controller
    assert '"glossary_batch_task"' in controller
    assert '"phase": "discovery"' in controller
    assert "if self._glossary_only:" in controller
    assert "self._finish_glossary_only()" in controller
    assert '"glossary_only": True' in controller
