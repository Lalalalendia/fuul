"""Offline regressions for the two live Rulate taxonomy layouts."""
from __future__ import annotations

import json
from full_cycle_app.rulate.book_rescue import extract_book_taxonomy
from full_cycle_app.storage.store import ProjectStore


def test_real_book_card_p_strong_em_layout_and_no_ad_pollution() -> None:
    html = """
        <aside><p><strong>Тэги:</strong><em><a>Реклама</a></em></p></aside>
        <article id="Info">
          <p><strong>Жанры:</strong>
            <em><a href="/search?genres%5B0%5D=2">боевик</a>
                <a href="/search?genres%5B0%5D=3">боевые искусства</a></em></p>
          <p><strong>Тэги:</strong>
            <em><a href="/search?tags%5B0%5D=570">сильный главный герой</a>
                <a href="/search?tags%5B0%5D=1302">реинкарнация</a>
                <a href="/search?tags%5B0%5D=1302">реинкарнация</a></em></p>
        </article>
    """
    assert extract_book_taxonomy(html) == {
        "genres": ["боевик", "боевые искусства"],
        "tags": ["сильный главный герой", "реинкарнация"],
    }


def test_unrecognized_field_is_not_an_empty_field() -> None:
    assert extract_book_taxonomy('<div id="Info"><p><strong>Жанры:</strong><em></em></p></div>') == {
        "genres": [], "tags": None,
    }


def test_bulk_metadata_updates_only_found_fields_and_preserves_chapters(tmp_path) -> None:
    store = ProjectStore(tmp_path / "database.sqlite3")
    try:
        aid = store.add_account(login="test-rulate", site_user_id=107, account_url="https://tl.rulate.ru/users/107")
        pid = store.add_project(
            rulate_book_id=178, rulate_url="https://tl.rulate.ru/book/178",
            title_ru="Проверка", account_id=aid,
        )
        store.replace_rulate_chapter_snapshot(
            pid,
            [{"rulate_chapter_id": 42, "chapter_url": "https://tl.rulate.ru/book/178/42"}],
            genres=["фэнтези"], tags=["попаданцы"],
        )
        store.save_rulate_chapter_text(pid, 42, "<p>Уже скачанный текст</p>")
        metadata = store.update_rulate_book_taxonomy(pid, genres=["боевик"], tags=None)
        assert metadata == {"genres_updated": True, "tags_updated": False}
        project = store.get_project(pid)
        assert json.loads(project["rulate_genres_json"]) == ["боевик"]
        assert json.loads(project["rulate_tags_json"]) == ["попаданцы"]
        assert int(project["rulate_genres_seen"]) == 1
        assert int(project["rulate_tags_seen"]) == 1
        assert store.rulate_sync_counts(pid) == {"total": 1, "synced": 1, "failed": 0}
        assert store.list_rulate_chapters(pid)[0]["chapter_html"] == "<p>Уже скачанный текст</p>"
        store.update_rulate_book_taxonomy(pid, tags=[])
        assert json.loads(store.get_project(pid)["rulate_tags_json"]) == []
    finally:
        store.close()
