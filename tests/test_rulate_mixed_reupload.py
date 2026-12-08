"""The mixed Rulate operation: replace a selected prefix and publish file tail.

The real web operation is intentionally not run in offline tests.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from full_cycle_app.publishing.file_reupload import (
    build_file_new_publish_rows,
    build_file_reupload_pairs,
    prepare_new_file_publish_import,
    trailing_unmatched_file_positions,
)
from full_cycle_app.publishing.content import prepare_chapter_for_publish
from full_cycle_app.storage.store import ProjectStore


def _file(start=60, count=100):
    return [
        {"chapter_index": start + n, "chapter_title": f"Глава {start + n}",
         "translated_text": f"Текст главы {start + n}\n\nСимволы < & >",
         "origin": "book.epub"}
        for n in range(count)
    ]


def _remote(count=60):
    return [{"rulate_chapter_id": 19000 + n, "chapter_title": f"Глава {n + 1}"}
            for n in range(count)]


def test_60_replacements_plus_40_new_from_same_file():
    source = _file(count=100)
    remote = _remote(60)
    assignments = list(range(60))
    replacements = build_file_reupload_pairs(remote, source, assignments)
    extra_positions = trailing_unmatched_file_positions(len(source), assignments)
    new = build_file_new_publish_rows(source, assignments, extra_positions)
    assert len(replacements) == 60
    assert len(new) == 40
    assert replacements[0]["new_title"] == "Глава 60"
    assert replacements[-1]["new_title"] == "Глава 119"
    assert [n["new_title"] for n in new] == [f"Глава {n}" for n in range(120, 160)]
    assert all(row["is_paid"] and row["is_delayed"] for row in new)
    assert new[0]["file_position"] == 61
    assert "&lt; &amp; &gt;" in new[0]["chapter_html"]


def test_screenshot_74_existing_163_new():
    source = _file(start=60, count=237)
    ass = list(range(74))
    tail = trailing_unmatched_file_positions(len(source), ass)
    assert (len(tail), tail[0], tail[-1]) == (163, 74, 236)


def test_skipped_hole_is_not_automatically_published_as_new():
    source = _file(count=6)
    assignments = [0, None, 2]
    assert trailing_unmatched_file_positions(len(source), assignments) == [3, 4, 5]
    extra = build_file_new_publish_rows(source, assignments, [1, 3, 4, 5])
    assert [row["file_position"] for row in extra] == [2, 4, 5, 6]


def test_double_assignment_or_overlapping_new_selection_rejected():
    source = _file(count=6)
    with pytest.raises(ValueError, match="одновременно"):
        build_file_new_publish_rows(source, [0, 1], [1, 2])
    with pytest.raises(ValueError, match="дважды"):
        build_file_new_publish_rows(source, [0, 1], [2, 2])
    with pytest.raises(ValueError, match="несуществующ"):
        build_file_new_publish_rows(source, [0, 1], [7])


def test_paid_and_delayed_applies_only_to_new_rows():
    source = _file(count=4)
    settings = {2: (True, False), 3: (False, True)}
    new = build_file_new_publish_rows(source, [0, 1], [3, 2], options=settings)
    assert [(x["is_paid"], x["is_delayed"]) for x in new] == [(True, False), (False, True)]
    assert [x["file_position"] for x in new] == [3, 4]
    assert [x["chapter_index"] for x in source] == [60, 61, 62, 63]


def test_normal_publisher_gets_original_title_and_body_with_collision_free_indices(tmp_path):
    source = _file(start=120, count=3)
    new = build_file_new_publish_rows(source, [0], [1, 2])
    prepared = prepare_new_file_publish_import(new, start_index=5001)
    assert [row["chapter_index"] for row in prepared] == [5001, 5002]
    assert [row["chapter_title"] for row in prepared] == ["Глава 121", "Глава 122"]
    assert "<h2>Глава 121</h2>" in prepared[0]["translated_html"]
    store = ProjectStore(tmp_path / 'projects.sqlite3')
    try:
        aid = store.add_account(login='test', site_user_id=1888)
        pid = store.add_project(account_id=aid, rulate_book_id=1888,
                                rulate_url='https://tl.rulate.ru/book/1888', title_ru='test book')
        sid = store.add_or_update_source(
            project_id=pid, source_book_id=1,
            domain='file', external_book_id=f'prepared-translations-project-{pid}',
            source_url=f'file:///tmp/imported_{pid}.txt', toc_count=0,
        )
        result = store.import_prepared_chapter_translations(
            project_source_id=sid, translations=prepared,
        )
        assert result["imported"] == 2
        rows = store.list_source_chapters_by_indexes(sid, [5001, 5002])
        assert len(rows) == 2
        ready = [prepare_chapter_for_publish(row) for row in rows]
        assert [row["title"] for row in ready] == ["Глава 121", "Глава 122"]
        assert all("Глава 121" not in row["html"] for row in ready)
        assert "Текст главы 121" in ready[0]["html"]
        assert store.mark_publish_pending(project_source_id=sid, chapter_indexes=[5001, 5002]) == 2
        # Rulate remote IDs are saved by the normal publisher, not created locally.
    finally:
        store.close()


def test_gui_and_runtime_require_explicit_opt_in_and_use_normal_publisher():
    root = Path(__file__).resolve().parents[1] / 'src/full_cycle_app'
    dialog = (root / 'projects/ui/file_reupload.py').read_text(encoding='utf8')
    runtime = (root / 'ui/main_window/rulate.py').read_text(encoding='utf8')
    assert 'self.publish_extras.setChecked(False)' in dialog
    assert 'trailing_unmatched_file_positions' in dialog
    assert 'FileNewChapterSelectionDialog' in dialog
    assert 'settings.get(position, (True, True))' in dialog
    assert 'self._publisher_controller.start(PublishRequest(' in runtime
    assert 'QTimer.singleShot(0, self._start_pending_file_new_publishing)' in runtime
    assert 'self._pending_mixed_file_publish = None' in runtime
    assert 'if (action == "reupload" and failed == 0' in runtime
    assert 'self._project_store.import_prepared_chapter_translations(' in runtime
    assert 'ads_free=bool(pending.get("ads_free", False))' in runtime
    assert 'ads_paid=bool(pending.get("ads_paid", False))' in runtime


def test_new_chapters_default_to_paid_and_delayed_without_opening_settings_window():
    """The mapping dialog may publish tail chapters without opening the new-chapter picker."""
    source = _file(count=5)
    rows = build_file_new_publish_rows(source, [0, 1], [2, 3, 4], options={})
    assert [(row['is_paid'], row['is_delayed']) for row in rows] == [(True, True)] * 3


def test_explicit_unchecked_new_chapter_flags_survive_default_change():
    source = _file(count=5)
    # Unconfigured chapters use the new default; explicit changes are respected.
    rows = build_file_new_publish_rows(source, [0, 1], [2, 3, 4], options={
        3: (False, False),
        4: (True, False),
    })
    assert [(row['is_paid'], row['is_delayed']) for row in rows] == [
        (True, True), (False, False), (True, False),
    ]


def test_new_chapter_picker_shows_both_checked_by_default():
    source = (Path(__file__).resolve().parents[1] / 'src/full_cycle_app/projects/ui/file_reupload.py').read_text(encoding='utf-8')
    assert 'settings.get(position, (True, True))[col - 4]' in source
    assert 'settings[position] = (' in source
    assert 'self.table.item(row, 4).checkState() == Qt.CheckState.Checked' in source
    assert 'self.table.item(row, 5).checkState() == Qt.CheckState.Checked' in source
