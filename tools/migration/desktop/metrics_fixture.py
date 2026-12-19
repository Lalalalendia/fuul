"""Synthetic advertising and daily-statistics data shared by both GUI references."""
from datetime import date, timedelta


def seed_metrics(store, project):
    primary = store.get_project_by_rulate_id(900001)
    owner = store.get_project_by_rulate_id(900002)
    foreign = store.get_project_by_rulate_id(900004)
    assert int(primary["id"]) == project
    account, owner_id, foreign_id = int(primary["account_id"]), int(owner["id"]), int(foreign["id"])
    assert int(owner["account_id"]) == account != int(foreign["account_id"])

    for pid in (project, owner_id):
        store.update_project_cover_verified(pid, f"https://example.invalid/fixture-cover-{pid}.png")
    store.save_account_ad_settings(account, pool_mode="new", min_book_id=900050,
                                   project_changes=[{"id": project, "ad_title": "Короткий эталон",
                                                     "ads_is_new": True}])
    store.replace_rulate_chapter_snapshot(owner_id, [
        {"rulate_chapter_id": 9000021, "chapter_number": 1, "chapter_title": "Глава 1",
         "chapter_url": "https://tl.rulate.ru/book/900002/1"},
        {"rulate_chapter_id": 9000022, "chapter_number": 2, "chapter_title": "Глава 2",
         "chapter_url": "https://tl.rulate.ru/book/900002/2"},
    ])
    for index in (1, 2):
        store.upsert_chapter_ad(owner_project_id=owner_id, rulate_chapter_id=9000020 + index,
                                chapter_url=f"https://tl.rulate.ru/book/900002/{index}",
                                ad_html="<p>synthetic-ad</p>", chosen_projects=[{"id": project}],
                                needs_regen=index == 2, last_action="fixture")
    store.upsert_chapter_ad(owner_project_id=project, rulate_chapter_id=9000011,
                            chapter_url="https://tl.rulate.ru/book/900001/1",
                            ad_html="<p>synthetic-own-ad</p>", chosen_projects=[{"id": owner_id}],
                            needs_regen=True, last_action="fixture")

    rows = []
    for days, income, bookmarks, views, purchases in [
        (0, 10.25, 2, 11, 1), (3, 20.75, 3, 22, 2),
        (10, 100.0, 5, 33, 3), (40, 200.0, 7, 44, 4)
    ]:
        rows.append({"stat_date": (date.today() - timedelta(days=days)).isoformat(),
                     "income": income, "bookmarks": bookmarks, "views": views,
                     "purchases": purchases, "likes": 2, "thanks": 1,
                     "author_support": 0.5, "subscriptions": 1, "audio": 1})
    assert store.save_rulate_daily_stats(project, rows) == 4
    store.mark_rulate_stats_sync(project, full_history=True)
    store.mark_rulate_stats_sync(project, error="synthetic sync warning")
    store.record_project_api_usage(project_id=project, session_id="fixture-card-metrics",
                                   operation="translation", api_usage={
                                       "provider_requests": 12,
                                       "token_totals": {"prompt": 2000, "output": 1456, "total": 3456},
                                   })
    store.save_rulate_daily_stats(foreign_id, [
        {"stat_date": date.today().isoformat(), "income": 9999, "bookmarks": 9999}
    ])
