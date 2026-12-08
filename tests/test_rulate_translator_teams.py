from __future__ import annotations

from full_cycle_app.rulate.members import build_members_url, parse_members_translators
from full_cycle_app.storage.store import ProjectStore


class _FakeMembersPage:
    def __init__(self, rows):
        self.rows = rows

    def wait_for_timeout(self, _ms):
        return None

    def evaluate(self, _script):
        return self.rows


def _member(user_id: int, login: str, share, *, creator: bool = False, role: str = "translator") -> dict:
    return {
        "site_user_id": user_id,
        "login": login,
        "display_name": login,
        "profile_url": f"https://tl.rulate.ru/user/{user_id}",
        "share_percent": share,
        "share_source": "site" if share is not None else "unknown",
        "is_creator": creator,
        "role": "creator" if creator else role,
        "raw_label": login,
    }


def _project(store: ProjectStore, account_id: int, book_id: int, title: str) -> int:
    return store.add_project(
        account_id=account_id,
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=title,
    )


def test_members_parser_keeps_unknown_share_unknown_and_detects_creator_from_html():
    page = _FakeMembersPage([
        {
            "text": "Alice Переводчик (70%)",
            "links": [{"text": "Alice", "href": "/user/101"}],
            "cells": [{"text": "Alice", "html": "Alice", "dataId": "101"}],
            "inputs": [],
        },
        {
            "text": "Bob",
            "links": [{"text": "Bob", "href": "/profile/202"}],
            "cells": [{"text": "Bob", "html": '<span title="Создатель">★</span>', "dataId": "202"}],
            "inputs": [{"value": "30", "cls": "input-mini _rate", "onchange": ""}],
        },
        {
            "text": "Charlie Переводчик",
            "links": [{"text": "Charlie", "href": "/users/303"}],
            "cells": [{"text": "Charlie", "html": "Charlie", "dataId": "303"}],
            "inputs": [],
        },
    ])

    rows = parse_members_translators(page)

    assert build_members_url(777).endswith("/book/777/members")
    assert [row["login"] for row in rows] == ["Alice", "Bob", "Charlie"]
    assert rows[0]["share_percent"] == 70.0
    assert rows[1]["share_percent"] == 30.0
    assert rows[1]["is_creator"] is True
    assert rows[1]["role"] == "creator"
    assert rows[2]["share_percent"] is None
    assert rows[2]["share_source"] == "unknown"


def test_team_snapshots_allocate_income_by_share_history_without_backfilling_earlier_days(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="team-owner", site_user_id=9001)
        project_id = _project(store, account_id, 7001, "Team Book")

        first = store.save_rulate_book_team_snapshot(
            project_id,
            [_member(101, "Alice", 70, creator=True), _member(202, "Bob", 30)],
            observed_date="2026-08-01",
        )
        assert first["created"] is True
        assert first["share_status"] == "complete"
        assert first["known_share_total"] == 100.0

        unchanged = store.save_rulate_book_team_snapshot(
            project_id,
            [_member(101, "Alice", 70, creator=True), _member(202, "Bob", 30)],
            observed_date="2026-08-02",
        )
        assert unchanged["created"] is False
        assert unchanged["snapshot_id"] == first["snapshot_id"]

        changed = store.save_rulate_book_team_snapshot(
            project_id,
            [_member(101, "Alice", 50, creator=True), _member(202, "Bob", 50)],
            observed_date="2026-08-10",
        )
        assert changed["created"] is True
        assert changed["snapshot_id"] != first["snapshot_id"]

        store.save_rulate_daily_stats(project_id, [
            {"date": "2026-07-31", "income": 100.0},  # before first observed team -> unallocated
            {"date": "2026-08-05", "income": 100.0},  # 70 / 30
            {"date": "2026-08-15", "income": 200.0},  # 50 / 50
        ])

        overview = {row["login"]: row for row in store.list_translator_overview(account_id)}
        assert round(float(overview["Alice"]["income_all"]), 2) == 170.0
        assert round(float(overview["Bob"]["income_all"]), 2) == 130.0
        assert int(overview["Alice"]["book_count"]) == 1

        current = store.get_project_translator_team(project_id)
        assert current["observed_date"] == "2026-08-10"
        assert current["share_status"] == "complete"
        assert {row["login"]: row["share_percent"] for row in current["members"]} == {
            "Alice": 50.0,
            "Bob": 50.0,
        }

        alice_id = int(overview["Alice"]["translator_id"])
        alice_books = store.list_translator_books(account_id, alice_id)
        assert len(alice_books) == 1
        assert alice_books[0]["share_percent"] == 50.0
        assert round(float(alice_books[0]["income_all"]), 2) == 170.0

        totals = store.get_account_translator_distribution_summary(account_id)
        assert round(float(totals["income_all"]), 2) == 400.0
        assert round(float(totals["income_with_snapshot"]), 2) == 300.0
        assert round(float(totals["allocated_income"]), 2) == 300.0
    finally:
        store.close()


def test_partial_team_does_not_invent_missing_share(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="partial-owner", site_user_id=9002)
        project_id = _project(store, account_id, 7002, "Partial Book")
        saved = store.save_rulate_book_team_snapshot(
            project_id,
            [_member(111, "Known", 70, creator=True), _member(222, "Unknown", None)],
            observed_date="2026-08-01",
        )
        assert saved["share_status"] == "partial"
        assert saved["known_share_total"] == 70.0
        assert saved["unknown_share_count"] == 1

        store.save_rulate_daily_stats(project_id, [{"date": "2026-08-02", "income": 100.0}])
        rows = {row["login"]: row for row in store.list_translator_overview(account_id)}
        assert round(float(rows["Known"]["income_all"]), 2) == 70.0
        assert round(float(rows["Unknown"]["income_all"]), 2) == 0.0

        totals = store.get_account_translator_distribution_summary(account_id)
        assert round(float(totals["income_all"]), 2) == 100.0
        assert round(float(totals["allocated_income"]), 2) == 70.0
    finally:
        store.close()


def test_stats_sync_plan_includes_team_sync_state(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="plan-owner", site_user_id=9003)
        project_id = _project(store, account_id, 7003, "Plan Book")
        plan = store.get_rulate_stats_sync_plan(account_id, [project_id])
        assert plan[0]["team_last_synced_at"] == ""
        assert plan[0]["team_last_error"] == ""

        store.save_rulate_book_team_snapshot(
            project_id,
            [_member(333, "One", 100, creator=True)],
            observed_date="2026-08-01",
        )
        plan2 = store.get_rulate_stats_sync_plan(account_id, [project_id])
        assert plan2[0]["team_last_synced_at"]
        assert plan2[0]["team_last_error"] == ""
    finally:
        store.close()
