"""Manager regression tests; no live Boosty account or PyQt6 required."""
from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3

import pytest

from full_cycle_app.boosty.browser import (
    BoostyDomError, BoostyPublishUncertainError, BoostyWebClient,
)
from full_cycle_app.boosty.manager import canonical_boosty_post_url, compact_chapter_ranges
from full_cycle_app.boosty.service import BoostyPlanningService
from full_cycle_app.storage.store import ProjectStore


URL1 = "https://boosty.to/ranobemen/posts/935cced7-fcaa-481c-9724-8efcf043267a"
URL2 = "https://boosty.to/ranobemen/posts/c2f62fa2-19e7-4fa7-9b6a-8047e236e99d"


def seed(tmp_path, *, chapters=4):
    store = ProjectStore(tmp_path / "test.sqlite3")
    with store._lock, store._conn:
        cursor = store._conn.execute(
            "INSERT INTO projects(rulate_book_id,rulate_url,title_ru) VALUES (777,'https://tl.rulate.ru/book/777','Книга 777')"
        )
        pid = int(cursor.lastrowid)
        cursor = store._conn.execute(
            """INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count)
               VALUES (?, 1, 'https://example.org/1', 'example.org', 'book', ?)""", (pid, chapters)
        )
        source_id = int(cursor.lastrowid)
        for index in range(1, chapters + 1):
            title = f"Глава {index}"
            body = "Текст главы. " * 7
            store._conn.execute(
                """INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,
                   translated_text,translated_text_len,translated_html,translation_status)
                   VALUES(?,?,?,?,?,?,'edited')""",
                (source_id, index, title, f"{title}\n\n{body}", len(body), f"<h2>{title}</h2><p>{body}</p>"),
            )
    account = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "chrome")
    return store, pid, source_id, account["id"]


def plan(store, pid, account_id, start, part, *, when=None):
    service = BoostyPlanningService(store)
    generated = service.preview_project(
        project_id=pid, account_id=account_id, start_chapter_index=start,
        first_part_number=part, first_publish_at=when or datetime(2031, 1, 1, 18),
        interval_days=1, subscription_level_id=None, access_mode="public", char_limit=90_000,
    )
    return service, generated


def test_url_rejects_redirects_foreign_hosts_and_wrong_creator():
    assert canonical_boosty_post_url(URL1 + "?from=app", creator_slug="ranobemen") == URL1
    for url in (
        "http://boosty.to/ranobemen/posts/935cced7-fcaa-481c-9724-8efcf043267a",
        "https://boosty.to/ranobemen/new-post",
        "https://boosty.to/login", "https://evil.example/ranobemen/posts/935cced7-fcaa-481c-9724-8efcf043267a",
        "https://boosty.to/boosty/posts/935cced7-fcaa-481c-9724-8efcf043267a",
    ):
        with pytest.raises(ValueError):
            canonical_boosty_post_url(url, creator_slug="ranobemen")
    assert compact_chapter_ranges([4, 3, 1, 9, 10, 10]) == "1, 3–4, 9–10"


def test_book_inventory_initially_all_chapters_missing(tmp_path):
    store, pid, _source_id, _aid = seed(tmp_path)
    try:
        books = store.list_boosty_book_overviews()
        book = next(row for row in books if row["project_id"] == pid)
        assert book["available_chapters"] == 4
        assert book["post_total"] == 0
        detail = store.get_boosty_book_detail(pid)
        assert detail["ready"] == [1, 2, 3, 4]
        assert detail["not_on_boosty"] == detail["not_planned"] == [1, 2, 3, 4]
    finally:
        store.close()


def test_merge_is_append_only_idempotent_and_retains_published_row(tmp_path):
    store, pid, sid, aid = seed(tmp_path, chapters=2)
    try:
        service, posts = plan(store, pid, aid, 1, 3)
        saved1 = service.save_preview(project_id=pid, posts=posts)
        saved2 = service.save_preview(project_id=pid, posts=posts)
        assert len(saved1) == len(saved2) == 1
        old_id = saved1[0]["id"]
        store.set_boosty_post_status(old_id, status="published", remote_url=URL1, confirmation_method="browser")
        with store._lock, store._conn:
            title = "Глава 3"
            body = "Готовое продолжение"
            store._conn.execute(
                """INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,
                   translated_text,translated_text_len,translated_html,translation_status)
                   VALUES(?,?,?,?,?,?,'edited')""",
                (sid, 3, title, title + "\n\n" + body, len(body), "<h2>Глава 3</h2><p>Готовое продолжение</p>"),
            )
        service2, next_plan = plan(store, pid, aid, 3, 4)
        result = service2.save_preview(project_id=pid, posts=next_plan)
        assert len(result) == 2
        assert store.get_boosty_post(old_id)["status"] == "published"
        assert store.get_boosty_post(old_id)["remote_url"] == URL1
        assert store.get_boosty_book_detail(pid)["not_on_boosty"] == [3]
        with pytest.raises(ValueError, match="уже включена|уже существует"):
            _service, collision = plan(store, pid, aid, 1, 5)
            store.merge_boosty_post_plan(project_id=pid, posts=collision)
    finally:
        store.close()


def test_previous_version_published_row_is_not_automatically_trusted(tmp_path):
    store, pid, _sid, aid = seed(tmp_path, chapters=1)
    try:
        service, posts = plan(store, pid, aid, 1, 1)
        row = service.save_preview(project_id=pid, posts=posts)[0]
        store.set_boosty_post_status(row["id"], status="published", remote_url=URL1)
        assert store.get_boosty_book_detail(pid)["published"] == []
        assert store.get_boosty_book_detail(pid)["needs_review"] == [1]
        overview = next(b for b in store.list_boosty_book_overviews() if b["project_id"] == pid)
        assert overview["published"] == 0 and overview["uncertain"] == 1
    finally:
        store.close()


def test_crash_during_upload_never_blind_retries(tmp_path):
    store, pid, _sid, aid = seed(tmp_path, chapters=1)
    try:
        service, posts = plan(store, pid, aid, 1, 1)
        row = service.save_preview(project_id=pid, posts=posts)[0]
        store.set_boosty_post_status(row["id"], status="uploading")
        assert store.recover_interrupted_boosty_posts() == 1
        assert store.recover_interrupted_boosty_posts() == 0
        new = store.get_boosty_post(row["id"])
        assert new["status"] == "uncertain"
        assert new["retry_count"] == 0
        assert store.list_boosty_posts(project_id=pid, statuses=("ready",)) == []
        assert store.get_boosty_book_detail(pid)["needs_review"] == [1]
    finally:
        store.close()


def test_historical_external_links_require_explicit_confirmation(tmp_path):
    store, pid, _sid, aid = seed(tmp_path)
    try:
        ext = store.record_boosty_external_post(
            project_id=pid, creator_slug="ranobemen", remote_url=URL1,
            title="Книга 777(1)", part_number=1, first_chapter_index=1, last_chapter_index=2,
        )
        assert ext["confirmation_status"] == "linked"
        detail = store.get_boosty_book_detail(pid)
        assert detail["published"] == []
        assert detail["needs_review"] == [1, 2]
        with pytest.raises(ValueError, match="ссылк"):
            store.record_boosty_external_post(
                project_id=pid, creator_slug="ranobemen", remote_url=URL1,
                title="Дубль", part_number=2, first_chapter_index=3, last_chapter_index=4,
            )
        with pytest.raises(ValueError, match="пересекаются"):
            _service, overlapping = plan(store, pid, aid, 1, 3)
            store.merge_boosty_post_plan(project_id=pid, posts=overlapping)
        store.confirm_boosty_external_post(ext["id"])
        detail2 = store.get_boosty_book_detail(pid)
        assert detail2["published"] == [1, 2]
        assert detail2["not_on_boosty"] == [3, 4]
    finally:
        store.close()


def test_link_planned_post_without_confirmation_remains_uncertain(tmp_path):
    store, pid, _sid, aid = seed(tmp_path, chapters=1)
    try:
        service, posts = plan(store, pid, aid, 1, 1)
        row = service.save_preview(project_id=pid, posts=posts)[0]
        store.link_boosty_planned_post(row["id"], remote_url=URL1, creator_slug="ranobemen")
        assert store.get_boosty_post(row["id"])["status"] == "uncertain"
        store.link_boosty_planned_post(
            row["id"], remote_url=URL1, creator_slug="ranobemen",
            manually_confirmed=True, publication_state="published",
        )
        assert store.get_boosty_book_detail(pid)["published"] == [1]
        assert store.get_boosty_post(row["id"])["confirmation_method"] == "manual"
    finally:
        store.close()


def test_retry_requires_manual_review_and_future_schedule(tmp_path):
    store, pid, _sid, aid = seed(tmp_path, chapters=1)
    try:
        service, posts = plan(store, pid, aid, 1, 1)
        row = service.save_preview(project_id=pid, posts=posts)[0]
        with pytest.raises(ValueError):
            store.retry_boosty_post_after_review(row["id"])
        store.set_boosty_post_status(row["id"], status="uncertain")
        store.retry_boosty_post_after_review(row["id"])
        assert store.get_boosty_post(row["id"])["status"] == "ready"
        with pytest.raises(ValueError, match="позже"):
            store.reschedule_boosty_unpublished_post(row["id"], datetime.now()-timedelta(days=1))
        scheduled = datetime.now()+timedelta(days=2)
        store.reschedule_boosty_unpublished_post(row["id"], scheduled)
        assert store.get_boosty_post(row["id"])["scheduled_at"] == scheduled.isoformat(timespec="minutes")
    finally:
        store.close()


def test_schema_upgrades_preexisting_boosty_posts_without_deletion(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE boosty_posts (
      id INTEGER PRIMARY KEY, project_id INTEGER, account_id INTEGER,
      project_source_id INTEGER, part_number INTEGER, title TEXT, first_chapter_index INTEGER,
      last_chapter_index INTEGER, body_text TEXT, char_count INTEGER, scheduled_at TEXT,
      access_mode TEXT, subscription_level_id INTEGER, status TEXT, remote_url TEXT,
      last_error TEXT, retry_count INTEGER, created_at TEXT, updated_at TEXT, published_at TEXT
    )""")
    conn.execute("INSERT INTO boosty_posts(id,status,title,part_number) VALUES (5,'uncertain','Историческая запись',7)")
    conn.commit()
    conn.close()
    store = ProjectStore(path)
    try:
        columns = {row[1] for row in store._conn.execute("PRAGMA table_info(boosty_posts)").fetchall()}
        assert {"confirmation_method", "confirmed_at"} <= columns
        assert store._conn.execute("SELECT title FROM boosty_posts WHERE id=5").fetchone()[0] == "Историческая запись"
        assert store._conn.execute("SELECT name FROM sqlite_master WHERE name='boosty_external_posts'").fetchone()
    finally:
        store.close()


class FakeLocator:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind
        self.first = self

    def count(self):
        return 0 if self.kind == "alerts" else 1

    def is_visible(self):
        return True

    def click(self):
        self.page.url = self.page.after

    def inner_text(self, timeout=None):
        return self.page.body


class FakePage:
    def __init__(self, after, body):
        self.url = "https://boosty.to/ranobemen/new-post"
        self.after = after
        self.body = body

    def is_closed(self):
        return False

    def locator(self, selector):
        return FakeLocator(self, "alerts" if "alert" in selector else ("body" if selector == "body" else "button"))


def test_browser_redirect_to_login_never_counts_as_success(monkeypatch):
    from full_cycle_app.boosty import browser
    t = iter([0, 1, 50])
    monkeypatch.setattr(browser.time, "monotonic", lambda: next(t))
    monkeypatch.setattr(browser.time, "sleep", lambda _: None)
    client = BoostyWebClient(FakePage("https://boosty.to/login", "Авторизуйтесь"), creator_slug="ranobemen")
    with pytest.raises(BoostyPublishUncertainError):
        client.publish(scheduled=True, expected_title="Моя книга(1)")


def test_browser_real_post_url_with_title_counts_as_redirect_evidence(monkeypatch):
    from full_cycle_app.boosty import browser
    t = iter([0, 1, 50])
    monkeypatch.setattr(browser.time, "monotonic", lambda: next(t))
    monkeypatch.setattr(browser.time, "sleep", lambda _: None)
    client = BoostyWebClient(FakePage(URL1, "Моя книга(1)"), creator_slug="ranobemen")
    result = client.publish(scheduled=True, expected_title="Моя книга(1)")
    assert result.remote_url == URL1 and result.scheduled


def test_calendar_never_falls_back_to_instant_post_when_date_stale():
    client = BoostyWebClient(FakePage(URL1, ""), creator_slug="ranobemen")
    with pytest.raises(BoostyDomError, match="немедленная публикация запрещена"):
        client.set_schedule(datetime(2030, 1, 1, 12), now=datetime(2030, 1, 1, 12))


def test_export_books_and_links_csv_preserves_unverified_status(tmp_path):
    from full_cycle_app.boosty.export import export_boosty_ledger_csv
    store, pid, _source, _account = seed(tmp_path, chapters=2)
    try:
        store.record_boosty_external_post(
            project_id=pid, creator_slug="ranobemen", title="Книга 777(1)",
            remote_url=URL1, part_number=1, first_chapter_index=1, last_chapter_index=2,
            scheduled_at="2031-01-01 19:30",
        )
        dest = tmp_path / "boosty.csv"
        assert export_boosty_ledger_csv(store, dest) >= 1
        data = dest.read_text(encoding="utf-8-sig")
        assert "Книга 777" in data
        assert URL1 in data
        assert "linked" in data
        assert "2031-01-01T19:30" in data
    finally:
        store.close()


def test_planning_uses_ready_text_from_secondary_source_without_silent_loss(tmp_path):
    store, pid, primary, aid = seed(tmp_path, chapters=2)
    try:
        with store._lock, store._conn:
            store._conn.execute("DELETE FROM source_chapters WHERE project_source_id=? AND chapter_index=2", (primary,))
            cur = store._conn.execute(
                """INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count)
                   VALUES (?,2,'https://other.example/2','other.example','other',2)""", (pid,)
            )
            secondary = int(cur.lastrowid)
            store._conn.execute(
                """INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,
                   translated_text,translated_text_len,translated_html,translation_status)
                   VALUES (?,2,'Глава 2',?,22,'<h2>Глава 2</h2><p>Дополнительный текст</p>','edited')""",
                (secondary, "Глава 2\n\nДополнительный текст"),
            )
        service, posts = plan(store, pid, aid, 1, 1)
        assert len(posts) == 1
        assert [x.chapter_index for x in posts[0].chapters] == [1, 2]
        assert "Дополнительный текст" in posts[0].body_text
    finally:
        store.close()


def test_planning_rejects_gaps_in_ready_chapter_numbers(tmp_path):
    store, pid, source, aid = seed(tmp_path, chapters=3)
    try:
        with store._lock, store._conn:
            store._conn.execute("DELETE FROM source_chapters WHERE project_source_id=? AND chapter_index=2", (source,))
        with pytest.raises(ValueError, match="Пропущена готовая глава 2"):
            plan(store, pid, aid, 1, 1)
    finally:
        store.close()
