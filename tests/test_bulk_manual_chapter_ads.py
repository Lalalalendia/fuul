"""Regression tests for manual, cross-book first/last chapter advertising."""

from __future__ import annotations

from pathlib import Path

import pytest

from full_cycle_app.advertising.bulk import prepare_bulk_chapter_ads
from full_cycle_app.advertising.block import AD_BLOCK_MARKER
from full_cycle_app.storage.store import ProjectStore


@pytest.fixture
def case(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    first = store.add_account(login="ad-work", site_user_id=41)
    second = store.add_account(login="ad-other", site_user_id=42)

    def book(site_id, account=first, cover=True):
        pid = store.add_project(
            account_id=account,
            rulate_book_id=site_id,
            rulate_url=f"https://tl.rulate.ru/book/{site_id}",
            title_ru=f"Книга {site_id}",
        )
        if cover:
            store.update_project_cover(pid, f"https://images.test/{site_id}.jpg")
        return pid

    def chapters(pid, site_id, ids=(99, 100, 101)):
        store.replace_rulate_chapter_snapshot(pid, [
            {
                "rulate_chapter_id": rid,
                "chapter_title": f"Глава {ordinal}",
                "toc_order": ordinal,
                "chapter_url": f"https://tl.rulate.ru/book/{site_id}/{rid}",
            }
            for ordinal, rid in enumerate(ids, start=1)
        ])

    try:
        yield store, first, second, book, chapters
    finally:
        store.close()


def plan(case, *, owners, advertised, position="first", aid=None):
    store, account_id, *_ = case
    return prepare_bulk_chapter_ads(
        store, account_id=aid if aid is not None else account_id,
        owner_project_ids=list(owners), advertised_project_ids=list(advertised),
        position=position,
    )


def test_selected_owner_books_are_edited_only_in_first_or_last_toc_chapter(case):
    store, aid, _, book, chapters = case
    a, b, promo = book(500), book(501), book(502)
    chapters(a, 500, (110, 111, 112))
    chapters(b, 501, (210, 211, 212))
    early = plan(case, owners=[b, a], advertised=[promo], position="first")
    assert [(t["owner_project_id"], t["rulate_chapter_id"]) for t in early["tasks"]] == [(b, 210), (a, 110)]
    late = plan(case, owners=[b, a], advertised=[promo], position="last")
    assert [(t["owner_project_id"], t["rulate_chapter_id"]) for t in late["tasks"]] == [(b, 212), (a, 112)]
    assert len(late["tasks"]) == 2
    assert all(AD_BLOCK_MARKER in t["ad_html"] for t in late["tasks"])
    assert all(t["chosen_projects"][0]["id"] == promo for t in late["tasks"])
    assert not list(store._conn.execute("SELECT * FROM chapter_ads"))  # no premature DB writes


def test_selected_advertised_books_ignore_automatic_new_only_pool(case):
    store, aid, _, book, chapters = case
    a, promo = book(700), book(701)
    chapters(a, 700)
    store.save_account_ad_settings(aid, pool_mode="new", min_book_id=3000)
    assert store.list_ad_projects(account_id=aid) == []
    result = plan(case, owners=[a], advertised=[promo], position="last")
    assert result["tasks"][0]["chosen_projects"][0]["id"] == promo


def test_self_advertising_is_removed_and_empty_selection_skipped(case):
    store, aid, _, book, chapters = case
    a, b = book(800), book(801)
    chapters(a, 800)
    chapters(b, 801)
    result = plan(case, owners=[a, b], advertised=[a], position="first")
    assert [t["owner_project_id"] for t in result["tasks"]] == [b]
    assert result["skipped"][0]["project_id"] == a
    assert [r["id"] for r in result["tasks"][0]["chosen_projects"]] == [a]
    with pytest.raises(ValueError, match="Нет глав"):
        plan(case, owners=[a], advertised=[a])


def test_missing_toc_skipped_and_unrelated_owners_do_not_get_modified(case):
    store, aid, _, book, chapters = case
    missing, ready, promo = book(900), book(901), book(902)
    chapters(ready, 901)
    result = plan(case, owners=[missing, ready], advertised=[promo], position="last")
    assert [t["owner_project_id"] for t in result["tasks"]] == [ready]
    assert result["skipped"][0]["project_id"] == missing
    assert list(store._conn.execute("SELECT * FROM chapter_ads")) == []


def test_cross_account_and_unavailable_advertised_book_rejected(case):
    store, aid, second, book, chapters = case
    local, promo, foreign = book(1000), book(1001), book(1002, account=second)
    coverless = book(1003, cover=False)
    chapters(local, 1000)
    with pytest.raises(ValueError, match="не принадлежит"):
        plan(case, owners=[local], advertised=[foreign])
    with pytest.raises(ValueError, match="не принадлежит"):
        plan(case, owners=[foreign], advertised=[promo])
    with pytest.raises(ValueError, match="обложку"):
        plan(case, owners=[local], advertised=[coverless])
    store.set_project_ads_excluded(promo, True)
    with pytest.raises(ValueError, match="Исключена"):
        plan(case, owners=[local], advertised=[promo])


def test_multiple_selected_ads_and_duplicate_covers_fail_closed(case):
    store, aid, _, book, chapters = case
    owner = book(1100)
    chapters(owner, 1100)
    subjects = [book(i) for i in range(1101, 1106)]
    with pytest.raises(ValueError, match="четырёх"):
        plan(case, owners=[owner], advertised=subjects)
    store.update_project_cover(subjects[1], "https://images.test/1101.jpg")
    result = plan(case, owners=[owner], advertised=[subjects[0]])
    assert len(result["tasks"]) == 1
    with pytest.raises(ValueError, match="нет глав|Нет глав|нет глав, в которые"):
        plan(case, owners=[owner], advertised=subjects[:2])


def test_empty_options_invalid_position_and_preset_are_rejected(case):
    store, aid, _, book, chapters = case
    owner, promo = book(1200), book(1201)
    chapters(owner, 1200)
    with pytest.raises(ValueError, match="первую или последнюю"):
        plan(case, owners=[owner], advertised=[promo], position="middle")
    with pytest.raises(ValueError, match="Выберите книги"):
        plan(case, owners=[owner], advertised=[])
    with pytest.raises(ValueError, match="Не выбраны"):
        plan(case, owners=[], advertised=[promo])


def test_main_window_wiring_and_stop_control_are_present():
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"
    shell = (root / "ui/main_window/shell.py").read_text(encoding="utf8")
    projects = (root / "ui/main_window/projects.py").read_text(encoding="utf8")
    rulate = (root / "ui/main_window/rulate.py").read_text(encoding="utf8")
    dialog = (root / "advertising/ui/bulk.py").read_text(encoding="utf8")
    worker = (root / "advertising/maintenance.py").read_text(encoding="utf8")
    assert 'QPushButton("Реклама")' in shell
    assert 'QPushButton("Стоп рекламы")' in shell
    assert 'self._selected_projects()' in projects
    assert 'start_bulk(' in projects
    assert 'self._chapter_ads_controller.stop()' in projects
    assert 'QPushButton("Добавить в последнюю главу")' in dialog
    assert 'QPushButton("В первую главу (заменить рекламу)")' in dialog
    assert 'def _on_chapter_ads_finished' in rulate
    assert 'owner_project_id = int(data.get("owner_project_id")' in worker
    assert 'HTTP 429' in worker
