from __future__ import annotations

from full_cycle_app.storage.store import ProjectStore


def test_boosty_account_lookup_and_auth_status(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "profile")
        found = store.get_boosty_account_by_slug("ranobemen")
        assert found and found["id"] == account["id"]
        store.set_boosty_account_auth_status(account["id"], "authorized")
        assert store.get_boosty_account(account["id"])["auth_status"] == "authorized"
    finally:
        store.close()


def test_boosty_uncertain_status_is_persisted_without_retry(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "profile")
        with store._lock:
            cur = store._conn.execute(
                "INSERT INTO projects(rulate_book_id, rulate_url, title_ru) VALUES (1, 'https://r/1', 'Book')"
            )
            project_id = int(cur.lastrowid)
            cur = store._conn.execute(
                "INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id, toc_count) "
                "VALUES (?, 1, 'https://s/1', 's', '1', 1)",
                (project_id,),
            )
            source_id = int(cur.lastrowid)
            cur = store._conn.execute(
                """
                INSERT INTO boosty_posts(
                    project_id, account_id, project_source_id, part_number, title,
                    first_chapter_index, last_chapter_index, body_text, char_count,
                    scheduled_at, status
                ) VALUES (?, ?, ?, 1, 'Book(1)', 1, 1, 'body', 4, '2026-09-10T18:00', 'ready')
                """,
                (project_id, int(account["id"]), source_id),
            )
            post_id = int(cur.lastrowid)
            store._conn.commit()
        store.set_boosty_post_status(post_id, status="uncertain", last_error="verify manually")
        row = store.get_boosty_post(post_id)
        assert row["status"] == "uncertain"
        assert row["retry_count"] == 0
        assert row["last_error"] == "verify manually"
    finally:
        store.close()
