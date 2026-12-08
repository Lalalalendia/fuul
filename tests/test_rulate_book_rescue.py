"""Offline contract tests for Rulate book backup and cover/taxonomy snapshot."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from full_cycle_app.rulate.book_rescue import (
    export_rulate_book_archive, extract_book_taxonomy, store_book_cover_from_page,
)
from full_cycle_app.storage.store import ProjectStore


def _store(tmp_path: Path) -> tuple[ProjectStore, int]:
    store = ProjectStore(tmp_path / "book.sqlite3")
    account_id = store.add_account(login="backup-account", site_user_id=177, account_url="https://tl.rulate.ru/users/177")
    pid = store.add_project(
        rulate_book_id=87096, rulate_url="https://tl.rulate.ru/book/87096",
        title_ru="Моя тестовая книга", account_id=account_id,
    )
    return store, pid


def _chapter(id_: int, index: int):
    return {
        "toc_order": index, "rulate_chapter_id": id_, "chapter_number": index,
        "chapter_title": f"Глава {index}",
        "chapter_url": f"https://tl.rulate.ru/book/87096/{id_}",
    }


def test_extracts_genres_and_tags_only_from_book_info() -> None:
    page = """
        <aside><dl><dt>Жанры</dt><dd><a>Реклама</a></dd></dl></aside>
        <section id="Info"><dl class="info">
          <dt>Жанры:</dt><dd><a href="/genre/1">Фэнтези</a> <a href="/genre/2">Попаданцы</a></dd>
          <dt>Тэги:</dt><dd><a>Система</a> <a>ГГ мужчина</a><a>Система</a></dd>
        </dl></section>
    """
    assert extract_book_taxonomy(page) == {
        "genres": ["Фэнтези", "Попаданцы"], "tags": ["Система", "ГГ мужчина"]
    }
    assert extract_book_taxonomy('<div id="Info"><h1>Book</h1></div>') == {"genres": None, "tags": None}
    assert extract_book_taxonomy('<div id="Info"><dl><dt>Теги:</dt><dd></dd></dl></div>') == {"genres": None, "tags": []}


def test_rescue_export_contains_html_text_cover_and_taxonomy(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(
            pid, [_chapter(1001, 1), _chapter(1002, 2)],
            cover_url="https://tl.rulate.ru/i/book/1/2/3-220220.jpg",
            genres=["фэнтези", "фанфик"], tags=["марвел", "система"],
        )
        store.save_rulate_chapter_text(pid, 1001, "<p>Привет <b>мир</b></p>")
        store.save_rulate_chapter_text(pid, 1002, "<p>Текст второй главы</p>")
        cover = b"\xff\xd8\xfffake-jpeg-binary"
        store.save_rulate_book_cover(pid, "https://tl.rulate.ru/i/book/1/2/3-220220.jpg", cover, "jpg")
        target = tmp_path / "book.zip"
        result = export_rulate_book_archive(store, pid, target)
        assert result["complete"] is True
        assert result["chapters_saved"] == 2
        assert result["chapters_missing"] == 0
        assert result["cover_saved"] is True
        with ZipFile(target) as archive:
            m = json.loads(archive.read("manifest.json"))
            assert m["book"]["genres"] == ["фэнтези", "фанфик"]
            assert m["book"]["tags"] == ["марвел", "система"]
            assert m["book"]["cover_file"] == "cover.jpg"
            assert archive.read("cover.jpg") == cover
            name = m["chapters"][0]["html_file"]
            assert archive.read(name) == b"<p>\xd0\x9f\xd1\x80\xd0\xb8\xd0\xb2\xd0\xb5\xd1\x82 <b>\xd0\xbc\xd0\xb8\xd1\x80</b></p>"
            assert "Привет" in archive.read(m["chapters"][0]["text_file"]).decode()
            assert m["chapters"][0]["html_sha256"] == hashlib.sha256(archive.read(name)).hexdigest()
    finally:
        store.close()


def test_removed_chapters_are_preserved_and_reexportable(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(pid, [_chapter(1001, 1), _chapter(1002, 2)])
        store.save_rulate_chapter_text(pid, 1001, "<p>Должен остаться</p>")
        store.save_rulate_chapter_text(pid, 1002, "<p>Удалили на сайте</p>")
        store.replace_rulate_chapter_snapshot(pid, [_chapter(1001, 1)])
        assert [r["rulate_chapter_id"] for r in store.list_rulate_chapters(pid)] == [1001]
        assert store.list_rulate_rescued_chapters(pid)[0]["chapter_html"] == "<p>Удалили на сайте</p>"
        target = tmp_path / "backup.zip"
        result = export_rulate_book_archive(store, pid, target)
        assert result["chapters_saved"] == 2
        with ZipFile(target) as archive:
            assert len(json.loads(archive.read("manifest.json"))["chapters"]) == 2
        # Even an empty *valid* TOC should not delete the rescue copy.
        store.replace_rulate_chapter_snapshot(pid, [])
        target2 = tmp_path / "backup-after-removal.zip"
        result2 = export_rulate_book_archive(store, pid, target2)
        assert result2["chapters_saved"] == 2
        with ZipFile(target2) as archive:
            assert any(b"\xd0\x94\xd0\xbe\xd0\xbb\xd0\xb6" in archive.read(n)
                       for n in archive.namelist() if n.endswith(".html"))
    finally:
        store.close()


def test_missing_taxonomy_does_not_erase_last_good_metadata(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(pid, [_chapter(1001, 1)], genres=["боевая фантастика"], tags=["магия"])
        store.replace_rulate_chapter_snapshot(pid, [_chapter(1001, 1)], genres=None, tags=None)
        p = store.get_project(pid)
        assert json.loads(p["rulate_genres_json"]) == ["боевая фантастика"]
        assert json.loads(p["rulate_tags_json"]) == ["магия"]
        assert store.rulate_sync_counts(pid)["total"] == 1
    finally:
        store.close()


def test_cover_is_only_cached_if_actual_image_and_safe_host(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    try:
        class Response:
            ok = True
            headers = {"content-length": "12"}
            def body(self):
                return b"\xff\xd8\xffvalidcover"
        class Request:
            def __init__(self):
                self.urls = []
            def get(self, url, *, timeout):
                self.urls.append(url)
                return Response()
        class Context:
            def __init__(self):
                self.request = Request()
        class Page:
            def __init__(self):
                self.context = Context()
        page = Page()
        assert not store_book_cover_from_page(store, pid, page, "https://evil.org/i/book/1/2/3.jpg")
        assert not page.context.request.urls
        assert store_book_cover_from_page(store, pid, page, "https://tl.rulate.ru/i/book/1/2/3-220220.jpg")
        assert page.context.request.urls == ["https://tl.rulate.ru/i/book/1/2/3.jpg"]
        assert store.get_rulate_book_cover(pid)["content"].startswith(b"\xff\xd8\xff")
        # Cached image -> no network request; never replace with html redirect.
        assert store_book_cover_from_page(store, pid, page, "https://tl.rulate.ru/i/book/1/2/3-220220.jpg")
        assert len(page.context.request.urls) == 1
    finally:
        store.close()


def test_reopening_database_preserves_rescued_chapter_and_cached_cover(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    store.replace_rulate_chapter_snapshot(pid, [_chapter(3001, 3)], genres=["мистика"], tags=["готово"])
    store.save_rulate_chapter_text(pid, 3001, "<p>Навсегда</p>")
    store.save_rulate_book_cover(pid, "https://tl.rulate.ru/i/book/1/2/3.jpg", b"\xff\xd8\xffpersistent", "jpg")
    store.replace_rulate_chapter_snapshot(pid, [])
    store.close()

    reopened = ProjectStore(tmp_path / "book.sqlite3")
    try:
        assert len(reopened.list_rulate_rescued_chapters(pid)) == 1
        assert reopened.get_rulate_book_cover(pid)["content"].endswith(b"persistent")
        result = export_rulate_book_archive(reopened, pid, tmp_path / "after-restart.zip")
        assert result["chapters_saved"] == 1
        assert result["complete"] is False  # Can't verify a now-empty current TOC.
    finally:
        reopened.close()


def test_manifest_explicitly_marks_missing_content_and_taxonomy(tmp_path: Path) -> None:
    store, pid = _store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(pid, [_chapter(42, 1)])
        target = tmp_path / "partial.zip"
        result = export_rulate_book_archive(store, pid, target)
        assert result["complete"] is False
        assert result["chapters_missing"] == 1
        assert result["cover_saved"] is False
        assert result["metadata_complete"] is False
        with ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["chapters"][0]["saved"] is False
            assert manifest["chapters"][0]["html_file"] == ""
    finally:
        store.close()
