from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.publishing.content import prepare_chapter_for_publish


WORKER = Path("src/full_cycle_app/publishing/worker.py")


def _build_store(tmp_path: Path) -> tuple[ProjectStore, int, int, int]:
    # Создаёт минимальный проект с аккаунтом, source и двумя переведёнными главами.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="uploader", site_user_id=10)
    project_id = store.add_project(
        rulate_book_id=150269,
        rulate_url="https://tl.rulate.ru/book/150269",
        title_ru="Книга",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://101kks.com/book/1.html",
        domain="101kks.com",
        external_book_id="1",
        toc_count=2,
    )
    store.save_source_chapters(project_source_id=source_id, chapters=[
        {"chapter_index": 1, "chapter_title": "第一章", "chapter_url": "u1", "source_text": "甲", "parse_status": "saved"},
        {"chapter_index": 2, "chapter_title": "第二章", "chapter_url": "u2", "source_text": "乙", "parse_status": "saved"},
    ])
    store.save_chapter_translations(project_source_id=source_id, translations=[
        {"chapter_index": 1, "translated_html": "<h1>Глава 1. Начало</h1><p>Текст первой главы.</p>", "translated_text": "Глава 1. Начало\n\nТекст первой главы."},
        {"chapter_index": 2, "translated_html": "<p>Текст второй главы.</p>", "translated_text": "Текст второй главы."},
    ])
    return store, account_id, project_id, source_id


def test_publish_state_is_persisted_per_source_chapter(tmp_path: Path) -> None:
    # Проверяет publishing→published/failed DB-state независимо для каждой главы.
    store, _account_id, _project_id, source_id = _build_store(tmp_path)
    try:
        assert store.mark_publish_pending(project_source_id=source_id, chapter_indexes=[1, 2]) == 2
        store.mark_chapter_published(project_source_id=source_id, chapter_index=1, rulate_chapter_id=777)
        store.mark_chapter_publish_failed(project_source_id=source_id, chapter_index=2, error="boom")
        rows = {row["chapter_index"]: row for row in store.list_source_chapters(source_id)}
        assert rows[1]["publish_status"] == "published"
        assert rows[1]["rulate_chapter_id"] == 777
        assert rows[2]["publish_status"] == "failed"
        assert rows[2]["publish_error"] == "boom"
    finally:
        store.close()


def test_publisher_uses_translated_heading_as_rulate_title(tmp_path: Path) -> None:
    # Проверяет, что Chinese source title не уходит в создаваемую Rulate-главу при наличии русского heading.
    store, _account_id, _project_id, source_id = _build_store(tmp_path)
    try:
        row = store.get_source_chapter(source_id, 1)
        prepared = prepare_chapter_for_publish(row)
        assert prepared["title"] == "Глава 1. Начало"
        assert "Глава 1. Начало" not in prepared["html"]
        assert "Текст первой главы" in prepared["html"]
    finally:
        store.close()


def test_visual_uploader_preserves_proven_rulate_browser_sequence() -> None:
    # Фиксирует proven donor selectors/waits/retry, которые нельзя менять при интеграции full-cycle UI.
    text = WORKER.read_text(encoding="utf-8")
    for token in (
        "/book/{self.book_id_site}/0/edit",
        "#Chapter_title",
        "#Chapter_status",
        "#TextSource_text",
        "#set_translate",
        "button.btn.save",
        "div.tools > a.edit[title='Редактировать перевод']",
        ".cke_wysiwyg_frame",
        "#sendTranslate",
        "td.t > div > div.text",
        "max_queue_retries = 1",
        "queue.append(ch)",
    ):
        assert token in text


def test_remote_chapter_id_is_persisted_before_terminal_publish(tmp_path: Path) -> None:
    # create OK -> edit/save fail must keep the remote ID for the queued/manual retry.
    store, _account_id, _project_id, source_id = _build_store(tmp_path)
    try:
        assert store.mark_publish_pending(project_source_id=source_id, chapter_indexes=[1]) == 1
        store.mark_chapter_remote_created(
            project_source_id=source_id,
            chapter_index=1,
            rulate_chapter_id=31818597,
        )
        row = store.get_source_chapter(source_id, 1)
        assert row["publish_status"] == "publishing"
        assert row["rulate_chapter_id"] == 31818597

        store.mark_chapter_publish_failed(
            project_source_id=source_id,
            chapter_index=1,
            error="temporary editor failure",
        )
        failed = store.get_source_chapter(source_id, 1)
        assert failed["publish_status"] == "failed"
        assert failed["rulate_chapter_id"] == 31818597

        prepared = prepare_chapter_for_publish(failed)
        assert prepared["rulate_chapter_id"] == 31818597
    finally:
        store.close()


def test_visual_uploader_retry_reuses_existing_remote_chapter_id() -> None:
    # Regression: retry at queue tail may edit the created ID, but must never create a second remote chapter.
    text = WORKER.read_text(encoding="utf-8")
    assert 'chapter_created = pyqtSignal(int, int)' in text
    assert 'ch.get("_remote_chapter_id") or ch.get("rulate_chapter_id") or 0' in text
    assert 'ch["_remote_chapter_id"] = int(chapter_id)' in text
    assert 'ch["rulate_chapter_id"] = int(chapter_id)' in text
    assert 'open_existing_chapter(chapter_id)' in text
    assert '♻️ Переиспользую созданную главу ID=' in text
    # The create call is confined to the no-existing-ID branch.
    existing_branch = text.index('if existing_chapter_id > 0:')
    else_branch = text.index('else:', existing_branch)
    create_call = text.index('chapter_id = create_chapter(title)', existing_branch)
    assert create_call > else_branch
