from datetime import datetime, timezone
from pathlib import Path

from full_cycle_app.sources.monitoring import (
    chapter_url_identity,
    detected_new_chapter_count,
    failure_next_check_at,
    is_append_only_toc,
    success_next_check_at,
    toc_entries_for_storage,
    toc_snapshot,
    utc_iso,
)
from full_cycle_app.storage.store import ProjectStore


def _source(store: ProjectStore, *, lifecycle: str = "active") -> tuple[int, int]:
    account_id = store.add_account(login=f"owner-{lifecycle}", site_user_id=7001 if lifecycle == "active" else 7002)
    project_id = store.add_project(
        rulate_book_id=8001 if lifecycle == "active" else 8002,
        rulate_url=f"https://tl.rulate.ru/book/{8001 if lifecycle == 'active' else 8002}",
        title_ru="Monitor",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=31,
        source_url="https://ixdzs8.com/read/123/",
        domain="ixdzs8.com",
        external_book_id="123",
        toc_count=10,
    )
    store.set_project_lifecycle_status(project_id, lifecycle)
    return project_id, source_id


def test_monitor_due_query_only_returns_enabled_active_sources(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        active_project, active_source = _source(store, lifecycle="active")
        archived_project, archived_source = _source(store, lifecycle="archive")

        due = store.list_due_source_checks(now_utc="2026-08-24T00:00:00Z", limit=10)
        assert [row["id"] for row in due] == [active_source]
        assert due[0]["project_id"] == active_project
        assert archived_source not in {row["id"] for row in due}

        store.set_source_auto_check(active_source, False)
        assert store.list_due_source_checks(now_utc="2026-08-24T00:00:00Z", limit=10) == []

        store.set_source_auto_check(active_source, True)
        assert [row["id"] for row in store.list_due_source_checks(now_utc="2026-08-24T00:00:00Z", limit=10)] == [active_source]
        assert store.get_project(archived_project)["lifecycle_status"] == "archive"
    finally:
        store.close()


def test_monitor_success_updates_only_source_monitor_state(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id, source_id = _source(store)
        store.set_state(project_id, stage="translation", status="translated")
        before_project = store.get_project(project_id)
        store.mark_source_check_success(
            project_source_id=source_id,
            source_book_id=31,
            toc_count=13,
            toc_hash="abc",
            new_chapters=3,
            checked_at="2026-08-24T00:00:00Z",
            next_check_at="2026-08-24T06:00:00Z",
        )
        source = store.get_project_source(source_id)
        after_project = store.get_project(project_id)
        assert source["toc_count"] == 13
        assert source["last_new_chapters"] == 3
        assert source["consecutive_errors"] == 0
        assert source["next_check_at"] == "2026-08-24T06:00:00Z"
        store.mark_source_check_success(
            project_source_id=source_id,
            source_book_id=31,
            toc_count=13,
            toc_hash="abc",
            new_chapters=0,
            checked_at="2026-08-24T01:00:00Z",
            next_check_at="2026-08-24T07:00:00Z",
        )
        assert store.get_project_source(source_id)["last_new_chapters"] == 3
        assert store.list_due_source_checks(now_utc="2026-08-24T06:59:59Z", limit=10) == []
        assert [row["id"] for row in store.list_due_source_checks(now_utc="2026-08-24T07:00:00Z", limit=10)] == [source_id]
        store.mark_source_check_failure(
            project_source_id=source_id,
            error="temporary",
            checked_at="2026-08-24T02:00:00Z",
            next_check_at="2026-08-24T02:30:00Z",
            consecutive_errors=1,
        )
        assert store.get_project_source(source_id)["last_new_chapters"] == 3
        assert after_project["stage"] == before_project["stage"] == "translation"
        assert after_project["status"] == before_project["status"] == "translated"
    finally:
        store.close()



def test_pending_new_chapter_badge_accumulates_until_new_suffix_is_collected(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        _project_id, source_id = _source(store)
        store.mark_source_check_success(
            project_source_id=source_id,
            source_book_id=31,
            toc_count=13,
            toc_hash="a",
            new_chapters=3,
            checked_at="2026-08-24T00:00:00Z",
            next_check_at="2026-08-24T06:00:00Z",
        )
        store.mark_source_check_success(
            project_source_id=source_id,
            source_book_id=31,
            toc_count=15,
            toc_hash="b",
            new_chapters=2,
            checked_at="2026-08-24T06:00:00Z",
            next_check_at="2026-08-24T12:00:00Z",
        )
        assert store.get_project_source(source_id)["last_new_chapters"] == 5

        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {
                    "chapter_index": index,
                    "chapter_title": f"Chapter {index}",
                    "chapter_url": f"https://ixdzs8.com/read/123/{index}.html",
                    "source_text": f"text {index}",
                }
                for index in range(11, 16)
            ],
        )
        assert store.get_project_source(source_id)["last_new_chapters"] == 0
    finally:
        store.close()

def test_monitor_uses_chapter_url_identity_not_only_count() -> None:
    before = toc_snapshot([
        {"chapter_url": "https://ixdzs8.com/read/123/1.html"},
        {"chapter_url": "https://ixdzs8.com/read/123/2.html"},
    ])
    after = toc_snapshot([
        {"chapter_url": "https://ixdzs8.com/read/123/1.html"},
        {"chapter_url": "https://ixdzs8.com/read/123/3.html"},
    ])
    assert before.count == after.count == 2
    assert detected_new_chapter_count(before, after, previous_toc_count=2, current_toc_count=2) == 1
    assert chapter_url_identity("https://ixdzs8.com/read/123/1.html") != chapter_url_identity(
        "https://ixdzs8.com/read/123/2.html"
    )



def test_monitor_only_accepts_exact_prefix_plus_appended_chapters() -> None:
    before = toc_snapshot([
        {"chapter_url": "https://example.com/book/7/1"},
        {"chapter_url": "https://example.com/book/7/2"},
    ])
    appended = toc_snapshot([
        {"chapter_url": "https://example.com/book/7/1"},
        {"chapter_url": "https://example.com/book/7/2"},
        {"chapter_url": "https://example.com/book/7/3"},
    ])
    inserted = toc_snapshot([
        {"chapter_url": "https://example.com/book/7/1"},
        {"chapter_url": "https://example.com/book/7/1-5"},
        {"chapter_url": "https://example.com/book/7/2"},
    ])
    reordered = toc_snapshot([
        {"chapter_url": "https://example.com/book/7/2"},
        {"chapter_url": "https://example.com/book/7/1"},
    ])
    shortened = toc_snapshot([{"chapter_url": "https://example.com/book/7/1"}])

    assert is_append_only_toc(before, appended)
    assert not is_append_only_toc(before, inserted)
    assert not is_append_only_toc(before, reordered)
    assert not is_append_only_toc(before, shortened)


def test_monitor_prepares_toc_exactly_like_storage_before_mutation() -> None:
    prepared = toc_entries_for_storage([
        {"title": "Глава 1", "url": "https://example.com/1"},
        {"title": "Глава 1", "url": "https://example.com/duplicate-title"},
        {"title": "Глава 2", "url": "https://example.com/2"},
        {"title": "Глава 2 copy", "url": "https://example.com/2"},
    ])
    assert prepared == [
        {"title": "Глава 1", "url": "https://example.com/1"},
        {"title": "Глава 2", "url": "https://example.com/2"},
    ]

def test_monitor_schedule_has_jitter_and_failure_backoff() -> None:
    now = datetime(2026, 8, 24, 0, 0, tzinfo=timezone.utc)
    success = success_next_check_at(11, 6, now=now)
    assert "2026-08-24T05:45:00Z" <= success <= "2026-08-24T06:15:00Z"
    assert failure_next_check_at(1, now=now) == "2026-08-24T00:30:00Z"
    assert failure_next_check_at(2, now=now) == "2026-08-24T01:00:00Z"
    assert failure_next_check_at(3, now=now) == "2026-08-24T03:00:00Z"
    assert utc_iso(now) == "2026-08-24T00:00:00Z"


def test_monitor_ui_and_worker_keep_toc_check_isolated() -> None:
    settings = Path("src/full_cycle_app/ui/settings.py").read_text(encoding="utf-8")
    monitor = Path("src/full_cycle_app/ui/main_window/source_monitoring.py").read_text(encoding="utf-8")
    worker = Path("src/full_cycle_app/sources/parsers/batch_catalog_worker.py").read_text(encoding="utf-8")
    card = Path("src/full_cycle_app/projects/ui/card/shell.py").read_text(encoding="utf-8")

    assert 'self.tabs.addTab(self.source_monitor_page, "Обновление источников")' in settings
    assert "list_due_source_checks" in monitor
    assert "SourceCatalogBatchWorker" in monitor
    assert '"probe_only": True' in monitor
    assert "is_append_only_toc" in monitor
    assert "save_source_chapters" not in monitor
    assert "translate" not in monitor.casefold() or "_is_translation_running" in monitor
    assert '"project_source_id": int(job.get("project_source_id") or 0)' in worker
    assert 'probe_only = bool(job.get("probe_only"))' in worker
    assert 'result["toc_entries"]' in worker
    assert '"Авто"' in card

