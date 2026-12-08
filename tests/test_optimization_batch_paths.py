from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from full_cycle_app.storage.store import ProjectStore


def _project(store: ProjectStore, account_id: int, book_id: int) -> int:
    return store.add_project(
        account_id=account_id,
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=f"Book {book_id}",
    )


def test_statistics_summary_and_sync_plan_are_batched(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="batch", site_user_id=111)
        p1 = _project(store, aid, 1001)
        p2 = _project(store, aid, 1002)
        store.save_rulate_daily_stats(p1, [
            {"date": "2026-08-14", "views": 10, "income": 5.0, "purchases": 1},
            {"date": "2026-08-15", "views": 20, "income": 7.0, "purchases": 2},
        ])
        store.save_rulate_daily_stats(p2, [
            {"date": "2026-08-10", "views": 30, "income": 9.0, "purchases": 3},
        ])
        store.mark_rulate_stats_sync(p1, full_history=True, error="")

        rows = store.list_account_statistics_summary(aid)
        by_id = {int(row["id"]): row for row in rows}
        assert int(by_id[p1]["stat_days"]) == 2
        assert str(by_id[p1]["last_stat_date"]) == "2026-08-15"
        assert float(by_id[p1]["income_all"]) == 12.0
        assert int(by_id[p2]["stat_days"]) == 1

        plan = store.get_rulate_stats_sync_plan(aid, [p2, p1])
        assert [int(row["id"]) for row in plan] == [p2, p1]
        assert str(plan[0]["last_stat_date"]) == "2026-08-10"
        assert int(plan[0]["full_history_synced"]) == 0
        assert int(plan[1]["full_history_synced"]) == 1
    finally:
        store.close()


def test_reader_pool_is_bounded_across_short_lived_threads(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="pool", site_user_id=222)
        _project(store, aid, 2001)

        def read_once(_value: int) -> int:
            return len(store.list_projects(aid))

        with ThreadPoolExecutor(max_workers=24) as executor:
            assert all(value == 1 for value in executor.map(read_once, range(96)))

        assert len(store._read_connections) <= store._read_pool_max
    finally:
        store.close()


def test_project_ad_analytics_can_reuse_precomputed_campaigns(tmp_path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        campaigns = [{
            "project_id": 1,
            "title_ru": "Book",
            "total_price": 100.0,
            "analysis_status": "profitable",
            "observed_days": 2,
            "observed_spend": 100.0,
            "incremental_income": 150.0,
            "deltas_pct": {"views": 20.0, "purchases": 30.0},
        }]
        rows = store.get_rulate_ad_project_analytics(account_id=999, campaign_analytics=campaigns)
        assert len(rows) == 1
        assert rows[0]["campaigns"] == 1
        assert rows[0]["roi_pct"] == 50.0
    finally:
        store.close()
