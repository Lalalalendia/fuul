from __future__ import annotations

from datetime import date, timedelta

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.advertising import estimate_project_ad_price


def _project(store: ProjectStore, account_id: int, rid: int, title: str) -> int:
    return store.add_project(
        rulate_book_id=rid,
        rulate_url=f"https://tl.rulate.ru/book/{rid}",
        title_ru=title,
        account_id=account_id,
    )


def test_chart_series_and_id_growth_use_persisted_daily_stats(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="stats", site_user_id=1)
        p1 = _project(store, aid, 1000, "A")
        p2 = _project(store, aid, 1300, "B")
        d1 = date.today() - timedelta(days=10)
        d2 = date.today() - timedelta(days=5)
        store.save_rulate_daily_stats(p1, [
            {"date": d1.isoformat(), "income": 10, "bookmarks": 2},
            {"date": d2.isoformat(), "income": 20, "bookmarks": 3},
        ])
        store.save_rulate_daily_stats(p2, [
            {"date": d1.isoformat(), "income": 7, "bookmarks": 5},
            {"date": d2.isoformat(), "income": 8, "bookmarks": 6},
        ])
        aggregate = store.get_rulate_stats_chart_series([p1, p2], metric="income", aggregate=True)
        assert [row["value"] for row in aggregate] == [17.0, 28.0]
        separate = store.get_rulate_stats_chart_series([p1, p2], metric="bookmarks", aggregate=False)
        assert len(separate) == 4

        # Earliest all-time stat is a valid legacy fallback for book creation date.
        growth = store.get_rulate_id_growth_points([p1, p2])
        assert [row["rulate_book_id"] for row in growth] == [1000, 1300]
        assert all(row["stat_date"] == d1.isoformat() for row in growth)
    finally:
        store.close()


def test_ad_price_and_campaign_overlap_are_durable(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="ads", site_user_id=2)
        pid = _project(store, aid, 2000, "Ad Book")
        registered = date.today() - timedelta(days=90)
        store.update_project_rulate_registered_at(pid, registered.isoformat())
        project = store.get_project(pid)
        price = estimate_project_ad_price(store, project, today=date.today())
        assert price["price_per_day"] == 110
        assert price["days_since_registration"] == 90

        start = (date.today() + timedelta(days=1)).isoformat()
        end = (date.today() + timedelta(days=3)).isoformat()
        assert not store.has_overlap_rulate_ad_campaign(pid, start_date=start, end_date=end)
        store.add_rulate_ad_campaign(
            project_id=pid,
            account_id=aid,
            rulate_book_id=2000,
            start_date=start,
            end_date=end,
            days_count=3,
            price_per_day=110,
            total_price=330,
        )
        assert store.has_overlap_rulate_ad_campaign(pid, start_date=start, end_date=end)
        campaigns = store.list_rulate_ad_campaigns(account_id=aid)
        assert len(campaigns) == 1
        assert campaigns[0]["total_price"] == 330.0
    finally:
        store.close()


def test_ad_analytics_compare_campaign_with_non_ad_baseline(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="analytics", site_user_id=3)
        pid = _project(store, aid, 3000, "Analytics Book")
        today = date.today()
        start = today - timedelta(days=9)
        end = today - timedelta(days=7)

        rows = []
        # Fourteen clean baseline days.
        for offset in range(23, 9, -1):
            rows.append({
                "date": (today - timedelta(days=offset)).isoformat(),
                "income": 100,
                "views": 100,
                "bookmarks": 10,
                "purchases": 2,
                "subscriptions": 1,
            })
        # Advertising period: clear positive deviation.
        for offset in (9, 8, 7):
            rows.append({
                "date": (today - timedelta(days=offset)).isoformat(),
                "income": 250,
                "views": 200,
                "bookmarks": 30,
                "purchases": 5,
                "subscriptions": 2,
            })
        # Post period for the tooltip/retention comparison.
        for offset in (6, 5, 4):
            rows.append({
                "date": (today - timedelta(days=offset)).isoformat(),
                "income": 120,
                "views": 110,
                "bookmarks": 11,
                "purchases": 2,
                "subscriptions": 1,
            })
        store.save_rulate_daily_stats(pid, rows)
        store.add_rulate_ad_campaign(
            project_id=pid,
            account_id=aid,
            rulate_book_id=3000,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            days_count=3,
            price_per_day=110,
            total_price=330,
        )

        analytics = store.get_rulate_ad_campaign_analytics(account_id=aid)
        assert len(analytics) == 1
        row = analytics[0]
        assert row["baseline_days"] == 14
        assert row["observed_days"] == 3
        assert round(row["incremental_income"], 2) == 450.0
        assert round(row["roi_pct"], 1) == 36.4
        assert round(row["deltas_pct"]["views"], 1) == 100.0
        assert round(row["deltas_pct"]["bookmarks"], 1) == 200.0
        assert row["evaluation"] == "Окупилась"

        projects = store.get_rulate_ad_project_analytics(account_id=aid)
        assert len(projects) == 1
        assert projects[0]["campaigns"] == 1
        assert projects[0]["evaluation"] == "Окупается"

        periods = store.list_rulate_ad_campaign_periods(
            [pid],
            start_date=(today - timedelta(days=30)).isoformat(),
            end_date=today.isoformat(),
        )
        assert len(periods) == 1
    finally:
        store.close()
