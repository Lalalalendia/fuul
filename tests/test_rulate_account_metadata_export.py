"""Account-level export: no network, no chapter bodies, no cover payloads."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from full_cycle_app.rulate.metadata_export import (
    build_account_metadata_export,
    write_account_metadata_json,
)
from full_cycle_app.storage.store import ProjectStore


def _new_project(store, account_id, book_id, title, count=0):
    return store.add_project(
        account_id=account_id,
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=title,
        rulate_chapter_count=count,
    )


def test_account_export_has_all_books_and_only_requested_metadata(tmp_path):
    db = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account = db.add_account(
            login="Атаракс", site_user_id=54321, account_url="https://tl.rulate.ru/users/54321",
            user_agent="SECRET-USER-AGENT",
        )
        other = db.add_account(login="other", site_user_id=98765)
        first = _new_project(db, account, 101, "Первый том", 3)
        second = _new_project(db, account, 102, "Другая книга", 0)
        third = _new_project(db, account, 103, "Архивная книга", 1)
        _new_project(db, other, 999, "Чужая книга", 0)
        db.set_project_lifecycle_status(third, "archive")
        db.add_or_update_source(
            project_id=first,
            source_book_id=100,
            source_url="https://timotxt.com/a/1",
            domain="timotxt.com",
            external_book_id="1",
            toc_count=88,
        )
        # Should not create a second source for the same URL discovered elsewhere.
        db.save_rulate_source_discovery(
            account_id=account, project_id=first, rulate_book_id=101,
            source_url="https://timotxt.com/a/1/", scan_status="found",
        )
        db.save_rulate_source_discovery(
            account_id=account, project_id=second, rulate_book_id=102,
            source_url="https://101kks.com/book/5.html", scan_status="found",
        )
        db.replace_rulate_chapter_snapshot(first, [
            {"toc_order": 2, "rulate_chapter_id": 152, "chapter_title": "Глава 2", "chapter_number": 2,
             "chapter_url": "https://tl.rulate.ru/book/101/152"},
            {"toc_order": 1, "rulate_chapter_id": 151, "chapter_title": "Глава 1", "chapter_number": 1,
             "chapter_url": "https://tl.rulate.ru/book/101/151"},
        ])
        db.save_rulate_chapter_text(first, 151, "<p>VERY_PRIVATE_CHAPTER_TEXT</p>")
        db.save_rulate_book_cover(first, "https://tl.rulate.ru/image.jpg", b"\x89PNGPRIVATEIMAGE", "png")
        db.replace_rulate_chapter_snapshot(third, [
            {"toc_order": 1, "rulate_chapter_id": 303, "chapter_title": "Глава 3", "chapter_url": "https://tl.rulate.ru/book/103/303"},
        ])
        result = build_account_metadata_export(db, account)
        assert result["format"] == "rulate_account_metadata"
        assert result["account"] == {
            "login": "Атаракс", "rulate_user_id": 54321,
            "url": "https://tl.rulate.ru/users/54321",
        }
        assert result["book_count"] == 3
        assert result["exported_chapter_count"] == 3
        assert result["books_with_incomplete_toc"] == 1
        assert [b["rulate_book_id"] for b in result["books"]] == [101, 102, 103]
        first_book, second_book, third_book = result["books"]
        assert first_book["title"] == "Первый том"
        assert first_book["url"] == "https://tl.rulate.ru/book/101"
        assert first_book["source"] == "https://timotxt.com/a/1"
        assert len(first_book["sources"]) == 1
        assert first_book["sources"][0]["domain"] == "timotxt.com"
        assert first_book["chapter_count"] == 2  # updated by the TOC snapshot
        assert first_book["exported_chapter_count"] == 2
        assert first_book["toc_complete"] is True
        assert [ch["title"] for ch in first_book["chapters"]] == ["Глава 1", "Глава 2"]
        assert [ch["url"] for ch in first_book["chapters"]] == [
            "https://tl.rulate.ru/book/101/151", "https://tl.rulate.ru/book/101/152",
        ]
        assert second_book["source"] == "https://101kks.com/book/5.html"
        assert second_book["sources"][0]["kind"] == "discovered"
        assert second_book["chapters"] == []
        assert second_book["toc_complete"] is False  # never collected: unknown
        assert third_book["toc_complete"] is True
        assert third_book["chapters"][0]["url"] == "https://tl.rulate.ru/book/103/303"

        output = write_account_metadata_json(result, tmp_path / "метаданные.json")
        content = output.read_text(encoding="utf-8")
        assert json.loads(content) == result
        for forbidden in (
            "VERY_PRIVATE_CHAPTER_TEXT", "PRIVATEIMAGE", "SECRET-USER-AGENT",
            "chapter_html", "cover_url", "cookie", "password", "source_text",
        ):
            assert forbidden not in content
    finally:
        db.close()


def test_partial_toc_is_distinguished_from_complete(tmp_path):
    db = ProjectStore(tmp_path / "db.sqlite3")
    try:
        aid = db.add_account(login="user", site_user_id=44)
        pid = _new_project(db, aid, 555, "Не все главы", 10)
        # Simulate stale site chapter count after a crash and a partial local TOC.
        db.replace_rulate_chapter_snapshot(pid, [
            {"rulate_chapter_id": 1, "chapter_title": "Начало", "chapter_url": "https://tl.rulate.ru/book/555/1"},
        ])
        with db._lock:
            db._conn.execute("UPDATE projects SET rulate_chapter_count = 10 WHERE id = ?", (pid,))
            db._conn.commit()
        result = build_account_metadata_export(db, aid)
        book = result["books"][0]
        assert book["chapter_count"] == 10
        assert book["exported_chapter_count"] == 1
        assert book["toc_complete"] is False
        assert result["books_with_incomplete_toc"] == 1
    finally:
        db.close()


def test_nonexistent_account_does_not_export_all_books(tmp_path):
    db = ProjectStore(tmp_path / "db.sqlite3")
    try:
        with pytest.raises(ValueError, match="выберите Rulate"):
            build_account_metadata_export(db, 0)
        with pytest.raises(ValueError, match="не найден"):
            build_account_metadata_export(db, 9999)
    finally:
        db.close()


def test_json_save_is_atomic_when_serialization_fails(tmp_path):
    destination = tmp_path / "already.json"
    destination.write_text("PREVIOUS", encoding="utf-8")
    with pytest.raises(TypeError):
        write_account_metadata_json({"not_json": object()}, destination)
    assert destination.read_text(encoding="utf-8") == "PREVIOUS"
    assert not list(tmp_path.glob(".rulate-metadata-*.tmp"))


def test_main_window_exposes_account_level_export_outside_book_selection():
    root = Path(__file__).resolve().parents[1] / "src/full_cycle_app/ui/main_window"
    shell = (root / "shell.py").read_text(encoding="utf-8")
    actions = (root / "projects.py").read_text(encoding="utf-8")
    assert 'QPushButton("Экспорт метаданных")' in shell
    assert "self.export_account_metadata_button.clicked.connect(self._export_account_metadata)" in shell
    assert "self.export_account_metadata_button.setEnabled(account_id > 0)" in actions
    assert "build_account_metadata_export(self._project_store, aid)" in actions
    assert "write_account_metadata_json(payload, target)" in actions
