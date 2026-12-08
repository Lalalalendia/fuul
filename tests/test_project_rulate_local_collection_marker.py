from __future__ import annotations

from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _project(store: ProjectStore, account_id: int, book_id: int, chapter_count: int) -> int:
    return store.add_project(
        account_id=account_id,
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=f"Book {book_id}",
        rulate_chapter_count=chapter_count,
    )


def test_project_list_row_exposes_local_rulate_sync_counts(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="Atarax", site_user_id=9001)
        project_id = _project(store, account_id, 8801, 3)
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {"rulate_chapter_id": 1, "chapter_index": 1, "chapter_title": "1", "chapter_url": "u1", "is_paid": False},
                {"rulate_chapter_id": 2, "chapter_index": 2, "chapter_title": "2", "chapter_url": "u2", "is_paid": False},
                {"rulate_chapter_id": 3, "chapter_index": 3, "chapter_title": "3", "chapter_url": "u3", "is_paid": False},
            ],
        )
        store.save_rulate_chapter_text(project_id, 1, "<p>one</p>")
        store.save_rulate_chapter_text(project_id, 2, "<p>two</p>")
        row = store.get_project_list_row(project_id)
        assert row is not None
        assert int(row["rulate_chapter_count"]) == 3
        assert int(row["rulate_local_total_count"]) == 3
        assert int(row["rulate_synced_chapter_count"]) == 2
    finally:
        store.close()


def test_table_model_source_marks_complete_local_collection_in_chapters_column():
    source = (
        Path(__file__).resolve().parents[1]
        / "src/full_cycle_app/projects/ui/table_model.py"
    ).read_text(encoding="utf-8")
    assert 'if col == ProjectColumns.COL_CHAPTERS and bool(row.get("_chapters_complete_local")):' in source
    assert 'return QColor("#d9f2d9")' in source
    assert 'return str(row.get("_chapters_tip") or "")' in source
