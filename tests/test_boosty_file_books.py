from __future__ import annotations

from datetime import datetime

import pytest

from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.boosty.ready_text import rulate_ready_chapters
from full_cycle_app.boosty.service import BoostyPlanningService
from full_cycle_app.storage.store import ProjectStore


@pytest.fixture
def data(tmp_path):
    store = ProjectStore(tmp_path / "data" / "projects.sqlite3")
    owner = store.add_account(login="file-book", site_user_id=1)
    project = store.add_project(account_id=owner, rulate_book_id=100,
        rulate_url="https://tl.rulate.ru/book/100", title_ru="Книга из файла")
    account = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "profile")
    yield store, project, account["id"]
    store.close()


def preview(store, project, account, start=1):
    return BoostyPlanningService(store).preview_project(
        project_id=project, account_id=account, start_chapter_index=start, first_part_number=7,
        first_publish_at=datetime(2026, 10, 25, 12, 0), interval_days=1,
        subscription_level_id=None, access_mode="public",
    )


def seed_rulate(store, project, number, text):
    store.replace_rulate_chapter_snapshot(project, [{
        "rulate_chapter_id": 700 + number, "chapter_number": number, "chapter_title": f"Глава {number}. Готовая",
        "chapter_url": f"https://tl.rulate.ru/book/100/{700+number}",
    }])
    store.save_rulate_chapter_text(project, 700 + number, f"<h2>Глава {number}. Готовая</h2><p>{text}</p>")


def test_file_created_book_without_source_builds_persistent_queue_from_rulate(data):
    store, project, account = data
    assert store.list_sources(project) == []
    seed_rulate(store, project, 301, "Собранный русский текст.")
    before = store.list_rulate_chapters(project)
    posts = preview(store, project, account, start=301)
    assert posts[0].first_chapter_index == 301
    assert posts[0].body_text.count("Глава 301. Готовая") == 1
    assert "Собранный русский текст." in posts[0].body_text
    saved = BoostyPlanningService(store).save_preview(project_id=project, posts=posts)
    assert saved[0]["status"] == "ready" and saved[0]["project_source_id"] > 0
    assert store._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert store._conn.execute("SELECT COUNT(*) FROM source_chapters").fetchone()[0] == 0
    assert store.list_rulate_chapters(project) == before
    assert all(not row["auto_check"] for row in store.list_sources(project))
    store.save_rulate_chapter_text(project, 1001, "<p>Обновлённый текст.</p>")
    again = preview(store, project, account, start=301)
    assert "Обновлённый текст." in again[0].body_text
    assert len(store.list_sources(project)) == 1


def test_secondary_ready_file_source_outranks_untranslated_primary(data):
    store, project, account = data
    ready = store.add_or_update_source(project_id=project, source_book_id=1,
        source_url="file:///ready.txt", domain="file", external_book_id="file-ready", toc_count=2)
    store.save_source_chapters(project_source_id=ready, chapters=[
        {"chapter_index": 2, "source_text": "original", "parse_status": "saved"},
    ])
    store.save_chapter_translations(project_source_id=ready, translations=[
        {"chapter_index": 2, "translated_html": "<h2>Глава 2</h2><p>Перевод из файла.</p>", "translated_text": "Глава 2\n\nПеревод из файла."},
    ])
    original = store.add_or_update_source(project_id=project, source_book_id=2,
        source_url="https://example.test/2", domain="example.test", external_book_id="2", toc_count=50)
    assert original != ready
    posts = preview(store, project, account, start=2)
    assert posts[0].project_source_id == ready and "Перевод из файла." in posts[0].body_text


def test_missing_text_has_actionable_error_and_does_not_invent_translations(data):
    store, project, account = data
    with pytest.raises(ValueError, match="Готовые главы из файла"):
        preview(store, project, account)
    assert store.list_sources(project) == []
    sid = store.add_or_update_source(project_id=project, source_book_id=1,
        source_url="file:///original.txt", domain="file", external_book_id="original", toc_count=1)
    store.save_source_chapters(project_source_id=sid, chapters=[{"chapter_index": 1, "source_text": "原文只有中文", "parse_status": "saved"}])
    with pytest.raises(ValueError, match="Готовые главы из файла"):
        preview(store, project, account)
    assert store.get_source_chapter(sid, 1)["translation_status"] == ""


def test_rulate_fallback_keeps_existing_primary_source(data):
    store, project, account = data
    sid = store.add_or_update_source(project_id=project, source_book_id=1,
        source_url="https://example.test/1", domain="example.test", external_book_id="1", toc_count=20)
    seed_rulate(store, project, 1, "Текст на сайте.")
    preview(store, project, account)
    assert [row["id"] for row in store.list_sources(project) if row["is_primary"]] == [sid]


def test_cached_ad_cards_are_removed_and_prologue_title_is_not_duplicated():
    ad, _ = build_ad_block([{"id": 1, "rulate_book_id": 1, "rulate_url": "https://tl.rulate.ru/book/1",
                           "title_ru": "Реклама чужой книги", "cover_url": "https://img.example/1.jpg"}], seed_text="ad")
    rows = rulate_ready_chapters([{"chapter_number": 1, "chapter_title": "Пролог",
        "chapter_html": "<p>Пролог</p><p>Текст пролога.</p>" + ad}], start_chapter_index=1)
    assert rows[0]["translated_text"] == "Пролог\n\nТекст пролога."
    assert "Реклама чужой книги" not in rows[0]["translated_html"]


def test_repeated_cached_chapter_numbers_are_rejected():
    with pytest.raises(ValueError, match="повторяется номер главы"):
        rulate_ready_chapters([{"chapter_number": 1, "chapter_title": "Глава 1", "chapter_html": "<p>Текст</p>"}] * 2,
                              start_chapter_index=1)
