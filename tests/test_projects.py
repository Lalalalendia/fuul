from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def test_project_store_registers_rulate_project_and_source(tmp_path: Path) -> None:
    # Проверяет корневую модель Project=Rulate book и отдельную source-привязку.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="owner", site_user_id=1001)
        project_id = store.add_project(
            rulate_book_id=150269,
            rulate_url="https://tl.rulate.ru/book/150269",
            title_ru="Бэтмен разрушил мой план разбогатеть",
            account_id=account_id,
            rulate_chapter_count=59,
        )
        store.add_or_update_source(
            project_id=project_id,
            source_book_id=1,
            source_url="https://101kks.com/book/8011.html",
            domain="101kks.com",
            external_book_id="8011",
            toc_count=1123,
            chrome_exe=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            profile_dir=r"D:\full_cycle_app\data\china_scan_profile",
        )

        project = store.get_project(project_id)
        assert project is not None
        assert project["rulate_book_id"] == 150269
        assert project["rulate_chapter_count"] == 59
        assert project["stage"] == "source"
        assert project["status"] == "toc_ready"

        sources = store.list_sources(project_id)
        assert len(sources) == 1
        assert sources[0]["source_book_id"] == 1
        assert sources[0]["toc_count"] == 1123
        assert sources[0]["chrome_exe"].endswith("chrome.exe")
        assert sources[0]["profile_dir"].endswith("china_scan_profile")
    finally:
        store.close()


def test_project_store_list_projects_exposes_primary_source_count(tmp_path: Path) -> None:
    # Проверяет проекцию source TOC для главной таблицы проектов.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="owner", site_user_id=1002)
        project_id = store.add_project(
            rulate_book_id=10,
            rulate_url="https://tl.rulate.ru/book/10",
            title_ru="Тест",
            account_id=account_id,
        )
        store.add_or_update_source(
            project_id=project_id,
            source_book_id=7,
            source_url="https://101kks.com/book/8.html",
            domain="101kks.com",
            external_book_id="8",
            toc_count=321,
        )
        rows = store.list_projects()
        assert rows[0]["source_chapter_count"] == 321
    finally:
        store.close()


def test_project_store_list_projects_counts_current_translations_from_source(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="translation-owner", site_user_id=1003)
        project_id = store.add_project(
            rulate_book_id=11,
            rulate_url="https://tl.rulate.ru/book/11",
            title_ru="Translation progress",
            account_id=account_id,
        )
        source_id = store.add_or_update_source(
            project_id=project_id,
            source_book_id=8,
            source_url="https://101kks.com/book/9.html",
            domain="101kks.com",
            external_book_id="9",
            toc_count=4,
        )
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {"chapter_index": index, "chapter_title": f"Chapter {index}", "chapter_url": f"https://x/{index}", "source_text": f"source-{index}", "parse_status": "saved"}
                for index in range(1, 5)
            ],
        )
        store.save_chapter_translations(
            project_source_id=source_id,
            translations=[
                {"chapter_index": 1, "translated_html": "<p>one</p>", "translated_text": "one", "translation_status": "translated"},
                {"chapter_index": 2, "translated_html": "<p>two</p>", "translated_text": "two", "translation_status": "translated"},
                {"chapter_index": 3, "translated_html": "<p>three</p>", "translated_text": "three", "translation_status": "translated"},
            ],
        )
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{"chapter_index": 3, "chapter_title": "Chapter 3", "chapter_url": "https://x/3", "source_text": "source-3-updated", "parse_status": "saved"}],
        )

        row = store.list_projects()[0]
        single_row = store.get_project_list_row(project_id)
        assert row["source_chapter_count"] == 4
        assert row["translated_chapter_count"] == 2
        assert single_row is not None
        assert single_row["translated_chapter_count"] == 2
    finally:
        store.close()


def test_project_store_bulk_delete_projects(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="bulk-owner", site_user_id=2001)
        first = store.add_project(
            rulate_book_id=201,
            rulate_url="https://tl.rulate.ru/book/201",
            title_ru="Первая",
            account_id=account_id,
        )
        second = store.add_project(
            rulate_book_id=202,
            rulate_url="https://tl.rulate.ru/book/202",
            title_ru="Вторая",
            account_id=account_id,
        )
        third = store.add_project(
            rulate_book_id=203,
            rulate_url="https://tl.rulate.ru/book/203",
            title_ru="Третья",
            account_id=account_id,
        )
        store.add_or_update_source(
            project_id=first,
            source_book_id=21,
            source_url="https://101kks.com/book/21.html",
            domain="101kks.com",
            external_book_id="21",
            toc_count=10,
        )

        deleted = store.delete_projects([first, second, first, 0])

        assert deleted == 2
        assert store.get_project(first) is None
        assert store.get_project(second) is None
        assert store.get_project(third) is not None
        assert store.list_sources(first) == []
    finally:
        store.close()
