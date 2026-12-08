from source_contracts import read_feature_source
from pathlib import Path


CONTROLLER = Path("src/full_cycle_app/translation/controller.py")
BRIDGE = Path("src/full_cycle_app/translation/epub_bridge.py")
SETTINGS = Path("src/full_cycle_app/translation/ui/settings.py")
MAIN = Path("src/full_cycle_app/ui/main_window/window.py")
DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
PROJECTS = Path("src/full_cycle_app/storage/store.py")


def test_translation_queue_uses_donor_recovery_checkpoint_lifecycle() -> None:
    # Защищает crash-recovery wrapper: очередь фиксируется до engine start и умеет восстанавливаться без TaskPreparer rebuild.
    text = read_feature_source(CONTROLLER)
    commit = text.split("def _commit_translation_queue", 1)[1].split("def _on_translation_queue_committed", 1)[0]
    restore = text.split("def _restore_recovery_plan", 1)[1].split("def _on_recovery_restored", 1)[0]
    terminal = text.split("def _prune_terminal_recovery_checkpoint", 1)[1].split("def _persist_glossary_result", 1)[0]
    assert "configure_recovery_checkpoint" in commit
    assert "set_pending_tasks(payloads)" in commit
    assert "save_queue_snapshot" in commit
    assert "load_queue_snapshot" in restore
    assert "TaskPreparer" not in restore
    assert "inspect_queue_snapshot" in terminal
    assert 'int(info.get("recoverable_count") or 0) == 0' in terminal


def test_translation_task_preparer_uses_selected_sizes_and_full_book_baseline() -> None:
    # Защищает старый TaskPreparer contract: exact выбор переводится отдельно от статистики всей собранной книги.
    text = read_feature_source(CONTROLLER)
    prepare = text.split("def _prepare_translation_plan", 1)[1].split("def _start_translation_prepare", 1)[0]
    source = text.split("def _prepare_source_epub", 1)[1].split("def _on_source_epub_prepared", 1)[0]
    assert "selected_sizes = self._task_sizes()" in prepare
    assert "book_sizes = self._book_task_sizes()" in prepare
    assert "TaskPreparer(settings, selected_sizes, book_sizes)" in prepare
    assert 'bridge["book_chapter_paths"] = all_paths' in source
    assert 'bridge["chapter_paths"] = selected_paths' in source


def test_translation_settings_expose_old_gemini_session_contract() -> None:
    # Защищает полный session snapshot старого Gemini вместо прежних жёстко зафиксированных wrapper defaults.
    text = read_feature_source(SETTINGS)
    options = text.split("def get_options", 1)[1]
    required = [
        '"custom_prompt"', '"rpm_limit"', '"rpd_limit"', '"max_concurrent_requests"',
        '"temperature"', '"thinking_enabled"', '"thinking_budget"', '"thinking_level"',
        '"dynamic_glossary"', '"use_jieba"', '"segment_cjk_text"', '"fuzzy_threshold"',
        '"use_system_instruction"', '"system_instruction"', '"force_accept"',
        '"use_prettify"', '"use_warmup"', '"use_batching"', '"chunking"',
        '"chunk_on_error"', '"task_size_limit"',
    ]
    for key in required:
        assert key in options, key
    assert "save_custom_prompt" in text
    assert "save_last_system_prompt_text" in text
    assert "save_full_session_settings" in text


def test_retranslation_preflight_matches_old_three_choices_and_protects_manual_edits() -> None:
    # Защищает старые три режима повторного перевода и более строгую локальную защиту ручной версии.
    text = read_feature_source(MAIN)
    block = text.split("def _resolve_translation_rebuild_selection", 1)[1].split("def _translate_project_chapters", 1)[0]
    assert '"Пропустить всё переведённое"' in block
    assert '"Перевести непроверенные"' in block
    assert '"Перевести всё заново"' in block
    assert 'row.get("translation_edited_at")' in block
    assert 'quality_status == "accepted"' in block


def test_gemini_quality_state_is_projected_to_db_and_toc() -> None:
    # Защищает donor quality evidence от схлопывания в один статус «Переведена».
    controller = read_feature_source(CONTROLLER)
    projects = read_feature_source(PROJECTS)
    dialogs = read_feature_source(DIALOGS)
    assert "build_quality_report_snapshot" in controller
    assert '"translation_quality_status"' in controller
    assert '"translation_revision_id"' in controller
    assert '"translation_quality_status"' in projects
    assert '"translation_revision_id"' in projects
    main = read_feature_source(MAIN)
    assert 'translation_quality_status=str(state.get("translation_quality_status") or "")' in main
    assert 'translation_revision_id=int(state.get("translation_revision_id") or 0)' in main
    assert 'translation_text = "Готова"' in dialogs
    assert 'translation_text = "Требует проверки"' in dialogs
    assert 'translation_text = "QC ошибка"' in dialogs


def test_recovery_source_epub_is_validated_instead_of_silently_rebuilt() -> None:
    # Защищает EPUB identity donor snapshot: recovery не имеет права подменить книгу новым ZIP перед load_queue_snapshot.
    text = read_feature_source(CONTROLLER)
    bridge = read_feature_source(BRIDGE)
    source = text.split("def _prepare_source_epub", 1)[1].split("def _on_source_epub_prepared", 1)[0]
    assert "validate_source_epub" in source
    assert "if restore_existing:" in source
    assert "Recovery source больше не совпадает с текущей БД" in source
    assert "os.replace(snapshot_path, quarantine)" in source
    assert "build_source_epub" in source
    assert "def validate_source_epub" in bridge
    assert "Source-текст изменился после checkpoint" in bridge


def test_recovery_has_priority_over_retranslation_preflight() -> None:
    # Защищает crash restore от фильтрации текущего выбора: найденная donor queue восстанавливается как есть.
    text = read_feature_source(MAIN)
    start = text.split("def _start_gemini_project_session", 1)[1].split("def _resolve_translation_rebuild_selection", 1)[0]
    assert start.index("controller.inspect_recovery(project_id)") < start.index("self._resolve_translation_rebuild_selection(data)")
    assert "if not glossary_only and not restore_recovery:" in start
    translate = text.split("def _translate_project_chapters", 1)[1].split("def _generate_project_glossary", 1)[0]
    assert "_resolve_translation_rebuild_selection" not in translate
    assert "_start_gemini_project_session(payload, glossary_only=False)" in translate
