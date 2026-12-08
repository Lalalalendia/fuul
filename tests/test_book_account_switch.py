"""The access account belongs to the book; it does not own local chapters."""
from pathlib import Path
import sqlite3

import pytest

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.books.account_binding import snapshot_before_account_change


def _project(tmp_path: Path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    a = store.add_account(login="first", site_user_id=1001)
    b = store.add_account(login="second", site_user_id=1002)
    pid = store.add_project(
        rulate_book_id=123456, rulate_url="https://tl.rulate.ru/book/123456",
        title_ru="Старая книга", account_id=a,
    )
    sid = store.add_or_update_source(
        project_id=pid, source_book_id=7,
        source_url="https://example.org/novel/7", domain="example.org",
        external_book_id="7", toc_count=1,
    )
    store.save_source_chapters(project_source_id=sid, chapters=[
        {"chapter_index": 1, "chapter_title": "第1章", "chapter_url": "https://example.org/novel/7/1",
         "source_text": "中文", "parse_status": "saved"},
    ])
    store.save_chapter_translations(project_source_id=sid, translations=[
        {"chapter_index": 1, "translated_text": "Русский текст", "translated_html": "<p>Русский текст</p>"},
    ])
    return store, a, b, pid, sid


def _chapter(rid: int):
    return {
        "rulate_chapter_id": rid,
        "chapter_number": 1,
        "chapter_title": "Глава 1",
        "chapter_url": f"https://tl.rulate.ru/book/123456/{rid}",
    }


def test_account_switch_preserves_project_source_translation_and_remote_book(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(pid, [_chapter(4242)])
        store.mark_chapter_published(project_source_id=sid, chapter_index=1, rulate_chapter_id=4242)
        before = store.get_source_chapter(sid, 1)
        before_rulate = store.list_rulate_chapters(pid)
        backup = snapshot_before_account_change(store)
        with sqlite3.connect(backup) as conn:
            assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT account_id FROM projects WHERE id=?", (pid,)).fetchone()[0] == first
        assert store.change_project_account(pid, second, expected_account_id=first) is True
        project = store.get_project(pid)
        assert (project["id"], project["rulate_book_id"], project["account_id"]) == (pid, 123456, second)
        assert store.get_source_chapter(sid, 1) == before
        assert store.list_rulate_chapters(pid) == before_rulate
        assert [x["id"] for x in store.list_projects(second)] == [pid]
        assert not store.list_projects(first)
        assert store.change_project_account(pid, second, expected_account_id=second) is False
    finally:
        store.close()


def test_remote_toc_after_account_change_controls_published_state(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(pid, [_chapter(4242)])
        store.mark_chapter_published(project_source_id=sid, chapter_index=1, rulate_chapter_id=4242)
        store.change_project_account(pid, second, expected_account_id=first)
        assert store.get_source_chapter(sid, 1)["publish_status"] == "published"
        # The chapter is still on the *book*: changing account must not reset it.
        store.replace_rulate_chapter_snapshot(pid, [_chapter(4242)])
        assert store.get_source_chapter(sid, 1)["publish_status"] == "published"
        # Now the website's TOC is confirmed to no longer contain that chapter.
        store.replace_rulate_chapter_snapshot(pid, [])
        row = store.get_source_chapter(sid, 1)
        assert row["publish_status"] != "published"
        assert row["translated_text"] == "Русский текст"
        assert row["rulate_chapter_id"] == 0
        assert store.list_rulate_rescued_chapters(pid)[0]["rulate_chapter_id"] == 4242
    finally:
        store.close()


def test_conflicting_selection_unknown_account_and_stale_list_do_not_change_project(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        for account, expected, error in [
            (9999, first, "Rulate-аккаунт не найден"),
            (second, 9999, "Аккаунт проекта изменился"),
            (0, first, "Выберите существующий проект"),
        ]:
            with pytest.raises(ValueError, match=error):
                store.change_project_account(pid, account, expected_account_id=expected)
        assert store.get_project(pid)["account_id"] == first
    finally:
        store.close()


def test_switch_rejected_during_active_publishing(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        assert store.mark_publish_pending(project_source_id=sid, chapter_indexes=[1]) == 1
        with pytest.raises(ValueError, match="незавершённая отправка"):
            store.change_project_account(pid, second, expected_account_id=first)
        assert store.get_project(pid)["account_id"] == first
    finally:
        store.close()


def test_switch_rejected_during_running_project_status(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        store.set_state(pid, stage="publisher", status="publish_running")
        with pytest.raises(ValueError, match="завершите текущую операцию"):
            store.change_project_account(pid, second, expected_account_id=first)
    finally:
        store.close()


def test_switch_persists_across_restart_without_new_tables_or_moved_text(tmp_path):
    store, first, second, pid, sid = _project(tmp_path)
    try:
        store.change_project_account(pid, second, expected_account_id=first)
        with sqlite3.connect(store.db_path) as db:
            before_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        store.close()
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        assert store.get_project(pid)["account_id"] == second
        assert store.get_source_chapter(sid, 1)["translated_text"] == "Русский текст"
        with sqlite3.connect(store.db_path) as db:
            after_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert before_tables == after_tables
    finally:
        store.close()


def test_automatic_account_catalog_scans_never_archive_book_projects():
    files = (
        "src/full_cycle_app/rulate/account_sync.py",
        "src/full_cycle_app/accounts/ui/books.py",
        "src/full_cycle_app/ui/main_window/full_sync.py",
    )
    for source in files:
        assert ".archive_account_books_missing_from_catalog(" not in Path(source).read_text()


def test_primary_book_tab_exposes_account_and_remote_toc_operations():
    ui = Path("src/full_cycle_app/books/ui.py").read_text()
    shell = Path("src/full_cycle_app/ui/main_window/shell.py").read_text()
    assert "Назначить аккаунт Rulate…" in ui
    assert "change_project_account(" in ui
    assert "snapshot_before_account_change(" in ui
    assert "account_change_blocker=self._project_delete_block_reason" in shell
    assert "sync_rulate=self._sync_rulate_toc" in shell
