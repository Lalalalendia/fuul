from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    # Создаёт проект с одним source для проверки durable translator-state.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="owner", site_user_id=1001)
    project_id = store.add_project(
        rulate_book_id=1,
        rulate_url="https://tl.rulate.ru/book/1",
        title_ru="Тест",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=10,
        source_url="https://101kks.com/book/10.html",
        domain="101kks.com",
        external_book_id="10",
        toc_count=2,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {"chapter_index": 1, "chapter_title": "第一章", "chapter_url": "https://x/1", "source_text": "原文一", "parse_status": "saved"},
            {"chapter_index": 2, "chapter_title": "第二章", "chapter_url": "https://x/2", "source_text": "原文二", "parse_status": "saved"},
        ],
    )
    return store, project_id, source_id


def test_translation_batch_and_glossary_are_persisted(tmp_path: Path) -> None:
    # Проверяет batch-запись переводов и отдельную project-level копию Gemini glossary.
    store, project_id, source_id = _make_store(tmp_path)
    try:
        saved = store.save_chapter_translations(
            project_source_id=source_id,
            translations=[
                {
                    "chapter_index": 1,
                    "translated_html": "<html><body><p>Перевод один</p></body></html>",
                    "translated_text": "Перевод один",
                    "translation_status": "translated",
                    "translation_source_hash": "hash-1",
                },
                {
                    "chapter_index": 2,
                    "translated_html": "<html><body><p>Перевод два</p></body></html>",
                    "translated_text": "Перевод два",
                    "translation_status": "translated",
                    "translation_source_hash": "hash-2",
                },
            ],
        )
        assert saved == 2
        rows = store.list_source_chapters(source_id)
        assert rows[0]["translated_text"] == "Перевод один"
        assert rows[0]["translated_text_len"] == len("Перевод один")
        assert rows[0]["translation_status"] == "translated"
        assert rows[0]["translation_source_hash"] == "hash-1"

        count = store.replace_project_glossary(
            project_id,
            [
                {"original": "蝙蝠侠", "rus": "Бэтмен", "note": "имя"},
                {"original": "哥谭", "rus": "Готэм", "note": "город"},
            ],
        )
        assert count == 2
        glossary = store.list_project_glossary(project_id)
        assert {(item["original"], item["rus"]) for item in glossary} == {("蝙蝠侠", "Бэтмен"), ("哥谭", "Готэм")}
    finally:
        store.close()


def test_source_change_marks_existing_translation_stale_without_deleting_it(tmp_path: Path) -> None:
    # Проверяет, что новый parser original сохраняет старый перевод, но явно помечает его устаревшим.
    store, _, source_id = _make_store(tmp_path)
    try:
        store.save_chapter_translations(
            project_source_id=source_id,
            translations=[
                {
                    "chapter_index": 1,
                    "translated_html": "<p>Старый перевод</p>",
                    "translated_text": "Старый перевод",
                    "translation_status": "translated",
                    "translation_source_hash": "old-hash",
                }
            ],
        )
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {"chapter_index": 1, "chapter_title": "第一章", "chapter_url": "https://x/1", "source_text": "重新抓取", "parse_status": "saved"}
            ],
        )
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["translated_text"] == "Старый перевод"
        assert chapter["translation_status"] == "stale"
    finally:
        store.close()


def test_manual_translation_edit_updates_current_db_version(tmp_path: Path) -> None:
    # Проверяет reimport-модель: ручная правка становится текущей DB-версией перевода со статусом edited.
    store, _, source_id = _make_store(tmp_path)
    try:
        store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 1,
                "translated_html": "<p>Машинный перевод</p>",
                "translated_text": "Машинный перевод",
                "translation_status": "translated",
                "translation_source_hash": "hash-1",
            }],
        )
        store.save_chapter_translation_edit(
            project_source_id=source_id,
            chapter_index=1,
            translated_html="<p><b>Ручная правка</b></p>",
            translated_text="Ручная правка",
        )
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["translated_text"] == "Ручная правка"
        assert chapter["translated_html"] == "<p><b>Ручная правка</b></p>"
        assert chapter["translated_text_len"] == len("Ручная правка")
        assert chapter["translation_status"] == "edited"
    finally:
        store.close()


def test_exact_translation_selection_does_not_expand_to_range(tmp_path: Path) -> None:
    # Проверяет DB read-path для translator: выбор 1 и 3 не включает главу 2.
    store, _, source_id = _make_store(tmp_path)
    try:
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 3,
                "chapter_title": "第三章",
                "chapter_url": "https://x/3",
                "source_text": "原文三",
                "parse_status": "saved",
            }],
        )
        rows = store.list_source_chapters_by_indexes(source_id, [3, 1], require_saved=True)
        assert [row["chapter_index"] for row in rows] == [1, 3]
    finally:
        store.close()


def test_translation_qc_is_persisted_and_manual_edit_is_protected_from_retranslation(tmp_path: Path) -> None:
    # Проверяет QC invalidation для машинного текста и защиту подтверждённой ручной редакции от повторного Gemini run.
    store, _, source_id = _make_store(tmp_path)
    try:
        store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 1,
                "translated_html": "<p>Русский перевод</p>",
                "translated_text": "Русский перевод",
                "translation_status": "translated",
                "translation_source_hash": "hash-1",
            }],
        )
        qc = {"severity": "warn", "flags": ["en"], "issues": [{"key": "en", "hit": "English"}], "metrics": {"body_len": 15}}
        store.save_translation_qc(project_source_id=source_id, chapter_index=1, qc=qc)

        replaced_count = store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 1,
                "translated_html": "<p>Новый машинный перевод</p>",
                "translated_text": "Новый машинный перевод",
                "translation_status": "translated",
                "translation_source_hash": "hash-2",
            }],
        )
        machine = store.get_source_chapter(source_id, 1)
        assert replaced_count == 1, "unedited machine translation was not replaceable"
        assert machine is not None, "machine translation replacement removed chapter #1"
        assert machine["translation_qc_json"] == "{}", "new machine translation kept stale QC snapshot"

        store.save_chapter_translation_edit(
            project_source_id=source_id,
            chapter_index=1,
            translated_html="<p>Ручная версия</p>",
            translated_text="Ручная версия",
        )
        store.save_translation_qc_batch(
            project_source_id=source_id,
            qc_by_chapter_index={1: {"severity": "ok", "flags": [], "issues": [], "metrics": {}}},
        )
        edited = store.get_source_chapter(source_id, 1)
        assert edited is not None, "manual edit removed translated chapter #1"
        assert edited["translation_status"] == "edited", edited
        assert str(edited["translation_edited_at"] or ""), "manual edit did not get durable protection marker"

        skipped = store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 1,
                "translated_html": "<p>Машина пытается затереть правку</p>",
                "translated_text": "Машина пытается затереть правку",
                "translation_status": "translated",
                "translation_source_hash": "hash-3",
            }],
        )
        store.mark_translation_failed(project_source_id=source_id, chapter_indexes=[1], error="session failed")
        protected = store.get_source_chapter(source_id, 1)
        assert skipped == 0, "protected manual edit was counted as overwritten"
        assert protected is not None, "protected manual edit disappeared"
        assert protected["translated_text"] == "Ручная версия", protected
        assert protected["translation_status"] == "edited", protected
        assert '"severity":"ok"' in protected["translation_qc_json"], protected["translation_qc_json"]
    finally:
        store.close()



def test_donor_quality_projection_is_persisted_and_manual_edit_invalidates_it(tmp_path: Path) -> None:
    # Проверяет durable Gemini quality projection и её сброс после ручного изменения текущей версии главы.
    store, _, source_id = _make_store(tmp_path)
    try:
        saved = store.save_chapter_translations(
            project_source_id=source_id,
            translations=[{
                "chapter_index": 1,
                "translated_html": "<p>Готовый перевод</p>",
                "translated_text": "Готовый перевод",
                "translation_status": "translated",
                "translation_source_hash": "hash-q",
                "translation_quality_status": "accepted",
                "translation_quality": {"original_path": "OEBPS/chapters/chapter_000001.xhtml", "quality_status": "accepted", "revision_id": 42},
                "translation_revision_id": 42,
            }],
        )
        assert saved == 1
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["translation_quality_status"] == "accepted"
        assert chapter["translation_revision_id"] == 42
        assert '"quality_status":"accepted"' in chapter["translation_quality_json"]

        store.save_chapter_translation_edit(
            project_source_id=source_id,
            chapter_index=1,
            translated_html="<p>Ручная версия</p>",
            translated_text="Ручная версия",
        )
        edited = store.get_source_chapter(source_id, 1)
        assert edited is not None
        assert edited["translation_quality_status"] == ""
        assert edited["translation_quality_json"] == "{}"
        assert edited["translation_revision_id"] == 0
    finally:
        store.close()
