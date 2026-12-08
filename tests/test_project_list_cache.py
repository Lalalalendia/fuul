from __future__ import annotations

import sqlite3

import pytest

from full_cycle_app.storage.store import ProjectStore


@pytest.fixture
def data(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    aid = store.add_account(login="cache", site_user_id=1)
    pid = store.add_project(account_id=aid, rulate_book_id=100, rulate_url="https://tl.rulate.ru/book/100", title_ru="Book")
    yield store, aid, pid
    store.close()


def test_warm_account_list_avoids_sql_and_does_not_share_mutable_rows(data, monkeypatch):
    store, aid, pid = data
    first = store.list_projects(aid)
    assert store.get_cached_project_rows(aid) is not None
    def unexpected_sql():
        raise AssertionError("Warm account switch must not query SQLite")
    monkeypatch.setattr(store, "_read_connection", unexpected_sql)
    first[0]["title_ru"] = "Changed only by the caller"
    second = store.list_projects(aid)
    assert second[0]["title_ru"] == "Book"
    second[0]["translator_hover_members"] = ({"login": "injected"},)
    assert store.list_projects(aid)[0].get("translator_hover_members") != second[0]["translator_hover_members"]


def test_local_write_and_external_commit_invalidate_cached_rows(data):
    store, aid, pid = data
    store.list_projects(aid)
    store.set_project_lifecycle_status(pid, "archive")
    assert store.get_cached_project_rows(aid) is None
    assert store.list_projects(aid)[0]["lifecycle_status"] == "archive"
    with sqlite3.connect(store.db_path) as other:
        other.execute("UPDATE projects SET title_ru = 'External edit' WHERE id = ?", (pid,))
    assert store.get_cached_project_rows(aid) is None
    assert store.list_projects(aid)[0]["title_ru"] == "External edit"


def test_cache_is_bounded_and_no_account_cannot_reuse_orphans(data):
    store, aid, pid = data
    store.list_projects(0)
    assert store.get_cached_project_rows(-1) is None
    for account in range(20):
        store.list_projects(account)
    assert len(store._project_list_cache) <= store._PROJECT_CACHE_ACCOUNTS
    store._PROJECT_CACHE_ROWS = 0
    store._project_list_cache.clear()
    store.list_projects(aid)
    assert store.get_cached_project_rows(aid) is None


def test_covering_indexes_keep_counts_correct_after_changes(data):
    store, aid, pid = data
    sid = store.add_or_update_source(project_id=pid, source_book_id=1, source_url="https://example.test/1", domain="example.test", external_book_id="1", toc_count=2)
    store.save_source_chapters(project_source_id=sid, chapters=[
        {"chapter_index": n, "source_text": "text", "parse_status": "saved"} for n in (1, 2, 3)
    ])
    store.save_chapter_translations(project_source_id=sid, translations=[
        {"chapter_index": n, "translated_html": "<p>translation</p>", "translated_text": "translation"} for n in (1, 2, 3)
    ])
    store.replace_rulate_chapter_snapshot(pid, [
        {"rulate_chapter_id": 10, "chapter_url": "https://tl.rulate.ru/book/100/10"},
        {"rulate_chapter_id": 11, "chapter_url": "https://tl.rulate.ru/book/100/11"},
    ])
    store.save_rulate_chapter_text(pid, 10, "<p>Saved</p>")
    row = store.list_projects(aid)[0]
    assert (row["translated_chapter_count"], row["rulate_local_total_count"], row["rulate_synced_chapter_count"]) == (2, 2, 1)
    store.mark_rulate_chapter_deleted(pid, 10)
    row = store.list_projects(aid)[0]
    assert (row["rulate_local_total_count"], row["rulate_synced_chapter_count"]) == (1, 0)
    plan = store._conn.execute("EXPLAIN QUERY PLAN SELECT COUNT(*), SUM(CASE WHEN sync_status = 'synced' AND text_len > 0 THEN 1 ELSE 0 END) FROM rulate_chapters WHERE project_id=?", (pid,)).fetchall()
    assert any("COVERING INDEX idx_rulate_chapters_list_cover" in str(item[3]) for item in plan)
