"""Erolate migration: reuse Rulate accounts, map books, publish only confirmed links."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from full_cycle_app.erolate.core import (
    EROLATE_REF_ID, build_migration_notice, confident_matches, erolate_book_url,
    normalize_erolate_records, parse_erolate_account_url, select_target_chapter,
)
from full_cycle_app.erolate.repository import ErolateStore
from full_cycle_app.erolate.tasks import prepare_erolate_ad_tasks


def test_fixed_referral_and_ids():
    assert EROLATE_REF_ID == 326
    assert erolate_book_url(2052) == "https://erolate.org/book/2052/?ref=326"
    assert parse_erolate_account_url("https://erolate.org/users/559/stat") == 559
    with pytest.raises(ValueError):
        parse_erolate_account_url("https://tl.rulate.ru/users/559/stat")
    with pytest.raises(ValueError):
        parse_erolate_account_url("https://erolate.org.evil.test/users/559/stat")


def test_catalog_rejects_unrelated_hosts_and_duplicate_links():
    rows = normalize_erolate_records([
        {"href": "/book/2052/", "title": "Название"},
        {"href": "https://erolate.org/book/2052/", "title": "Дубликат"},
        {"href": "https://evil.test/book/3", "title": "Чужая книга"},
        {"href": "/book/999/", "title": ""},
    ])
    assert rows == [{"book_id": 2052, "title": "Название", "url": erolate_book_url(2052)}]


def test_conservative_matching_ambiguous_titles():
    old = [{"id": 11, "title_ru": "Моя книга"}, {"id": 12, "title_ru": "Другая книга"}]
    new = [{"book_id": 2052, "title": "МОЯ КНИГА"}, {"book_id": 102, "title": "Другая книга"}]
    assert {x["project_id"]: x["erolate_book_id"] for x in confident_matches(old, new)} == {11: 2052, 12: 102}
    assert confident_matches([{"id": 1, "title_ru": "Моя книга"}, {"id": 2, "title_ru": "Моя книга"}], new) == []


def test_only_matched_pool_advertised_and_own_book_first():
    html, ids = build_migration_notice(
        {"book_id": 2052},
        [{"book_id": 2052, "title": "Книга А"}, {"book_id": 2001, "title": "Книга Б"}],
    )
    assert ids == [2052, 2001]
    assert "https://erolate.org/book/2052/?ref=326" in html
    assert "https://erolate.org/book/2001/?ref=326" in html
    assert "tl.rulate.ru/book/" not in html
    with pytest.raises(ValueError):
        build_migration_notice({"book_id": 3001}, [{"book_id": 2052, "title": "А"}])


def test_free_chapter_no_paid_or_delayed():
    chapters = [
        {"rulate_chapter_id": 1, "is_paid": 0, "is_delayed": 0},
        {"rulate_chapter_id": 2, "is_paid": 1, "is_delayed": 0},
        {"rulate_chapter_id": 3, "is_paid": 0, "is_delayed": 1},
    ]
    assert select_target_chapter(chapters, "last_free")["rulate_chapter_id"] == 1
    assert select_target_chapter(chapters, "last_all")["rulate_chapter_id"] == 2


def _store(tmp_path):
    return ErolateStore(tmp_path / "projects.sqlite3")


def test_repository_account_links_are_reused_without_new_account_table(tmp_path):
    store = _store(tmp_path)
    try:
        link = store.add_link(rulate_account_id=7, erolate_user_id=559)
        assert link == store.add_link(rulate_account_id=7, erolate_user_id=559)
        assert store.get_link(link)["rulate_account_id"] == 7
        # There must be NO second credential store or new Chrome-profile mapping.
        tables = {r[0] for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "erolate_credentials" not in tables
        store.sync_books(link, [{"book_id": 2052, "title": "Моя книга"}, {"book_id": 888, "title": "Другая книга"}])
        store.set_match(link, 10, 2052)
        with pytest.raises(ValueError):
            store.set_match(link, 11, 2052)
        with pytest.raises(ValueError):
            store.sync_books(link, [])
        assert len(store.list_books(link)) == 2
        assert store.list_matches(link)[0]["url"] == erolate_book_url(2052)
    finally:
        store.close()


def test_plan_only_matching_rulate_books_and_done_status(tmp_path):
    store = _store(tmp_path)
    try:
        link = store.add_link(rulate_account_id=7, erolate_user_id=559)
        store.sync_books(link, [{"book_id": 2052, "title": "Книга А"}, {"book_id": 2001, "title": "Книга Б"}])
        store.set_match(link, 10, 2052)
        project_store = Mock()
        project_store.list_projects.return_value = [
            {"id": 10, "title_ru": "Книга А", "account_id": 7},
            {"id": 20, "title_ru": "Книга В", "account_id": 7},
        ]
        project_store.list_project_ad_chapter_targets.return_value = [
            {"rulate_chapter_id": 500, "chapter_title": "Глава 1", "chapter_url": "https://tl.rulate.ru/book/100/500",
             "is_paid": 0, "is_delayed": 0},
        ]
        plan = prepare_erolate_ad_tasks(project_store, store, link)
        assert plan["pool_size"] == 1
        assert len(plan["tasks"]) == 1
        assert plan["tasks"][0]["project_id"] == 10
        assert plan["tasks"][0]["advertised_book_ids"] == [2052]
        assert "?ref=326" in plan["tasks"][0]["html"]
        task = plan["tasks"][0]
        store.mark_ad(link_id=link, project_id=10, rulate_chapter_id=500, erolate_book_id=2052,
                      html_hash=task["html_hash"], status="done")
        assert prepare_erolate_ad_tasks(project_store, store, link)["tasks"] == []
        project_store.list_projects.assert_called_with(account_id=7)
    finally:
        store.close()


def test_gui_wiring_reuses_common_rulate_accounts():
    ui = Path(__file__).resolve().parents[1] / "src/full_cycle_app/erolate/ui.py"
    src = ui.read_text(encoding="utf-8")
    assert "self.projects.list_accounts()" in src
    assert "self.projects.get_account(account_id)" in src
    assert "AddExistingAccountDialog" in src
    assert "AddRulateAccountDialog" not in src
    assert "LoginWorker" not in src
    assert "get_shared_profile_dir" not in src  # browser workers own this reuse
    worker = Path(__file__).resolve().parents[1] / "src/full_cycle_app/erolate/browser.py"
    assert "get_shared_profile_dir(account_id, login=self.account.get(\"login\"))" in worker.read_text(encoding="utf-8")


def test_erolate_catalog_worker_uses_existing_rulate_chrome_profile(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from full_cycle_app.erolate import browser

    profile_calls = []

    def profile_for(account_id, login=None):
        profile_calls.append((account_id, login))
        return tmp_path / "existing_rulate_profile"

    class Page:
        url = "https://erolate.org/users/559/stat"
        def goto(self, url, **_kwargs):
            assert url == self.url
            return type("Response", (), {"status": 200})()
        def wait_for_timeout(self, ms):
            pass
        def evaluate(self, javascript):
            return [{"href": "/book/2052/", "title": "Моя книга"}]

    @contextmanager
    def chrome(profile, account_id, headless):
        assert profile == tmp_path / "existing_rulate_profile"
        assert account_id == 7 and headless is False
        yield None, Page()

    monkeypatch.setattr(browser, "get_shared_profile_dir", profile_for)
    monkeypatch.setattr(browser, "managed_chrome_profile", chrome)
    worker = browser.ErolateBooksWorker(
        rulate_account={"id": 7, "login": "RulateAccount"}, erolate_user_id=559,
    )
    worker.completed = Mock()
    worker.failed = Mock()
    worker.log = Mock()
    worker.run()
    assert profile_calls == [(7, "RulateAccount")]
    worker.failed.emit.assert_not_called()
    worker.completed.emit.assert_called_once_with(
        [{"book_id": 2052, "title": "Моя книга", "url": erolate_book_url(2052)}]
    )


def test_read_only_verification_requires_remote_fragment(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from full_cycle_app.erolate import browser

    class Locator:
        def count(self): return 1
    class Page:
        def goto(self, url, **kwargs):
            assert url == "https://tl.rulate.ru/book/400/500"
            return type("Response", (), {"status": 200})()
        def wait_for_timeout(self, ms): pass
        def locator(self, selector):
            assert selector == "#Tr"
            return Locator()

    @contextmanager
    def chrome(profile, account_id, headless):
        assert account_id == 7 and headless is False
        yield None, Page()

    monkeypatch.setattr(browser, "get_shared_profile_dir", lambda account_id, login=None: tmp_path)
    monkeypatch.setattr(browser, "managed_chrome_profile", chrome)
    monkeypatch.setattr(browser, "_goto_last_fragments_page_if_needed", lambda page: None)
    monkeypatch.setattr(browser, "_erolate_notice_row", lambda page: None)
    task = {"project_title": "Книга", "project_id": 1,
            "erolate_book_id": 2052, "chapter_url": "https://tl.rulate.ru/book/400/500"}
    worker = browser.ErolateVerifyWorker(rulate_account={"id": 7, "login": "RulateAccount"}, tasks=[task])
    worker.item_missing = Mock()
    worker.item_review = Mock()
    worker.item_present = Mock()
    worker.failed = Mock()
    worker.log = Mock()
    worker.completed = Mock()
    worker.run()
    worker.item_missing.emit.assert_called_once_with(task)
    worker.item_review.emit.assert_not_called()
    worker.item_present.emit.assert_not_called()
    worker.completed.emit.assert_called_once_with()
