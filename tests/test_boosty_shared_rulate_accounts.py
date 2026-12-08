"""All Rulate owners publish via a shared Boosty creator; filter only affects books."""
from __future__ import annotations

from datetime import datetime, timedelta
import csv

from full_cycle_app.boosty.export import export_boosty_ledger_csv
from full_cycle_app.boosty.service import BoostyPlanningService
from full_cycle_app.storage.store import ProjectStore


def test_one_boosty_for_two_rulate_accounts_without_binding(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        r1 = store.add_account(login="author_one", site_user_id=1001)
        r2 = store.add_account(login="author_two", site_user_id=1002)
        p1 = store.add_project(rulate_book_id=101, rulate_url="https://tl.rulate.ru/book/101",
                               title_ru="Первая книга", account_id=r1)
        p2 = store.add_project(rulate_book_id=102, rulate_url="https://tl.rulate.ru/book/102",
                               title_ru="Вторая книга", account_id=r2)
        common = store.ensure_boosty_account(creator_slug="shared-boosty", profile_dir=tmp_path / "chrome")
        boosty_id = common["id"]
        books = store.list_boosty_book_summaries()
        assert {row["project_id"] for row in books} == {p1, p2}
        assert {row["rulate_account"] for row in books} == {"author_one", "author_two"}
        assert [row["project_id"] for row in store.list_boosty_book_summaries(r1)] == [p1]
        assert [row["project_id"] for row in store.list_boosty_book_summaries(r2)] == [p2]
        # A default Boosty settings row is not required to select or plan a book.
        store.require_boosty_book_account(p1, boosty_id)
        store.require_boosty_book_account(p2, boosty_id)
        assert store.get_boosty_book_detail(p1)["post_rows"] == []
        assert store.get_boosty_book_detail(p2)["post_rows"] == []

        for pid, idx in ((p1, 11), (p2, 22)):
            with store._lock, store._conn:
                source = store._conn.execute(
                    "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id) "
                    "VALUES (?, 7, 'https://example.org/book', 'example.org', 'book')", (pid,)
                )
                store._conn.execute(
                    """INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,
                       translated_text,translated_text_len,translated_html,translation_status)
                       VALUES (?,?,?, ?,?,?, 'edited')""",
                    (source.lastrowid, idx, f"Глава {idx}", "Готовый текст главы", 19,
                     "<p>Готовый текст главы</p>"),
                )
            posts = BoostyPlanningService(store).preview_project(
                project_id=pid, account_id=boosty_id, start_chapter_index=idx,
                first_part_number=1, first_publish_at=datetime.now() + timedelta(days=1),
                interval_days=1, subscription_level_id=None, access_mode="public",
            )
            BoostyPlanningService(store).save_preview(project_id=pid, posts=posts)
        assert len(store.get_boosty_book_detail(p1)["post_rows"]) == 1
        assert len(store.get_boosty_book_detail(p2)["post_rows"]) == 1
        b1 = store.list_boosty_book_summaries(r1)[0]
        b2 = store.list_boosty_book_summaries(r2)[0]
        assert b1["ready_parts"] == 1 and b2["ready_parts"] == 1
        assert b1["post_total"] == 1 and b2["post_total"] == 1
        assert {row["account_id"] for row in store.list_boosty_posts()} == {boosty_id}
        path = tmp_path / "boosty.csv"
        assert export_boosty_ledger_csv(store, path) == 2
        with path.open(encoding="utf-8-sig", newline="") as stream:
            exported = list(csv.DictReader(stream, delimiter=";"))
        assert {r["Аккаунт Rulate"] for r in exported} == {"author_one", "author_two"}
        filtered = tmp_path / "r1.csv"
        assert export_boosty_ledger_csv(store, filtered, rulate_account_id=r1) == 1
    finally:
        store.close()


def test_legacy_boosty_binding_does_not_block_the_shared_publisher(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        rid = store.add_account(login="rulate", site_user_id=555)
        pid = store.add_project(rulate_book_id=155, rulate_url="https://tl.rulate.ru/book/155",
                                title_ru="Общий Boosty", account_id=rid)
        old = store.ensure_boosty_account(creator_slug="legacy", profile_dir=tmp_path / "old")
        new = store.ensure_boosty_account(creator_slug="shared", profile_dir=tmp_path / "shared")
        store.assign_boosty_book_account(pid, old["id"])
        assert store.get_boosty_project_settings(pid)["account_id"] == old["id"]
        store.require_boosty_book_account(pid, new["id"])
        store.save_boosty_project_settings(
            project_id=pid, account_id=new["id"], start_chapter_index=1,
            first_part_number=1, subscription_level_id=None,
            first_publish_at=datetime.now() + timedelta(days=1),
            interval_days=1, access_mode="public",
        )
        assert store.get_boosty_project_settings(pid)["account_id"] == new["id"]
        assert [r["project_id"] for r in store.list_boosty_book_summaries()] == [pid]
    finally:
        store.close()
