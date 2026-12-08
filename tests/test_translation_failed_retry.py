from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
CONTROLLER = Path("src/full_cycle_app/translation/controller.py")


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int]:
    # Создаёт четыре source-главы с разными translation states для проверки exact failed-only retry scope.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="owner", site_user_id=9001)
    project_id = store.add_project(
        rulate_book_id=90,
        rulate_url="https://tl.rulate.ru/book/90",
        title_ru="Retry test",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=901,
        source_url="https://example.test/book/901",
        domain="example.test",
        external_book_id="901",
        toc_count=4,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {"chapter_index": 1, "chapter_title": "1", "chapter_url": "https://x/1", "source_text": "原文一", "parse_status": "saved"},
            {"chapter_index": 2, "chapter_title": "2", "chapter_url": "https://x/2", "source_text": "原文二", "parse_status": "saved"},
            {"chapter_index": 3, "chapter_title": "3", "chapter_url": "https://x/3", "source_text": "原文三", "parse_status": "saved"},
            {"chapter_index": 4, "chapter_title": "4", "chapter_url": "https://x/4", "source_text": "", "parse_status": "failed"},
        ],
    )
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {"chapter_index": 1, "translated_html": "<p>Готово</p>", "translated_text": "Готово", "translation_status": "translated"},
            {"chapter_index": 3, "translated_html": "<p>Ручная версия</p>", "translated_text": "Ручная версия", "translation_status": "translated"},
        ],
    )
    store.save_chapter_translation_edit(
        project_source_id=source_id,
        chapter_index=3,
        translated_html="<p>Ручная версия</p>",
        translated_text="Ручная версия",
    )
    return store, source_id


def test_failed_retry_scope_excludes_durable_manual_and_unsaved_chapters(tmp_path: Path) -> None:
    # Доказывает, что terminal failure предлагает повтор только реально незавершённой собранной главы.
    store, source_id = _make_store(tmp_path)
    try:
        changed = store.mark_translation_failed(
            project_source_id=source_id,
            chapter_indexes=[1, 2, 3, 4],
            error="Gemini session failed",
        )
        assert changed == 2, "only empty translations may receive failed state"
        assert store.list_retryable_failed_translation_indexes(source_id, [1, 2, 3, 4]) == [2]
        assert store.get_source_chapter(source_id, 1)["translation_status"] == "translated"
        assert store.get_source_chapter(source_id, 3)["translation_status"] == "edited"
        assert store.get_source_chapter(source_id, 4)["translation_status"] == "failed"
    finally:
        store.close()


def test_gemini_controller_persists_exact_retry_context_after_failure() -> None:
    # Защищает controller contract: UI получает DB-filtered failed chapter indexes, а не исходный диапазон сессии.
    source = read_feature_source(CONTROLLER)
    assert "def last_failed_retry_context(self) -> dict:" in source
    assert "list_retryable_failed_translation_indexes" in source
    assert '"retryable_chapter_indexes": retryable_indexes' in source
    assert '"chapter_indexes": retryable_indexes' in source


def test_manual_failure_dialog_restarts_only_failed_chapters_as_fresh_selection() -> None:
    # Защищает UX contract: после Gemini error предлагается failed-only retry без восстановления старого checkpoint.
    source = read_feature_source(MAIN_WINDOW)
    assert '"Повторить проблемные главы"' in source
    assert '"retry_failed_only": True' in source
    assert 'retry_failed_only = bool(data.get("retry_failed_only"))' in source
    assert "if not glossary_only and not retry_failed_only:" in source
    assert '"chapter_indexes": retry_indexes' in source


def test_partial_terminal_result_offers_missing_only_and_blocks_autopublish() -> None:
    # Защищает partial-finish contract: missing chapters идут в тот же retry UX, а autorun не переходит к publish.
    source = read_feature_source(MAIN_WINDOW)
    assert 'missing = sorted({int(value) for value in data.get("missing", [])' in source
    assert 'self._offer_translation_retry(' in source
    assert '"Gemini завершил перевод не полностью; не завершены главы: "' in source
    assert 'self._auto_set_stage("publish")' in source
    auto_section = source.split('auto_plan = self._auto_current_plan()', 1)[1]
    assert 'elif missing:\n                self._auto_pause(' in auto_section
