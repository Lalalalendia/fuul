from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int]:
    # Создаёт source с двумя переводами для delete/search-replace regression tests.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="editor-owner", site_user_id=9911)
    project_id = store.add_project(
        rulate_book_id=9911,
        rulate_url="https://tl.rulate.ru/book/9911",
        title_ru="Редактор",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://example.com/book/1",
        domain="example.com",
        external_book_id="1",
        toc_count=2,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {"chapter_index": 1, "chapter_title": "第一章", "chapter_url": "https://example.com/1", "source_text": "原文一", "parse_status": "saved"},
            {"chapter_index": 2, "chapter_title": "第二章", "chapter_url": "https://example.com/2", "source_text": "原文二", "parse_status": "saved"},
        ],
    )
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {
                "chapter_index": 1,
                "translated_html": '<p data-name="Альтрон">Альтрон победил.</p>',
                "translated_text": "Альтрон победил.",
                "translation_status": "translated",
                "translation_source_hash": "h1",
                "translation_revision_id": 10,
            },
            {
                "chapter_index": 2,
                "translated_html": "<p>Альтрон вернулся. Альтрон снова здесь.</p>",
                "translated_text": "Альтрон вернулся. Альтрон снова здесь.",
                "translation_status": "translated",
                "translation_source_hash": "h2",
                "translation_revision_id": 20,
            },
        ],
    )
    return store, source_id


def test_clear_translation_keeps_source_chapter(tmp_path: Path) -> None:
    # Локальное удаление редактора очищает перевод, но не уничтожает исходную главу.
    store, source_id = _make_store(tmp_path)
    try:
        store.clear_chapter_translation(project_source_id=source_id, chapter_index=1)
        row = store.get_source_chapter(source_id, 1)
        assert row is not None
        assert row["source_text"] == "原文一"
        assert row["translated_text"] == ""
        assert row["translated_html"] == ""
        assert row["translated_text_len"] == 0
        assert row["translation_revision_id"] == 0
        assert [item["chapter_index"] for item in store.list_source_chapter_summaries(source_id, translated_only=True)] == [2]
    finally:
        store.close()


def test_bulk_replace_updates_visible_text_in_one_transaction(tmp_path: Path) -> None:
    # Массовая замена меняет видимый текст, сохраняет HTML-атрибуты и инвалидирует старый QC/provenance.
    store, source_id = _make_store(tmp_path)
    try:
        store.save_translation_qc(project_source_id=source_id, chapter_index=1, qc={"severity": "warn", "issues": [{"key": "x"}]})
        result = store.bulk_replace_chapter_translations(
            project_source_id=source_id,
            search="Альтрон",
            replacement="Вижен",
        )
        assert result["chapters"] == 2
        assert result["replacements"] == 3
        first = store.get_source_chapter(source_id, 1)
        second = store.get_source_chapter(source_id, 2)
        assert first is not None and second is not None
        assert 'data-name="Альтрон"' in first["translated_html"]
        assert first["translated_text"] == "Вижен победил."
        assert second["translated_text"] == "Вижен вернулся. Вижен снова здесь."
        assert first["translation_status"] == "edited"
        assert first["translation_qc_json"] == "{}"
        assert first["translation_revision_id"] == 0
        assert str(first["translation_edited_at"] or "")
    finally:
        store.close()
