"""Boosty table chapter counts must match the Rulate column on the main screen."""
from __future__ import annotations

from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def test_boosty_book_chapter_count_matches_main_table_across_rulate_accounts(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        a = store.add_account(login="a", site_user_id=2001)
        b = store.add_account(login="b", site_user_id=2002)
        p1 = store.add_project(
            rulate_book_id=1001, rulate_url="https://tl.rulate.ru/book/1001",
            title_ru="Первая", account_id=a, rulate_chapter_count=42,
        )
        p2 = store.add_project(
            rulate_book_id=1002, rulate_url="https://tl.rulate.ru/book/1002",
            title_ru="Вторая", account_id=b, rulate_chapter_count=337,
        )
        by_id = {row["project_id"]: row for row in store.list_boosty_book_summaries()}
        for pid, expected in ((p1, 42), (p2, 337)):
            assert by_id[pid]["rulate_chapter_count"] == expected
            assert by_id[pid]["rulate_chapter_count"] == store.get_project_list_row(pid)["rulate_chapter_count"]
        assert [r["rulate_chapter_count"] for r in store.list_boosty_book_summaries(a)] == [42]
        assert [r["rulate_chapter_count"] for r in store.list_boosty_book_summaries(b)] == [337]

        # The value is the existing cached metadata field; no need to count or parse chapters.
        with store._lock, store._conn:
            store._conn.execute("UPDATE projects SET rulate_chapter_count=351 WHERE id=?", (p2,))
        assert store.list_boosty_book_summaries(b)[0]["rulate_chapter_count"] == 351
    finally:
        store.close()


def test_boosty_ui_replaces_account_column_not_account_filter():
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "boosty"
    ui = (root / "manager_ui.py").read_text(encoding="utf-8")
    assert '"Название книги", "Глав в книге", "Частей"' in ui
    assert 'values = [book["title"], int(book.get("rulate_chapter_count") or 0)' in ui
    assert '"Аккаунт Rulate", "Частей"' not in ui
    assert 'self.rulate_combo.currentIndexChanged.connect(self._on_rulate_account_changed)' in ui
    assert 'settings.value("books_header_chapter_count")' in ui
