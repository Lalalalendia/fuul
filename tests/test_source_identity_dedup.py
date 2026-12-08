from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.sources.urls import normalize_source_url, source_url_identity


def _make_project(store: ProjectStore) -> int:
    # Создаёт один проект для проверки URL identity без зависимости от UI.
    account_id = store.add_account(login="owner", site_user_id=7001)
    return store.add_project(
        rulate_book_id=170001,
        rulate_url="https://tl.rulate.ru/book/170001",
        title_ru="Тест",
        account_id=account_id,
    )


def test_ixdzs_source_url_identity_collapses_www_scheme_slash_and_chapter_url() -> None:
    # Проверяет единый identity для вариантов одной ixdzs8-книги.
    variants = [
        "http://www.ixdzs8.com/read/539129",
        "https://ixdzs8.com/read/539129/",
        "https://www.ixdzs8.com/read/539129/p25.html",
    ]

    assert {source_url_identity(value) for value in variants} == {"ixdzs8.com/read/539129"}
    assert normalize_source_url(variants[-1]) == "https://ixdzs8.com/read/539129/"


def test_project_sources_hide_legacy_duplicate_and_keep_populated_toc_row(tmp_path: Path) -> None:
    # Проверяет, что старый URL-дубль не создаёт вторую строку и не скрывает уже собранный TOC.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        with store._lock:
            store._conn.execute(
                """
                INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id, toc_count, is_primary)
                VALUES (?, 10, ?, 'ixdzs8.com', '539129', 0, 1)
                """,
                (project_id, "http://www.ixdzs8.com/read/539129"),
            )
            store._conn.execute(
                """
                INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id, toc_count, is_primary)
                VALUES (?, 11, ?, 'ixdzs8.com', '539129', 457, 0)
                """,
                (project_id, "https://ixdzs8.com/read/539129/"),
            )
            store._conn.commit()

        rows = store.list_sources(project_id)

        assert len(rows) == 1
        assert rows[0]["source_book_id"] == 11
        assert rows[0]["toc_count"] == 457
        projects = store.list_projects()
        assert projects[0]["source_chapter_count"] == 457
    finally:
        store.close()


def test_add_or_update_source_reuses_equivalent_ixdzs_row(tmp_path: Path) -> None:
    # Проверяет отсутствие нового stored source при повторном добавлении URL-варианта той же книги.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        first = store.add_or_update_source(
            project_id=project_id,
            source_book_id=10,
            source_url="http://www.ixdzs8.com/read/539129",
            domain="ixdzs8.com",
            external_book_id="539129",
            toc_count=10,
        )
        second = store.add_or_update_source(
            project_id=project_id,
            source_book_id=11,
            source_url="https://ixdzs8.com/read/539129/p1.html",
            domain="ixdzs8.com",
            external_book_id="539129",
            toc_count=457,
        )

        assert second == first
        rows = store.list_sources(project_id)
        assert len(rows) == 1
        assert rows[0]["source_url"] == "https://ixdzs8.com/read/539129/"
        assert rows[0]["toc_count"] == 457
    finally:
        store.close()



def test_file_source_url_is_valid_and_has_stable_identity(tmp_path: Path) -> None:
    # TXT/EPUB importers persist Path.as_uri(); project source normalization must keep it valid.
    source_file = tmp_path / "local book.txt"
    source_file.write_text("chapter", encoding="utf-8")
    file_url = source_file.resolve().as_uri()

    assert normalize_source_url(f"  {file_url}#ignored-fragment  ") == file_url
    assert source_url_identity(file_url) == file_url
    assert normalize_source_url("file://") == ""


def test_add_or_update_source_accepts_local_file_uri(tmp_path: Path) -> None:
    # Regression: choosing TXT/EPUB used to fail with "Некорректная привязка source к проекту".
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        source_file = tmp_path / "book.txt"
        source_file.write_text("chapter", encoding="utf-8")
        file_url = source_file.resolve().as_uri()

        first = store.add_or_update_source(
            project_id=project_id,
            source_book_id=101,
            source_url=file_url,
            domain="file",
            external_book_id="txt-source-id",
            toc_count=12,
        )
        second = store.add_or_update_source(
            project_id=project_id,
            source_book_id=101,
            source_url=f"{file_url}#local-ui-fragment",
            domain="file",
            external_book_id="txt-source-id",
            toc_count=12,
        )

        assert second == first
        rows = store.list_sources(project_id)
        assert len(rows) == 1
        assert rows[0]["source_url"] == file_url
        assert rows[0]["domain"] == "file"
        assert rows[0]["external_book_id"] == "txt-source-id"
    finally:
        store.close()
