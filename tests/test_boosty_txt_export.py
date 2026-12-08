"""Boosty TXT export must be offline, lossless and safe to repeat."""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
import sqlite3

import pytest

from full_cycle_app.boosty.builder import build_post_plan
from full_cycle_app.boosty.txt_export import (
    DEFAULT_TXT_EXPORT_STATUSES,
    _safe_filename,
    export_boosty_parts_txt,
    export_saved_boosty_parts_txt,
)
from full_cycle_app.boosty.service import BoostyPlanningService
from full_cycle_app.storage.store import ProjectStore


def _post(part, *, body=None, status="ready", account_id=2, project_id=6, suffix=""):
    content = body if body is not None else f"Глава {part}\n\nТекст\n\nДиалог: — Привет.\n\nГлава 2\n\nФинал."
    return {
        "id": part, "project_id": project_id, "account_id": account_id,
        "part_number": part, "first_chapter_index": part * 10 - 9,
        "last_chapter_index": part * 10, "title": f"Книга, часть {part}{suffix}",
        "body_text": content, "status": status, "scheduled_at": "2030-01-01T12:00",
        "access_mode": "subscribers", "subscription_level_name": "VIP 200 руб.",
    }


def _read_literal(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return stream.read()


def test_export_exact_text_separate_titles_dates_and_utf8_notepad(tmp_path):
    original = "Глава 1\n\nПервый абзац.\r\n— Диалог.\r\n\r\nВторой абзац.\n\nГлава 2\n\nКонец."
    result = export_boosty_parts_txt(
        [_post(1, body=original)], tmp_path, book_title="Моя книга: начало / продолжение",
        rulate_book_id=123, creator_slug="ranobemen", project_id=6, account_id=2,
    )
    assert result.part_count == 1
    assert result.char_count == len(original)
    files = sorted(result.directory.glob("Часть_*.txt"))
    assert len(files) == 1
    assert files[0].read_bytes().startswith(b"\xef\xbb\xbf")
    assert _read_literal(files[0]) == original
    index = _read_literal(result.directory / "00_ЗАГОЛОВКИ_И_ДАТЫ.txt")
    assert "Книга, часть 1" in index and "2030-01-01 12:00" in index
    assert "VIP 200 руб." in index and "ranobemen" in index
    with (result.directory / "00_ПЛАН_ЧАСТЕЙ.csv").open(encoding="utf-8-sig", newline="") as fd:
        rows = list(csv.DictReader(fd, delimiter=";"))
    assert len(rows) == 1
    assert rows[0]["Заголовок для Boosty"] == "Книга, часть 1"
    assert rows[0]["Файл TXT"] == files[0].name
    assert rows[0]["Символов"] == str(len(original))
    assert "Моя книга_ начало _ продолжение" in result.directory.name


def test_export_does_not_mutate_input_or_touch_boosty(tmp_path):
    posts = [_post(7), _post(4)]
    original = [p.copy() for p in posts]
    result = export_boosty_parts_txt(posts, tmp_path, book_title="Тест")
    assert [p["part_number"] for p in posts] == [7, 4]
    assert posts == original
    assert [p.name for p in result.directory.glob("Часть_*.txt")]
    assert [p.name for p in sorted(result.directory.glob("Часть_*.txt"))] == [
        "Часть_0004_Главы_00031-00040.txt",
        "Часть_0007_Главы_00061-00070.txt",
    ]
    assert not any(p.suffix.lower() in {".db", ".sqlite", ".sqlite3"} for p in result.directory.iterdir())


def test_export_is_collision_safe_and_does_not_overwrite(tmp_path):
    first = export_boosty_parts_txt([_post(1)], tmp_path, book_title="Та же книга")
    first_file = next(first.directory.glob("Часть_*.txt"))
    second = export_boosty_parts_txt([_post(1, body="Обновлённый текст")], tmp_path, book_title="Та же книга")
    assert first.directory != second.directory
    assert _read_literal(first_file).startswith("Глава 1\n\n")
    assert _read_literal(next(second.directory.glob("Часть_*.txt"))) == "Обновлённый текст"


def test_atomic_on_failure_after_first_file(tmp_path):
    def fail(done, total):
        raise OSError("диск недоступен")
    with pytest.raises(OSError, match="диск недоступен"):
        export_boosty_parts_txt([_post(1), _post(2)], tmp_path, book_title="Книга", progress=fail)
    assert list(tmp_path.iterdir()) == []


def test_rejects_broken_duplicate_cross_book_and_cross_account(tmp_path):
    for posts, pattern in [
        ([_post(1), _post(1)], "дважды"),
        ([_post(1, body="")], "текста"),
        ([_post(1, account_id=10)], "другому Boosty"),
        ([_post(1, project_id=99)], "другой книге"),
        ([_post(1), _post(2, body=" ")], "текста"),
    ]:
        with pytest.raises(ValueError, match=pattern):
            export_boosty_parts_txt(posts, tmp_path, book_title="Книга", project_id=6, account_id=2)
    assert list(tmp_path.iterdir()) == []


def test_filename_safe_for_windows_reserved_names(tmp_path):
    for unsafe in ["CON", "AUX", "LPT2", "..", "http://book/name?x=*", "\\\\server\\share"]:
        clean = _safe_filename(unsafe)
        assert clean
        assert not any(c in clean for c in '/\\:*?"<>|')
        assert clean.upper() not in {"CON", "AUX", "LPT2"}
    result = export_boosty_parts_txt([_post(1)], tmp_path, book_title="\"/\\:<>?*|..")
    assert result.directory.is_dir()
    assert not any(c in result.directory.name for c in '/\\:*?"<>|')


def test_bulk_422_parts_offline_and_exact(tmp_path):
    posts = [_post(i, body=f"Глава {i}\n\n" + "Текст.\n\n" * 20) for i in range(1, 423)]
    progress = []
    result = export_boosty_parts_txt(posts, tmp_path, book_title="422 части", progress=lambda done, total: progress.append((done, total)))
    assert result.part_count == 422
    assert len(list(result.directory.glob("Часть_*.txt"))) == 422
    assert progress[0] == (1, 422) and progress[-1] == (422, 422)
    assert _read_literal(result.directory / "Часть_0422_Главы_04211-04220.txt") == posts[-1]["body_text"]


def test_dataclass_preview_exports_without_saving_db(tmp_path):
    rows = [dict(chapter_index=i, translated_text=f"Глава {i}\n\nТекст {i}.", translated_html="") for i in range(1, 5)]
    planned = build_post_plan(
        project_id=6, account_id=2, project_source_id=19, book_title="Название",
        chapter_rows=rows, first_part_number=1, first_publish_at=datetime(2035, 1, 1, 20),
        interval_days=1, char_limit=50, access_mode="public",
    )
    result = export_boosty_parts_txt(planned, tmp_path, book_title="Название", project_id=6, account_id=2)
    assert result.part_count == len(planned)
    assert [ _read_literal(p) for p in sorted(result.directory.glob("Часть_*.txt")) ] == [p.body_text for p in planned]
    index = _read_literal(result.directory / "00_ЗАГОЛОВКИ_И_ДАТЫ.txt")
    assert "Название(1)" in index and "preview" in index


def test_store_export_uses_saved_text_and_leaves_sqlite_unchanged(tmp_path):
    store = ProjectStore(tmp_path / "project.sqlite3")
    try:
        with store._lock, store._conn:
            pid = store._conn.execute("INSERT INTO projects(rulate_book_id,rulate_url,title_ru) VALUES (88,'https://tl.rulate.ru/book/88','Пример')").lastrowid
            sid = store._conn.execute("""INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count)
                VALUES (?,1,'https://example.org/1','example.org','one',2)""", (pid,)).lastrowid
            for i in (1, 2):
                text = f"Глава {i}\n\nСлово {i}.\n\nПродолжение."
                store._conn.execute("""INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,translated_text,
                     translated_text_len,translated_html,translation_status)
                     VALUES(?,?,?,?,?,?,'edited')""",
                     (sid, i, f"Глава {i}", text, len(text), f"<h2>Глава {i}</h2><p>Слово {i}.</p>"))
        account = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "profile")
        plan = BoostyPlanningService(store).preview_project(
            project_id=pid, account_id=account["id"], start_chapter_index=1,
            first_part_number=1, first_publish_at=datetime(2035, 1, 1, 20),
            interval_days=1, subscription_level_id=None, access_mode="public", max_chapters_per_part=1,
        )
        saved = BoostyPlanningService(store).save_preview(project_id=pid, posts=plan)
        assert len(saved) == 2
        expected = [post["body_text"] for post in saved]
        with sqlite3.connect(store.db_path) as sql:
            change_before = sql.total_changes
            state_before = list(sql.execute("SELECT id, status, remote_url FROM boosty_posts ORDER BY id"))
        report = export_saved_boosty_parts_txt(store, tmp_path / "TXT", project_id=pid,
            account_id=account["id"], post_ids=[post["id"] for post in saved],
            book_title="Пример", rulate_book_id=88, creator_slug="ranobemen")
        assert len(list(report.directory.glob("Часть_*.txt"))) == 2
        assert [_read_literal(p) for p in sorted(report.directory.glob("Часть_*.txt"))] == expected
        with sqlite3.connect(store.db_path) as sql:
            assert list(sql.execute("SELECT id, status, remote_url FROM boosty_posts ORDER BY id")) == state_before
            assert sql.total_changes == change_before
        # A different Boosty account cannot silently dump this account's posts.
        another = store.ensure_boosty_account(creator_slug="other", profile_dir=tmp_path / "other")
        with pytest.raises(ValueError, match="Boosty-аккаунту"):
            export_saved_boosty_parts_txt(store, tmp_path / "BAD", project_id=pid,
                account_id=another["id"], post_ids=[saved[0]["id"]], book_title="Пример")
        assert not (tmp_path / "BAD").exists() or not any(
            p.is_dir() and p.name.startswith("Boosty_TXT_") for p in (tmp_path / "BAD").iterdir()
        )
    finally:
        store.close()


def test_manager_and_preview_are_wired_without_silent_upload():
    from pathlib import Path
    root = Path(__file__).parents[1] / "src" / "full_cycle_app" / "boosty"
    manager = (root / "manager_ui.py").read_text(encoding="utf-8")
    quick = (root / "quick_ui.py").read_text(encoding="utf-8")
    assert "Выгрузить все готовые части в TXT" in manager
    assert "TXT выбранной части" in manager
    assert "self.export_all_txt_btn.clicked.connect(self.export_all_txt)" in manager
    assert "self.export_one_txt_btn.clicked.connect(self.export_selected_txt)" in manager
    assert "Выгрузить TXT без публикации" in quick
    assert "self.export_txt_btn.clicked.connect(self.export_preview_txt)" in quick
    assert DEFAULT_TXT_EXPORT_STATUSES == {"ready", "failed"}
