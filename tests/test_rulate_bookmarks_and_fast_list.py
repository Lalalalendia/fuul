"""Offline regression: Rulate bookmark counts and cheap account switching."""
from __future__ import annotations

from pathlib import Path

import pytest

from full_cycle_app.rulate.book_snapshot import (
    extract_rulate_bookmark_count_from_html,
    parse_rulate_bookmark_count,
    collect_rulate_book_page_snapshot,
)
from full_cycle_app.rulate.metadata_export import build_account_metadata_export
from full_cycle_app.storage.store import ProjectStore


@pytest.mark.parametrize("label,expected", [
    ("6 чел. (в избранном - 0)", 6),
    ("0 чел. (в избранном - 0)", 0),
    ("1 234 чел. (в избранном - 99)", 1234),
    ("2\u202f345 чел.", 2345),
    ("6 пользователей", 6),
    ("(в избранном - 4)", None),
    ("", None),
])
def test_parse_bookmarks_does_not_take_favorites_number(label, expected):
    assert parse_rulate_bookmark_count(label) == expected


def test_html_extraction_excludes_advertisements_and_supports_zero():
    assert extract_rulate_bookmark_count_from_html('''
        <div class="recommendations"><dl class="info"><dt>В закладках:</dt><dd>999 чел.</dd></dl></div>
        <div id="Info"><dl class="info">
            <dt>Состояние перевода:</dt><dd>текст с китайского на русский</dd>
            <dt>Создан:</dt><dd>раньше</dd>
            <dt>В закладках:</dt><dd>6 чел. (в избранном - 0)</dd>
        </dl></div>
    ''') == 6
    assert extract_rulate_bookmark_count_from_html(
        '<div id="Info"><dl class="info"><dt>В закладках:</dt><dd>0 чел. (в избранном - 7)</dd></dl></div>'
    ) == 0
    assert extract_rulate_bookmark_count_from_html(
        '<div id="Info"><dl class="info"><dt>Просмотров:</dt><dd>999</dd></dl></div>'
    ) is None
    assert extract_rulate_bookmark_count_from_html(
        '<div id="Info"><p>Загрузка...</p></div>'
    ) is None
    assert extract_rulate_bookmark_count_from_html(
        '<div class="ads"><dl class="info"><dt>В закладках:</dt><dd>500 чел.</dd></dl></div>'
        '<div id="Info"><p>Книга без закладок</p></div>'
    ) is None


def _new_store(path: Path):
    store = ProjectStore(path)
    aid = store.add_account(login="Bookmark test", site_user_id=70122)
    pid = store.add_project(
        account_id=aid, rulate_book_id=911111,
        rulate_url="https://tl.rulate.ru/book/911111", title_ru="Первая книга",
    )
    return store, aid, pid


def _toc(*ids):
    return [
        {"toc_order": i, "rulate_chapter_id": rid,
         "chapter_title": f"Глава {i}", "chapter_url": f"https://tl.rulate.ru/book/911111/{rid}"}
        for i, rid in enumerate(ids, 1)
    ]


def test_bookmark_snapshot_persists_and_table_row_is_up_to_date(tmp_path):
    store, aid, pid = _new_store(tmp_path / "db.sqlite3")
    try:
        assert store.list_projects(aid)[0]["rulate_bookmark_count"] is None
        store.replace_rulate_chapter_snapshot(pid, _toc(11, 12), bookmark_count=6)
        row = store.list_projects(aid)[0]
        assert row["rulate_bookmark_count"] == 6
        assert row["rulate_bookmark_checked_at"]
        assert row["rulate_local_total_count"] == 2
        assert row["rulate_synced_chapter_count"] == 0
        assert store.get_project_list_row(pid)["rulate_bookmark_count"] == 6

        # Page can be unavailable; missing values must not destroy the last good snapshot.
        store.replace_rulate_chapter_snapshot(pid, _toc(11, 12), bookmark_count=None)
        assert store.list_projects(aid)[0]["rulate_bookmark_count"] == 6

        # Metadata collection can run without TOC. Verified zero is distinct from unknown.
        store.update_rulate_book_taxonomy(pid, bookmark_count=0)
        assert store.list_projects(aid)[0]["rulate_bookmark_count"] == 0
        assert store.rulate_sync_counts(pid)["total"] == 2
        payload = build_account_metadata_export(store, aid)
        assert payload["books"][0]["bookmark_count"] == 0
        assert payload["books"][0]["bookmark_checked_at"]

        with pytest.raises(ValueError, match="отрицательным"):
            store.update_rulate_book_taxonomy(pid, bookmark_count=-1)
        with pytest.raises(ValueError, match="отрицательным"):
            store.replace_rulate_chapter_snapshot(pid, _toc(11, 12), bookmark_count=-1)
    finally:
        store.close()


def test_fast_main_list_summary_stays_correct_after_fetch_and_remove(tmp_path):
    store, aid, pid = _new_store(tmp_path / "summary.sqlite3")
    try:
        store.replace_rulate_chapter_snapshot(pid, _toc(11, 12, 13))
        store.apply_rulate_text_sync_batch(pid, successes=[(11, "<p>first</p>"), (12, "<p>second</p>")])
        row = store.list_projects(aid)[0]
        assert (row["rulate_local_total_count"], row["rulate_synced_chapter_count"]) == (3, 2)
        store.mark_rulate_chapter_text_failed(pid, 12, "Failed")
        assert store.get_project_list_row(pid)["rulate_synced_chapter_count"] == 1
        store.replace_rulate_chapter_snapshot(pid, _toc(11, 13))
        row = store.list_projects(aid)[0]
        assert (row["rulate_local_total_count"], row["rulate_synced_chapter_count"]) == (2, 1)
    finally:
        store.close()


def test_existing_summary_version_one_is_migrated_once(tmp_path):
    path = tmp_path / "upgrade.sqlite3"
    store, aid, pid = _new_store(path)
    store.replace_rulate_chapter_snapshot(pid, _toc(11, 12))
    store.save_rulate_chapter_text(pid, 11, "<p>Existing downloaded chapter</p>")
    # Simulate a DB written by the previous shipped version.
    with store._lock:
        store._conn.execute("UPDATE project_runtime_summary SET summary_version = 1, rulate_local_total_count = 0, rulate_synced_chapter_count = 0 WHERE project_id = ?", (pid,))
        store._conn.commit()
    store.close()
    reopened = ProjectStore(path)
    try:
        row = reopened.list_projects(aid)[0]
        assert (row["rulate_local_total_count"], row["rulate_synced_chapter_count"]) == (2, 1)
        with reopened._read_connection() as conn:
            assert conn.execute("SELECT summary_version FROM project_runtime_summary WHERE project_id = ?", (pid,)).fetchone()[0] == 2
    finally:
        reopened.close()


def test_main_list_query_does_not_recount_every_rulate_chapter_on_account_click():
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"
    repo = (root / "projects/repository.py").read_text(encoding="utf-8")
    list_query = repo.split("def list_projects(", 1)[1].split("def get_project_list_row", 1)[0]
    assert "FROM rulate_chapters" not in list_query
    assert "project_runtime_summary" in list_query
    main = (root / "ui/main_window/projects.py").read_text(encoding="utf-8")
    reload_method = main.split("def _reload_projects(", 1)[1].split("def _project_lifecycle_visible", 1)[0]
    assert "_request_account_projects_load(account_id)" in reload_method
    assert "list_projects(" not in reload_method


def test_browser_snapshot_checks_bookmarks_after_status_row():
    class FakePage:
        def __init__(self):
            self.js = ""
            self.content_calls = 0
        def evaluate(self, js):
            self.js = js
            return {"siteStatus": "в работе", "coverUrl": "", "bookmarkCount": 6, "items": [], "bookDetected": True}
        def content(self):
            self.content_calls += 1
            return '<div id="Info"><dl class="info"><dt>В закладках:</dt><dd>6 чел.</dd></dl></div>'
    page = FakePage()
    snapshot = collect_rulate_book_page_snapshot(page)
    assert snapshot["bookmarkCount"] == 6
    assert page.content_calls == 1
    assert "bookmarkCount = null" in page.js
    assert "bookmarkCount = Number(digits)" in page.js
    assert "// Other rows (including bookmarks) may follow the status row." in page.js
    assert "bookDetected = statusLabelFound || bookmarkCount !== null" in page.js
