from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.source_discovery_utils import (
    normalize_alt_titles,
    normalize_source_url,
    sort_projects_by_rulate_id_desc,
    source_domain,
)


def test_source_discovery_helpers():
    assert normalize_source_url(" https://101kks.com/book/42.html ") == "https://101kks.com/book/42.html"
    assert normalize_source_url("javascript:alert(1)") == ""
    assert source_domain("https://www.101kks.com/book/42.html") == "101kks.com"
    assert normalize_alt_titles([" 人在美漫，每周一个新身份 ", "", "人在美漫，每周一个新身份", "  Foo   Bar  "]) == [
        "人在美漫，每周一个新身份",
        "Foo Bar",
    ]
    projects = [
        {"id": 1, "rulate_book_id": 100},
        {"id": 2, "rulate_book_id": 250},
        {"id": 3, "rulate_book_id": 175},
    ]
    assert [row["rulate_book_id"] for row in sort_projects_by_rulate_id_desc(projects)] == [250, 175, 100]


def test_project_store_persists_source_discovery(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="demo", site_user_id=6578)
        project_id = store.add_project(
            rulate_book_id=100045,
            rulate_url="https://tl.rulate.ru/book/100045",
            title_ru="Книга",
            account_id=account_id,
        )
        store.save_rulate_source_discovery(
            account_id=account_id,
            project_id=project_id,
            rulate_book_id=100045,
            source_url="https://www.101kks.com/book/42031.html",
            alt_titles=[
                "人在美漫，每周一个新身份",
                "I'm at American Comics, A New Identity Every Week",
                "人在美漫，每周一个新身份",
            ],
            scan_status="found",
        )
        row = store.get_rulate_source_discovery_for_project(project_id)
        assert row is not None
        assert row["source_url"] == "https://www.101kks.com/book/42031.html"
        assert row["source_domain"] == "101kks.com"
        assert row["scan_status"] == "found"
        assert row["alt_titles"] == [
            "人在美漫，每周一个新身份",
            "I'm at American Comics, A New Identity Every Week",
        ]

        # UPSERT must replace the previous scan rather than duplicate it.
        store.save_rulate_source_discovery(
            account_id=account_id,
            project_id=project_id,
            rulate_book_id=100045,
            source_url="",
            alt_titles=["人在美漫，每周一个新身份"],
            scan_status="empty_source",
        )
        rows = store.list_rulate_source_discovery(account_id)
        assert len(rows) == 1
        assert rows[0]["scan_status"] == "empty_source"
        assert rows[0]["source_url"] == ""
        assert rows[0]["alt_titles"] == ["人在美漫，每周一个新身份"]
    finally:
        store.close()


def test_project_list_exposes_discovered_source_and_bulk_toc_candidates(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="demo", site_user_id=6578)
        project_id = store.add_project(
            rulate_book_id=200001,
            rulate_url="https://tl.rulate.ru/book/200001",
            title_ru="Книга с источником",
            account_id=account_id,
        )
        store.save_rulate_source_discovery(
            account_id=account_id,
            project_id=project_id,
            rulate_book_id=200001,
            source_url="https://101kks.com/book/42031.html",
            alt_titles=["Alt"],
            scan_status="found",
        )

        projects = store.list_projects(account_id)
        assert len(projects) == 1
        assert projects[0]["source_domain_display"] == "101kks.com"
        assert projects[0]["source_url_display"] == "https://101kks.com/book/42031.html"
        assert projects[0]["source_discovery_status"] == "found"

        queue = store.list_source_toc_candidates(account_id)
        assert len(queue) == 1
        assert queue[0]["project_id"] == project_id
        assert queue[0]["rulate_book_id"] == 200001
        assert queue[0]["source_domain"] == "101kks.com"
        assert queue[0]["source_url"] == "https://101kks.com/book/42031.html"
    finally:
        store.close()


def test_discovered_source_is_visible_before_toc_binding(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="demo", site_user_id=6578)
        project_id = store.add_project(
            rulate_book_id=200777,
            rulate_url="https://tl.rulate.ru/book/200777",
            title_ru="Найденный источник",
            account_id=account_id,
        )
        store.save_rulate_source_discovery(
            account_id=account_id,
            project_id=project_id,
            rulate_book_id=200777,
            source_url="https://101kks.com/book/777.html",
            scan_status="found",
        )
        sources = store.list_sources(project_id)
        assert len(sources) == 1
        assert sources[0]["source_url"] == "https://101kks.com/book/777.html"
        assert sources[0]["source_book_id"] == 0
        assert sources[0]["discovered_only"] == 1
    finally:
        store.close()
