from source_contracts import read_feature_source
from pathlib import Path


CONTROLLER = Path("src/full_cycle_app/translation/controller.py")
PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
PROJECT_GLOSSARY = Path("src/full_cycle_app/translation/ui/glossary.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
PROJECT_STATUS = Path("src/full_cycle_app/projects/ui/status.py")


def test_glossary_tab_has_hard_stop_wired_to_translation_controller() -> None:
    # Защищает явное прерывание glossary-session через общий штатный manual_stop runtime path.
    glossary = read_feature_source(PROJECT_GLOSSARY)
    dialogs = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    controller = read_feature_source(CONTROLLER)
    assert 'QPushButton("❌ Прервать")' in glossary
    assert "stop_requested = pyqtSignal()" in glossary
    assert "self.stop_button.clicked.connect(self.stop_requested.emit)" in glossary
    assert "self.project_glossary.stop_requested.connect(self.stop_translation_requested.emit)" in dialogs
    assert "def _stop_translation" in main
    assert '"event": "manual_stop_requested"' in controller
    assert "if self._stopping and self.runtime.event_bus is not None and self._active_session_id" in controller


def test_parallel_glossary_setup_matches_old_generation_dialog_contract() -> None:
    # Защищает donor parallel discovery/canonization settings и не возвращает прежние wrapper-расхождения.
    text = read_feature_source(CONTROLLER)
    block = text.split("def _start_glossary_session", 1)[1].split("def _glossary_prompt", 1)[0]
    assert "build_effective_glossary_context" in block
    assert '"dynamic_glossary": False' in block
    assert '"use_jieba": False' in block
    assert '"segment_cjk_text": False' in block
    assert '"initial_glossary_list": [dict(item) for item in existing]' in block
    assert '"reference_glossary_list": reference' in block
    assert '"effective_non_terms": list(effective_non_terms)' in block
    assert '"glossary_generation_prompt": self._glossary_prompt()' in block
    assert '"new_terms_limit": self._glossary_new_terms_limit()' in block
    assert '"use_batching": True' in block
    assert '"chunking": False' in block
    assert '"chunk_on_error": False' in block
    assert 'self._options.get("use_batching"' not in block
    assert "TaskPreparer(task_settings, sizes)" in block
    assert 'elif payload[0] == "epub_chunk"' not in block
    assert '{"phase": "discovery"}' in block
    assert '"mode": "parallel"' in block


def test_glossary_prompt_and_term_limit_follow_old_generation_dialog() -> None:
    # Защищает старый saved-prompt fallback и language-aware auto-limit вместо постоянных 50 терминов.
    text = read_feature_source(CONTROLLER)
    prompt = text.split("def _glossary_prompt", 1)[1].split("def _glossary_new_terms_limit", 1)[0]
    limit = text.split("def _glossary_new_terms_limit", 1)[1].split("def _prepare_translation_plan", 1)[0]
    assert "get_last_glossary_prompt_text" in prompt
    assert "api_config.default_glossary_prompt()" in prompt
    assert "LanguageDetector.is_cjk_text(sample)" in limit
    assert "chars_per_token = 1.5" in limit
    assert "api_config.CHARS_PER_CYRILLIC_TOKEN" in limit
    assert "estimated_tokens / 500" in limit
    assert "min(recommended, 500)" in limit


def test_generation_map_only_advances_from_terminal_donor_runtime_state() -> None:
    # Защищает donor map semantics: incomplete/failed discovery не помечает весь выбранный диапазон готовым.
    text = read_feature_source(CONTROLLER)
    persist = text.split("def _persist_glossary_result", 1)[1].split("def _processed_glossary_chapters_from_runtime", 1)[0]
    processed = text.split("def _processed_glossary_chapters_from_runtime", 1)[1].split("def _finish_glossary_only", 1)[0]
    assert "_processed_glossary_chapters_from_runtime()" in persist
    assert 'self._bridge.get("chapter_paths")' not in persist
    assert 'SELECT chapters_json FROM glossary_results' in processed
    assert 'phase not in {"discovery", "canonization"}' in processed
    assert 'row["status"] != "completed"' in processed
    assert "global_pipeline_seen and global_pipeline_complete" in processed


def test_stopped_glossary_has_own_project_status_and_does_not_apply_partial_result() -> None:
    # Защищает hard-stop semantics старого Gemini: partial glossary не применяется как успешный результат.
    controller = read_feature_source(CONTROLLER)
    status_source = PROJECT_STATUS.read_text(encoding="utf-8")
    main = read_feature_source(MAIN_WINDOW)
    stopped = controller.split("def _finish_stopped", 1)[1].split("def _fail", 1)[0]
    assert 'status = "glossary_stopped" if glossary_stop else "translation_stopped"' in stopped
    assert "_persist_glossary_result" not in stopped
    assert '"glossary_stopped": "Глоссарий остановлен"' in status_source
    assert "_STATUS_LABELS" in main
    assert "_LIFECYCLE_LABELS" in main
