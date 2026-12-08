from __future__ import annotations

from pathlib import Path

from source_contracts import read_feature_source
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")
STORE = Path("src/full_cycle_app/storage/store.py")


def _make_store(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="reorder", site_user_id=94101)
    project_id = store.add_project(
        account_id=account_id,
        rulate_book_id=94102,
        rulate_url="https://tl.rulate.ru/book/94102",
        title_ru="Reorder",
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=94103,
        source_url="https://example.test/book/94103",
        domain="example.test",
        external_book_id="94103",
        toc_count=4,
    )
    numbers = [1, 3, 4, 2]
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {
                "chapter_index": index,
                "chapter_title": f"第{number}章 标题{number}",
                "chapter_url": f"https://example.test/{number}",
                "source_text": f"正文{number}",
                "parse_status": "saved",
            }
            for index, number in enumerate(numbers, start=1)
        ],
    )
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {
                "chapter_index": index,
                "translated_html": f"<h1>Глава {number}</h1><p>Текст {number}</p>",
                "translated_text": f"Глава {number}\nТекст {number}",
                "translation_status": "translated",
                "translation_source_hash": f"h{number}",
            }
            for index, number in enumerate(numbers, start=1)
        ],
    )
    store.replace_rulate_chapter_snapshot(
        project_id,
        [
            {
                "toc_order": index,
                "rulate_chapter_id": 95000 + number,
                "chapter_number": number,
                "chapter_title": f"Глава {number}",
                "chapter_url": f"https://tl.rulate.ru/book/94102/{95000 + number}",
            }
            for index, number in enumerate(numbers, start=1)
        ],
    )
    # These markers must follow source row identity through the index permutation.
    store.add_source_rulate_links(project_id, source_id, [2], [95003])
    store.add_source_rulate_links(project_id, source_id, [4], [95002])
    store.mark_glossary_chapters_processed(project_id, source_id, [2, 4])
    store.set_automation_cursor(project_id, 4, rulate_chapter_id=95002)
    return store, project_id, source_id


def test_reorder_source_chapters_moves_identity_and_linked_metadata_atomically(tmp_path: Path) -> None:
    store, project_id, source_id = _make_store(tmp_path)
    try:
        before = store.list_source_chapters(source_id)
        id_by_number = {
            int(row["chapter_title"].split("第", 1)[1].split("章", 1)[0]): int(row["id"])
            for row in before
        }
        store.save_translation_qc(
            project_source_id=source_id,
            chapter_index=2,
            qc={"severity": "warn", "issues": [{"key": "before-reorder"}]},
        )
        with store._lock:
            store._conn.execute(
                "UPDATE source_chapters SET translation_revision_id = 77, translation_quality_status = 'accepted' WHERE project_source_id = ? AND chapter_index = 2",
                (source_id,),
            )
            store._conn.commit()
        result = store.reorder_source_chapters(
            project_source_id=source_id,
            ordered_chapter_ids=[id_by_number[number] for number in [1, 2, 3, 4]],
        )

        after = store.list_source_chapters(source_id)
        assert [row["chapter_title"] for row in after] == [
            "第1章 标题1", "第2章 标题2", "第3章 标题3", "第4章 标题4"
        ]
        assert [int(row["chapter_index"]) for row in after] == [1, 2, 3, 4]
        assert [row["translated_text"].splitlines()[0] for row in after] == [
            "Глава 1", "Глава 2", "Глава 3", "Глава 4"
        ]
        assert result["chapter_index_by_id"][id_by_number[2]] == 2
        assert result["chapter_index_by_id"][id_by_number[3]] == 3
        moved_two = next(row for row in after if int(row["id"]) == id_by_number[2])
        assert int(moved_two["translation_revision_id"] or 0) == 0
        assert str(moved_two["translation_quality_status"] or "") == ""
        assert str(moved_two["translation_qc_json"] or "{}") == "{}"

        links = store.list_source_rulate_links(project_id, source_id)
        assert {(int(row["source_chapter_index"]), int(row["rulate_chapter_id"])) for row in links} == {
            (2, 95002),
            (3, 95003),
        }
        assert store.list_glossary_processed_chapter_indexes(project_id, source_id) == {2, 3}
        automation = store.get_automation_project_state(project_id)
        assert int(automation["last_auto_chapter_index"]) == 0
        assert int(automation["last_auto_rulate_id"]) == 0
    finally:
        store.close()


def test_reorder_accepts_translated_visible_subset_without_moving_hidden_slots(tmp_path: Path) -> None:
    store, _project_id, source_id = _make_store(tmp_path)
    try:
        rows = store.list_source_chapters(source_id)
        # Simulate an untranslated row hidden by the translation editor.
        hidden_id = int(rows[1]["id"])
        visible_ids = [int(rows[index]["id"]) for index in [0, 2, 3]]
        store.clear_chapter_translation(project_source_id=source_id, chapter_index=2)
        store.reorder_source_chapters(
            project_source_id=source_id,
            ordered_chapter_ids=[visible_ids[0], visible_ids[2], visible_ids[1]],
        )
        after = store.list_source_chapters(source_id)
        assert int(after[1]["id"]) == hidden_id
        assert [int(row["id"]) for row in after] == [visible_ids[0], hidden_id, visible_ids[2], visible_ids[1]]
    finally:
        store.close()


def test_project_manager_invalidates_path_sensitive_artifacts_after_reorder(tmp_path: Path) -> None:
    project_folder = tmp_path / "gemini" / "project_1"
    manager = TranslationProjectManager(str(project_folder))
    Path(manager.chapter_context_dir).mkdir(parents=True, exist_ok=True)
    (Path(manager.chapter_context_dir) / "ctx.json").write_text("{}", encoding="utf-8")
    Path(manager.chapter_context_conflicts_path).write_text("{}", encoding="utf-8")
    Path(manager.glossary_map_path).write_text('["OEBPS/chapters/chapter_000001.xhtml"]', encoding="utf-8")
    Path(manager._get_size_cache_path()).write_text("{}", encoding="utf-8")
    generated = project_folder / "chapter_000001_translated.html"
    generated.write_text("old", encoding="utf-8")
    manager.register_translation(
        "OEBPS/chapters/chapter_000001.xhtml",
        "_translated.html",
        generated.name,
    )

    result = manager.invalidate_chapter_order_artifacts()

    assert result["files_removed"] >= 5
    assert not (Path(manager.chapter_context_dir) / "ctx.json").exists()
    assert not Path(manager.chapter_context_conflicts_path).exists()
    assert not Path(manager.glossary_map_path).exists()
    assert not Path(manager._get_size_cache_path()).exists()
    assert not generated.exists()
    assert manager.load_version_map() == {}


def test_translation_editor_exposes_internal_drag_drop_and_persistent_reorder_contract() -> None:
    editor = read_feature_source(EDITOR)
    store = read_feature_source(STORE)
    assert "setDragEnabled(True)" in editor
    assert "setAcceptDrops(True)" in editor
    assert "QAbstractItemView.DragDropMode.InternalMove" in editor
    assert "reorder_requested = pyqtSignal(object)" in editor
    assert "application/x-fullcycle-source-chapter-ids" in editor
    assert "self._store.reorder_source_chapters" in editor
    assert "invalidate_chapter_order_artifacts" in editor
    assert "activity_registry.is_busy" in editor
    assert "def reorder_source_chapters" in store
    assert "UPDATE source_rulate_links SET source_chapter_index" in store
    assert "UPDATE project_glossary_chapters SET source_chapter_index" in store
    assert "BEGIN IMMEDIATE" in store
