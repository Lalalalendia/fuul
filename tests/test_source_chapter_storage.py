from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.sources.parsers.chapter_storage import map_parse_pages_to_toc, unpack_page


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    # Создаёт тестовый Rulate-проект и source-привязку для проверки хранения глав.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="owner", site_user_id=1001)
    project_id = store.add_project(
        rulate_book_id=150269,
        rulate_url="https://tl.rulate.ru/book/150269",
        title_ru="Тест",
        account_id=account_id,
    )
    source_row_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://101kks.com/book/8011.html",
        domain="101kks.com",
        external_book_id="8011",
        toc_count=1123,
    )
    return store, project_id, source_row_id


def test_unpack_page_separates_title_and_body() -> None:
    # Проверяет удаление технического заголовка legacy result перед записью текста главы.
    parsed = unpack_page("=== 第1章 test ===\n\nстрока 1\nстрока 2\n\n")
    assert parsed == {"title": "第1章 test", "text": "строка 1\nстрока 2", "status": "saved", "error": ""}


def test_map_parse_pages_to_toc_keeps_chapter_identity() -> None:
    # Проверяет привязку legacy pages к chapter_index/title/url из сохранённого TOC.
    entries = [
        {"chapter_index": 1, "chapter_title": "第1章 A", "chapter_url": "https://x/1"},
        {"chapter_index": 2, "chapter_title": "第2章 B", "chapter_url": "https://x/2"},
    ]
    chapters = map_parse_pages_to_toc(entries, ["=== 第1章 A ===\n\nAAA\n\n", "=== 第2章 B ===\n\nBBB\n\n"])
    assert [(row["chapter_index"], row["chapter_url"], row["source_text"]) for row in chapters] == [
        (1, "https://x/1", "AAA"),
        (2, "https://x/2", "BBB"),
    ]


def test_project_store_upserts_source_chapters(tmp_path: Path) -> None:
    # Проверяет долговременное хранение отдельных source-глав и повторное обновление одной главы.
    store, _, source_row_id = _make_store(tmp_path)
    try:
        saved = store.save_source_chapters(
            project_source_id=source_row_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "Глава 1",
                    "chapter_url": "https://x/1",
                    "source_text": "первый текст",
                    "parse_status": "saved",
                    "parse_error": "",
                },
                {
                    "chapter_index": 2,
                    "chapter_title": "Глава 2",
                    "chapter_url": "https://x/2",
                    "source_text": "второй текст",
                    "parse_status": "saved",
                    "parse_error": "",
                },
            ],
        )
        assert saved == 2
        store.save_source_chapters(
            project_source_id=source_row_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "Глава 1",
                    "chapter_url": "https://x/1",
                    "source_text": "обновлённый текст",
                    "parse_status": "saved",
                    "parse_error": "",
                }
            ],
        )
        rows = store.list_source_chapters(source_row_id)
        assert len(rows) == 2
        assert rows[0]["source_text"] == "обновлённый текст"
        assert rows[0]["text_len"] == len("обновлённый текст")
    finally:
        store.close()


def test_source_chapter_edit_preserves_parser_original(tmp_path: Path) -> None:
    # Проверяет, что ручная правка хранится отдельно и повторный parser upsert не уничтожает её.
    store, _, source_row_id = _make_store(tmp_path)
    try:
        store.save_source_chapters(
            project_source_id=source_row_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "第1章 A",
                    "chapter_url": "https://x/1",
                    "source_text": "原文",
                    "parse_status": "saved",
                    "parse_error": "",
                }
            ],
        )
        store.save_source_chapter_edit(project_source_id=source_row_id, chapter_index=1, edited_text="手工修正版")
        chapter = store.get_source_chapter(source_row_id, 1)
        assert chapter is not None
        assert chapter["source_text"] == "原文"
        assert chapter["edited_source_text"] == "手工修正版"
        assert chapter["edited_text_len"] == len("手工修正版")
        assert chapter["edited_at"]

        store.save_source_chapters(
            project_source_id=source_row_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "第1章 A",
                    "chapter_url": "https://x/1",
                    "source_text": "重新抓取的原文",
                    "parse_status": "saved",
                    "parse_error": "",
                }
            ],
        )
        chapter = store.get_source_chapter(source_row_id, 1)
        assert chapter is not None
        assert chapter["source_text"] == "重新抓取的原文"
        assert chapter["edited_source_text"] == "手工修正版"
    finally:
        store.close()
