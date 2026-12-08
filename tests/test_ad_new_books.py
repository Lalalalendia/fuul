from __future__ import annotations

import pytest

from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.storage.store import ProjectStore


@pytest.fixture
def store(tmp_path):
    value = ProjectStore(tmp_path / "ads.sqlite3")
    yield value
    value.close()


def book(store, aid, rid, *, cover=True):
    pid = store.add_project(account_id=aid, rulate_book_id=rid,
                            rulate_url=f"https://tl.rulate.ru/book/{rid}", title_ru=f"Полное название {rid}")
    if cover:
        store.update_project_cover(pid, f"https://img.example/{rid}.jpg")
    return pid


def pool_ids(store, aid, exclude=0):
    return {row["id"] for row in store.list_ad_projects(account_id=aid, exclude_project_id=exclude)}


def save_ad(store, owner, rid, advertised):
    rows = [row for row in store.list_ad_projects(exclude_project_id=owner) if row["id"] == advertised]
    url = f"https://tl.rulate.ru/book/{owner}/{rid}"
    html, chosen = build_ad_block(rows, seed_text=url)
    return store.upsert_chapter_ad(owner_project_id=owner, rulate_chapter_id=rid,
                                  chapter_url=url, ad_html=html, chosen_projects=chosen)


def test_new_pool_uses_inclusive_rulate_id_or_tag_and_exclusion_wins(store):
    aid = store.add_account(login="one", site_user_id=1)
    high = book(store, aid, 3000)  # Local ID 1 must not be compared with the threshold.
    boundary = book(store, aid, 2000)
    low = book(store, aid, 1999)
    tagged = book(store, aid, 1000)
    store.save_project_ad_settings(tagged, ads_is_new=True)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=2000)
    assert pool_ids(store, aid) == {high, boundary, tagged}
    store.save_project_ad_settings(high, ads_is_new=True, ads_new_excluded=True)
    store.save_project_ad_settings(tagged, ads_new_excluded=True)
    assert pool_ids(store, aid) == {boundary}
    store.save_project_ad_settings(high, ads_new_excluded=False)
    assert pool_ids(store, aid) == {high, boundary}
    store.save_account_ad_settings(aid, pool_mode="all")
    assert pool_ids(store, aid) == {high, boundary, low, tagged}


def test_newly_imported_books_join_automatically_without_losing_exclusions(store):
    aid = store.add_account(login="auto", site_user_id=1)
    excluded = book(store, aid, 2500)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=2000,
                                   project_changes=[{"id": excluded, "ads_new_excluded": True}])
    added = book(store, aid, 4000)
    store.import_account_books(aid, [{"book_id_site": 2500, "book_url": "https://tl.rulate.ru/book/2500", "book_name": "Повторный импорт"}])
    assert pool_ids(store, aid) == {added}


def test_account_cover_self_and_global_exclusion_rules_still_apply(store):
    aid = store.add_account(login="one", site_user_id=1)
    other = store.add_account(login="two", site_user_id=2)
    owner = book(store, aid, 4000)
    visible = book(store, aid, 4001)
    coverless = book(store, aid, 4002, cover=False)
    excluded = book(store, aid, 4003)
    foreign = book(store, other, 4004)
    store.save_project_ad_settings(excluded, ads_is_new=True)
    store.set_project_ads_excluded(excluded, True)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=4000)
    assert pool_ids(store, aid, owner) == {visible}
    assert {r["id"] for r in store.list_ad_cover_candidates(exclude_project_id=owner)} == {visible, coverless}
    assert pool_ids(store, other) == {foreign}
    assert store.list_ad_projects(account_id=other, exclude_project_id=owner) == []


def test_zero_threshold_means_tags_only_and_empty_pool_never_falls_back(store):
    aid = store.add_account(login="empty", site_user_id=1)
    pid = book(store, aid, 9000)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=0)
    assert pool_ids(store, aid) == set()
    assert build_ad_block(store.list_ad_projects(account_id=aid), seed_text="x") == ("", [])
    store.save_project_ad_settings(pid, ads_is_new=True)
    assert pool_ids(store, aid) == {pid}
    store.save_project_ad_settings(pid, ads_is_new=False)
    assert pool_ids(store, aid) == set()


def test_short_title_is_escaped_and_empty_title_falls_back_without_renaming_book(store):
    aid = store.add_account(login="title", site_user_id=1)
    pid = book(store, aid, 1234)
    store.save_project_ad_settings(pid, ad_title='  Короткое <b> & "имя"  ')
    html, _ = build_ad_block(store.list_ad_projects(account_id=aid), seed_text="x")
    assert 'Короткое &lt;b&gt; &amp; &quot;имя&quot;' in html
    assert "Полное название 1234" not in html
    assert store.get_project(pid)["title_ru"] == "Полное название 1234"
    store.save_project_ad_settings(pid, ad_title=" \n ")
    html, _ = build_ad_block(store.list_ad_projects(account_id=aid), seed_text="x")
    assert "Полное название 1234" in html


def test_short_title_marks_only_existing_usages_and_noop_does_not_dirty(store):
    aid = store.add_account(login="mapping", site_user_id=1)
    owner, first, second = [book(store, aid, rid) for rid in (100, 101, 102)]
    ad1 = save_ad(store, owner, 777, first)
    ad2 = save_ad(store, owner, 778, second)
    store.save_project_ad_settings(first, ad_title="Короткое")
    rows = {r["id"]: r["needs_regen"] for r in store._conn.execute("SELECT id, needs_regen FROM chapter_ads")}
    assert rows == {ad1: 1, ad2: 0}
    store.clear_chapter_ad_regen_flag(owner, 777)
    store.save_project_ad_settings(first, ad_title="Короткое")
    assert store.get_project_ad_summary(owner)["pending_regen"] == 0


def test_pool_change_invalidates_only_its_account_and_tag_removal_invalidates(store):
    aid = store.add_account(login="one", site_user_id=1)
    other = store.add_account(login="two", site_user_id=2)
    owner, advertised = book(store, aid, 100), book(store, aid, 101)
    other_owner, other_book = book(store, other, 200), book(store, other, 201)
    save_ad(store, owner, 777, advertised)
    save_ad(store, other_owner, 888, other_book)
    store.save_account_ad_settings(aid, pool_mode="new", project_changes=[{"id": advertised, "ads_is_new": True}])
    assert store.get_project_ad_summary(owner)["pending_regen"] == 1
    assert store.get_project_ad_summary(other_owner)["pending_regen"] == 0
    store.clear_chapter_ad_regen_flag(owner, 777)
    store.save_project_ad_settings(advertised, ads_is_new=False)
    assert store.get_project_ad_summary(owner)["pending_regen"] == 1


def test_settings_survive_reopen_and_remote_metadata_refresh(tmp_path):
    path = tmp_path / "durable.sqlite3"
    store = ProjectStore(path)
    aid = store.add_account(login="durable", site_user_id=1)
    pid = book(store, aid, 9000)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=8000,
                                   project_changes=[{"id": pid, "ad_title": "Сокращение", "ads_is_new": True, "ads_new_excluded": True}])
    store.replace_rulate_chapter_snapshot(pid, [], cover_url="https://img.example/refreshed.jpg")
    store.close()
    reopened = ProjectStore(path)
    try:
        assert reopened.get_account_ad_settings(aid) == {"ads_pool_mode": "new", "ads_new_min_book_id": 8000}
        summary = reopened.get_project_ad_summary(pid)
        assert summary["ad_title"] == "Сокращение" and summary["ads_is_new"] and summary["ads_new_excluded"]
        assert pool_ids(reopened, aid) == set()
    finally:
        reopened.close()


def test_existing_database_migrates_without_changing_titles_or_exclusions(tmp_path, monkeypatch):
    from full_cycle_app.storage import schema
    new_fields = {"ad_title", "ads_is_new", "ads_new_excluded", "ads_pool_mode", "ads_new_min_book_id", "ads_settings_revision"}
    path = tmp_path / "legacy.sqlite3"
    with monkeypatch.context() as m:
        m.setattr(schema, "COMPATIBILITY_OPERATIONS", tuple(op for op in schema.COMPATIBILITY_OPERATIONS
                                                          if not (op[0] == "column" and op[2] in new_fields)))
        legacy = ProjectStore(path)
        aid = legacy.add_account(login="legacy", site_user_id=1)
        pid = book(legacy, aid, 1000)
        legacy.set_project_ads_excluded(pid, True)
        legacy.close()
    upgraded = ProjectStore(path)
    try:
        assert upgraded.get_account_ad_settings(aid) == {"ads_pool_mode": "all", "ads_new_min_book_id": 0}
        row = upgraded.get_project(pid)
        assert row["title_ru"] == "Полное название 1000" and row["ads_excluded"] == 1
        assert row["ad_title"] == "" and row["ads_is_new"] == 0 and row["ads_new_excluded"] == 0
    finally:
        upgraded.close()


def test_invalid_cross_account_edit_rolls_back_whole_save(store):
    aid = store.add_account(login="one", site_user_id=1)
    other = store.add_account(login="two", site_user_id=2)
    pid, foreign = book(store, aid, 100), book(store, other, 200)
    with pytest.raises(ValueError, match="аккаунте"):
        store.save_account_ad_settings(aid, pool_mode="new", min_book_id=50, project_changes=[
            {"id": pid, "ad_title": "Must roll back"}, {"id": foreign, "ads_is_new": True},
        ])
    assert store.get_project(pid)["ad_title"] == ""
    assert store.get_account_ad_settings(aid)["ads_pool_mode"] == "all"


def test_late_worker_result_keeps_pending_flag_after_pool_changed(store):
    aid = store.add_account(login="inflight", site_user_id=1)
    owner, advertised = book(store, aid, 100), book(store, aid, 200)
    html, chosen = build_ad_block(store.list_ad_projects(exclude_project_id=owner), seed_text="chapter")
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=300)
    store.upsert_chapter_ad(owner_project_id=owner, rulate_chapter_id=777, chapter_url="chapter",
                           ad_html=html, chosen_projects=chosen)
    assert store.get_project_ad_summary(owner)["pending_regen"] == 1


@pytest.mark.parametrize("settings", [{"pool_mode": "unknown"}, {"min_book_id": -1}, {"min_book_id": 2**31}])
def test_invalid_settings_rejected(store, settings):
    aid = store.add_account(login="invalid", site_user_id=1)
    with pytest.raises(ValueError):
        store.save_account_ad_settings(aid, **settings)
