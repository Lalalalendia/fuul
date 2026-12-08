"""Contract tests for positional Rulate file reupload; no browser or Qt needed."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from full_cycle_app.publishing.file_reupload import (
    build_file_reupload_pairs, prepare_file_reupload_chapters,
    save_reupload_backup, validate_file_reupload_targets,
)
from full_cycle_app.storage.store import ProjectStore


def _remote(ids=(101, 102, 103), book_id=7001):
    return [
        {
            "rulate_chapter_id": rid,
            "rulate_book_id": book_id,
            "chapter_title": f"Глава {position}",
            "chapter_url": f"https://tl.rulate.ru/book/{book_id}/{rid}",
            "chapter_html": f"<p>Старый текст {position}</p>",
        }
        for position, rid in enumerate(ids, 1)
    ]


def _file(first=60, count=3):
    return [
        {
            "chapter_index": first + i,
            "chapter_title": f"Глава {first + i}",
            "translated_text": f"Новый текст {first + i}\n\nВторая строка < & >",
            "origin": "translation.epub",
        }
        for i in range(count)
    ]


def test_first_chapter_1_is_replaced_with_first_selected_chapter_60():
    pairs = build_file_reupload_pairs(_remote(), _file())
    assert [item["rulate_chapter_id"] for item in pairs] == [101, 102, 103]
    assert [item["new_title"] for item in pairs] == ["Глава 60", "Глава 61", "Глава 62"]
    assert "Новый текст 60" in pairs[0]["chapter_html"]
    assert "&lt; &amp; &gt;" in pairs[0]["chapter_html"]
    assert "Глава 60" not in pairs[0]["chapter_html"]


def test_target_order_not_numeric_rulate_id_or_number():
    pairs = build_file_reupload_pairs(_remote(ids=(103, 101, 102)), _file(first=60))
    assert [(p["rulate_chapter_id"], p["new_title"]) for p in pairs] == [
        (103, "Глава 60"), (101, "Глава 61"), (102, "Глава 62")
    ]


def test_unequal_counts_skip_excess_targets_without_shifting():
    pairs = build_file_reupload_pairs(_remote(), _file(count=2))
    assert [p["rulate_chapter_id"] for p in pairs] == [101, 102]


def test_can_manual_rearrange_and_skip():
    pairs = build_file_reupload_pairs(_remote(), _file(), [2, None, 0])
    assert [(p["rulate_chapter_id"], p["new_title"]) for p in pairs] == [
        (101, "Глава 62"), (103, "Глава 60")
    ]


@pytest.mark.parametrize("positions", [[0, 0, 2], [5, None, None], [None, None, None], [0]])
def test_reject_invalid_mapping(positions):
    with pytest.raises(ValueError):
        build_file_reupload_pairs(_remote(), _file(), positions)


def test_reject_empty_new_title_or_text():
    bad = _file(count=1)
    bad[0]["chapter_title"] = "  "
    with pytest.raises(ValueError, match="название"):
        build_file_reupload_pairs(_remote(), bad)
    bad[0]["chapter_title"] = "Глава 60"
    bad[0]["translated_text"] = "  "
    with pytest.raises(ValueError, match="текст"):
        build_file_reupload_pairs(_remote(), bad)


def test_remote_url_preflight_refuses_cross_book_and_bad_host():
    validate_file_reupload_targets(_remote())
    altered = _remote()
    altered[0]["chapter_url"] = "https://tl.rulate.ru/book/9999/101"
    with pytest.raises(ValueError, match="не совпадает"):
        validate_file_reupload_targets(altered)
    altered = _remote()
    altered[0]["chapter_url"] = "https://rulate.evil.example/book/7001/101"
    with pytest.raises(ValueError):
        validate_file_reupload_targets(altered)


def test_pre_upload_backup_preserves_old_titles_and_texts(tmp_path):
    remote = _remote()
    remote[1]["chapter_html"] = ""
    location = save_reupload_backup(tmp_path, 10, remote)
    assert location.is_file()
    payload = json.loads(location.read_text(encoding="utf-8"))
    assert payload["project_id"] == 10
    assert payload["chapters"][0]["old_title"] == "Глава 1"
    assert "Старый текст" in payload["chapters"][0]["old_html"]
    assert payload["chapters"][1]["old_body_available"] is False


def test_store_updates_only_remote_snapshot_not_local_linked_translation(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="demo", site_user_id=1)
        pid = store.add_project(rulate_book_id=7001, rulate_url="https://tl.rulate.ru/book/7001", title_ru="Книга", account_id=account_id)
        sid = store.add_or_update_source(project_id=pid, source_book_id=1, source_url="https://example.com/book/1", domain="example.com", external_book_id="1", toc_count=1)
        store.save_source_chapters(project_source_id=sid, chapters=[{"chapter_index": 1, "chapter_title": "Оригинал 1", "chapter_url": "https://example.com/1", "source_text": "Оригинальный текст", "parse_status": "saved"}])
        store.replace_rulate_chapter_snapshot(pid, [{"toc_order": 4, "rulate_chapter_id": 101, "chapter_number": 1, "chapter_title": "Глава 1", "chapter_url": "https://tl.rulate.ru/book/7001/101", "chapter_status": "3"}])
        store.add_source_rulate_links(pid, sid, [1], [101])
        before = store.get_source_chapter(sid, 1)
        store.mark_rulate_chapter_reuploaded(
            pid, 101, chapter_title="Глава 60", chapter_html="<p>Новый текст</p>", mark_source_published=False,
        )
        after = store.get_source_chapter(sid, 1)
        chapter = store.list_rulate_chapters(pid)[0]
        assert after["publish_status"] == before["publish_status"]
        assert after["chapter_title"] == before["chapter_title"]
        assert chapter["chapter_title"] == "Глава 60"
        assert chapter["chapter_number"] == 60
        assert chapter["toc_order"] == 4
        assert chapter["rulate_chapter_id"] == 101
        assert chapter["chapter_html"] == "<p>Новый текст</p>"
    finally:
        store.close()


def test_entrypoint_and_worker_safety_contracts():
    base = Path("src/full_cycle_app")
    card = (base / "projects/ui/card/shell.py").read_text(encoding="utf-8")
    signals = (base / "projects/ui/dialogs.py").read_text(encoding="utf-8")
    wiring = (base / "ui/main_window/projects.py").read_text(encoding="utf-8")
    controller = (base / "publishing/chapter_maintenance.py").read_text(encoding="utf-8")
    upload = (base / "publishing/chapter_upload.py").read_text(encoding="utf-8")
    assert "Перевыкладка из файла" in card
    assert "file_reupload_requested = pyqtSignal(object)" in signals
    assert "dialog.file_reupload_requested.connect(self._reupload_rulate_chapters_from_file)" in wiring
    assert "start_reupload_from_file" in controller
    assert "mark_source_published=not bool(data.get(\"from_file\"))" in controller
    assert "save_reupload_backup" in controller
    assert 'preserve_settings="file_reupload" in payload' in controller
    assert "if not preserve_settings:" in upload


def test_prepare_file_chapters_uses_first_numbered_heading_and_removes_duplicate():
    chapter = [{
        "chapter_title": "book part one", "chapter_index": 1,
        "translated_text": "Глава 60. Начало\nПервый абзац.\n\nВторой абзац.",
    }]
    processed = prepare_file_reupload_chapters(chapter)
    assert processed[0]["chapter_title"] == "Глава 60. Начало"
    assert processed[0]["chapter_index"] == 60
    assert processed[0]["translated_text"].startswith("Первый абзац")
    assert "Глава 60" not in processed[0]["translated_html"]


def test_prepare_file_chapters_does_not_drop_content_without_body():
    chapter = [{"chapter_title": "Глава 60", "translated_text": "Глава 60"}]
    assert prepare_file_reupload_chapters(chapter)[0]["translated_text"] == "Глава 60"
