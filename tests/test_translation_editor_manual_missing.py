from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from source_contracts import read_feature_source


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")
STORE = Path("src/full_cycle_app/storage/store.py")


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int]:
    store = ProjectStore(tmp_path / "manual_missing.sqlite3")
    account_id = store.add_account(login="manual-editor", site_user_id=12001)
    project_id = store.add_project(
        rulate_book_id=12001,
        rulate_url="https://tl.rulate.ru/book/12001",
        title_ru="Ручной перевод",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=77,
        source_url="https://example.com/book/77",
        domain="example.com",
        external_book_id="77",
        toc_count=3,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {"chapter_index": 1, "chapter_title": "第一章", "chapter_url": "https://example.com/1", "source_text": "原文一", "parse_status": "saved"},
            {"chapter_index": 2, "chapter_title": "第二章", "chapter_url": "https://example.com/2", "source_text": "原文二", "parse_status": "saved"},
            {"chapter_index": 3, "chapter_title": "第三章", "chapter_url": "https://example.com/3", "source_text": "原文三", "parse_status": "saved"},
        ],
    )
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[{
            "chapter_index": 1,
            "translated_html": "<p>Первая глава</p>",
            "translated_text": "Первая глава",
            "translation_status": "translated",
            "translation_source_hash": "h1",
        }],
    )
    return store, source_id


def test_manual_translation_can_fill_failed_empty_source_row_and_is_protected(tmp_path: Path) -> None:
    # Главный regression: terminal failed row без target можно заполнить вручную тем же editor-save методом.
    store, source_id = _make_store(tmp_path)
    try:
        store.mark_translation_failed(project_source_id=source_id, chapter_indexes=[2], error="Gemini structure failure")
        before = store.get_source_chapter(source_id, 2)
        assert before is not None
        assert before["translated_text"] == ""
        assert before["translation_status"] == "failed"

        store.save_chapter_translation_edit(
            project_source_id=source_id,
            chapter_index=2,
            translated_html="<p>Ручной русский текст</p>",
            translated_text="Ручной русский текст",
        )
        after = store.get_source_chapter(source_id, 2)
        assert after is not None
        assert after["translated_text"] == "Ручной русский текст"
        assert after["translated_text_len"] == len("Ручной русский текст")
        assert after["translation_status"] == "edited"
        assert after["translation_error"] == ""
        assert str(after["translation_edited_at"] or "")
        assert str(after["translated_at"] or "")

        overwritten = store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 2,
                "translated_html": "<p>Машинная версия</p>",
                "translated_text": "Машинная версия",
                "translation_status": "translated",
                "translation_source_hash": "machine",
            }],
        )
        protected = store.get_source_chapter(source_id, 2)
        assert overwritten == 0
        assert protected is not None
        assert protected["translated_text"] == "Ручной русский текст"
        assert protected["translation_status"] == "edited"
    finally:
        store.close()


def test_editor_contract_shows_full_source_toc_and_marks_empty_targets_red() -> None:
    # UI-контракт: редактор больше не фильтрует TOC по translated_only и оставляет пустую главу editable.
    editor = read_feature_source(EDITOR)
    load = editor.split("def _load_chapters", 1)[1].split("def ", 1)[0]
    chapter_load = editor.split("def _load_chapter", 1)[1].split("def _translation_status_text", 1)[0]
    assert "translated_only=True" not in load
    assert '"missing": "Нет перевода"' in editor
    assert '"missing": QColor(255, 175, 175)' in editor
    assert 'if int(chapter.get("translated_text_len") or 0) <= 0:' in editor
    assert "if not chapter:" in chapter_load
    assert "not str(chapter.get(\"translated_text\") or \"\").strip()" not in chapter_load
    assert "Вставьте русский текст во вкладке «Редактор»" in chapter_load
    assert "self.editor_tabs.setCurrentIndex(1)" in chapter_load
    assert "нет перевода — можно вставить вручную" in editor


def test_manual_edit_repository_no_longer_requires_existing_translation() -> None:
    # SQL-контракт: WHERE на translated_text больше не блокирует первое ручное сохранение пустой главы.
    store_source = read_feature_source(STORE)
    method = store_source.split("def save_chapter_translation_edit", 1)[1].split("def save_chapter_translation_cleanup", 1)[0]
    assert "WHERE project_source_id = ? AND chapter_index = ?" in method
    assert "AND translated_text <> ''" not in method
    assert "translation_edited_at = CURRENT_TIMESTAMP" in method
    assert "translated_at = CASE WHEN translated_at <> '' THEN translated_at ELSE CURRENT_TIMESTAMP END" in method
