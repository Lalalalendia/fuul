from __future__ import annotations

from datetime import date, timedelta

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.statistics import build_stat_url


def _make_project(store: ProjectStore) -> tuple[int, int]:
    account_id = store.add_account(login="stats-user", site_user_id=4242)
    project_id = store.add_project(
        rulate_book_id=777,
        rulate_url="https://tl.rulate.ru/book/777",
        title_ru="Stats Book",
        account_id=account_id,
    )
    return account_id, project_id


def test_daily_stats_are_upserted_and_aggregated(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id, project_id = _make_project(store)
        today = date.today()
        rows = [
            {
                "date": today.isoformat(),
                "views": 100,
                "likes": 4,
                "thanks": 2,
                "bookmarks": 3,
                "income": 12.5,
                "author_support": 1.5,
                "purchases": 5,
                "subscriptions": 2,
                "audio": 1,
            },
            {
                "date": (today - timedelta(days=5)).isoformat(),
                "views": 50,
                "income": 7.5,
                "purchases": 2,
                "subscriptions": 1,
            },
            {
                "date": (today - timedelta(days=40)).isoformat(),
                "views": 10,
                "income": 3,
                "purchases": 1,
            },
        ]
        assert store.save_rulate_daily_stats(project_id, rows) == 3
        # Re-sync same date must replace, not duplicate.
        assert store.save_rulate_daily_stats(project_id, [{"date": today.isoformat(), "views": 120, "income": 15}]) == 1
        saved = store.list_rulate_daily_stats(project_id)
        assert len(saved) == 3
        assert saved[0]["stat_date"] == today.isoformat()
        assert saved[0]["views"] == 120
        assert saved[0]["income"] == 15.0

        summary = store.get_project_statistics_summary(project_id)
        assert summary["income_today"] == 15.0
        assert summary["income_7d"] == 22.5
        assert summary["income_30d"] == 22.5
        assert summary["income_all"] == 25.5
        assert summary["views_30d"] == 170
        assert summary["purchases_30d"] == 2  # today's replacement row intentionally reset purchases to zero

        account_rows = store.list_account_statistics_summary(account_id)
        assert len(account_rows) == 1
        assert account_rows[0]["id"] == project_id
        assert account_rows[0]["income_all"] == 25.5
    finally:
        store.close()


def test_full_history_state_is_durable(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        _account_id, project_id = _make_project(store)
        assert store.rulate_stats_needs_full_history(project_id) is True
        store.mark_rulate_stats_sync(project_id, full_history=True)
        assert store.rulate_stats_needs_full_history(project_id) is False
        state = store.get_rulate_stats_sync_state(project_id)
        assert state["full_history_synced"] == 1
        assert state["last_synced_at"]

        store.mark_rulate_stats_sync(project_id, error="temporary failure")
        state2 = store.get_rulate_stats_sync_state(project_id)
        assert state2["full_history_synced"] == 1
        assert state2["last_error"] == "temporary failure"
    finally:
        store.close()


def test_stat_url_matches_legacy_rulate_endpoint():
    assert build_stat_url(777).endswith("/book/777/stat")


def test_stats_sync_uses_only_one_period_per_project():
    from full_cycle_app.rulate.statistics import choose_stats_period

    assert choose_stats_period(needs_full_history=True, force_full_history=False) == ("0", "Всё время", True)
    assert choose_stats_period(needs_full_history=False, force_full_history=True) == ("0", "Всё время", True)
    assert choose_stats_period(needs_full_history=False, force_full_history=False) == ("2", "Месяц", False)


def test_statistics_sync_prioritizes_missing_then_oldest_date():
    from full_cycle_app.rulate.statistics import prioritize_projects_by_last_stat_date

    projects = [
        {"id": 30, "title_ru": "fresh"},
        {"id": 10, "title_ru": "missing-a"},
        {"id": 20, "title_ru": "old-a"},
        {"id": 40, "title_ru": "old-b"},
        {"id": 50, "title_ru": "missing-b"},
    ]
    last_dates = {
        30: "2026-08-15",
        10: "",
        20: "2026-08-01",
        40: "2026-08-01",
        50: "",
    }

    ordered = prioritize_projects_by_last_stat_date(projects, last_dates)
    assert [item["id"] for item in ordered] == [10, 50, 20, 40, 30]
