from __future__ import annotations

from full_cycle_app.statistics.bookmarks import enrich_bookmark_dynamics
from full_cycle_app.storage.store import ProjectStore


def _project(store: ProjectStore, *, login: str, book_id: int, title: str) -> int:
    account_id = store.add_account(login=login, site_user_id=book_id + 1000)
    return store.add_project(
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=title,
        account_id=account_id,
    )


def test_cumulative_portfolio_keeps_all_time_baseline(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        first = _project(store, login="one", book_id=101, title="One")
        second = _project(store, login="two", book_id=202, title="Two")
        store.save_rulate_daily_stats(first, [
            {"date": "2026-01-01", "bookmarks": 2},
            {"date": "2026-01-02", "bookmarks": 3},
            {"date": "2026-01-03", "bookmarks": 4},
        ])
        store.save_rulate_daily_stats(second, [
            {"date": "2026-01-01", "bookmarks": 5},
            {"date": "2026-01-03", "bookmarks": 1},
        ])

        points = store.get_rulate_cumulative_bookmark_portfolio_series(
            start_date="2026-01-02", end_date="2026-01-03", aggregate=True
        )
        assert [(p["stat_date"], p["bookmarks_new"], p["bookmarks_total"]) for p in points] == [
            ("2026-01-02", 3, 10),
            ("2026-01-03", 5, 15),
        ]
    finally:
        store.close()


def test_bookmark_dynamics_compare_equal_windows(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _project(store, login="stats", book_id=303, title="Growth")
        store.save_rulate_daily_stats(project_id, [
            {"date": "2026-01-01", "bookmarks": 1},
            {"date": "2026-01-02", "bookmarks": 2},
            {"date": "2026-01-03", "bookmarks": 3},
            {"date": "2026-01-04", "bookmarks": 4},
            {"date": "2026-01-05", "bookmarks": 5},
            {"date": "2026-01-06", "bookmarks": 6},
        ])
        rows = store.get_rulate_bookmark_dynamics(end_date="2026-01-06", window_days=3)
        row = next(item for item in rows if item["project_id"] == project_id)
        assert row["recent_growth"] == 15
        assert row["previous_growth"] == 6
        assert row["recent_stat_days"] == 3
        assert row["previous_stat_days"] == 3
        assert row["total_bookmarks"] == 21
    finally:
        store.close()


def test_peer_labels_make_dominant_average_and_lagging_visible() -> None:
    rows = [
        {"project_id": 1, "recent_growth": 70, "previous_growth": 35, "recent_stat_days": 7, "previous_stat_days": 7, "total_bookmarks": 100},
        {"project_id": 2, "recent_growth": 7, "previous_growth": 7, "recent_stat_days": 7, "previous_stat_days": 7, "total_bookmarks": 50},
        {"project_id": 3, "recent_growth": 2, "previous_growth": 4, "recent_stat_days": 7, "previous_stat_days": 7, "total_bookmarks": 20},
    ]
    result = enrich_bookmark_dynamics(rows, window_days=7, min_observed_days=7)
    by_id = {row["project_id"]: row for row in result["rows"]}
    assert by_id[1]["status"] == "Доминирует"
    assert by_id[2]["status"] == "Средний"
    assert by_id[3]["status"] == "Отстаёт"
    assert by_id[1]["trend_pct"] == 100.0
    assert result["portfolio_growth"] == 79


def test_cumulative_selected_books_keep_individual_baseline(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        first = _project(store, login="first", book_id=401, title="First")
        second = _project(store, login="second", book_id=402, title="Second")
        store.save_rulate_daily_stats(first, [
            {"date": "2026-01-01", "bookmarks": 10},
            {"date": "2026-01-02", "bookmarks": 2},
            {"date": "2026-01-03", "bookmarks": 3},
        ])
        store.save_rulate_daily_stats(second, [
            {"date": "2026-01-01", "bookmarks": 20},
            {"date": "2026-01-03", "bookmarks": 4},
        ])

        points = store.get_rulate_cumulative_bookmark_portfolio_series(
            start_date="2026-01-02",
            end_date="2026-01-03",
            project_ids=[first, second],
            aggregate=False,
        )
        by_key = {(p["project_id"], p["stat_date"]): p["bookmarks_total"] for p in points}
        assert by_key[(first, "2026-01-02")] == 12
        assert by_key[(first, "2026-01-03")] == 15
        assert by_key[(second, "2026-01-03")] == 24
    finally:
        store.close()
