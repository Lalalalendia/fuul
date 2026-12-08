"""Verify on-demand local chapter preview without reading a full book payload."""
from __future__ import annotations
import ast
import os
from pathlib import Path
import pytest
from full_cycle_app.storage.store import ProjectStore

ROOT = Path(__file__).resolve().parents[1]


def _project(store: ProjectStore, account: int, book_id: int) -> int:
    return store.add_project(
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=f"Book {book_id}",
        account_id=account,
    )


def _chapter(rid: int, book_id: int) -> dict:
    return {
        "toc_order": 1,
        "rulate_chapter_id": rid,
        "chapter_title": f"Chapter {rid}",
        "chapter_url": f"https://tl.rulate.ru/book/{book_id}/{rid}",
    }


def test_preview_queries_exact_local_chapter_and_preserves_html(tmp_path: Path) -> None:
    dbfile = tmp_path / "chapters.db"
    store = ProjectStore(dbfile)
    try:
        account = store.add_account(login="reader-local", site_user_id=42, account_url="https://tl.rulate.ru/users/42")
        project = _project(store, account, 100)
        other_project = _project(store, account, 200)
        store.replace_rulate_chapter_snapshot(project, [_chapter(500, 100)])
        store.replace_rulate_chapter_snapshot(other_project, [_chapter(500, 200)])
        assert store.get_rulate_chapter_local_text(project, 500)["chapter_html"] == ""
        assert store.get_rulate_chapter_local_text(project, 100) is None
        assert store.get_rulate_chapter_local_text(-1, 500) is None
        original = "<p>One <b>two</b> &amp; three</p>"
        other = "<div>Completely different content</div>"
        store.save_rulate_chapter_text(project, 500, original)
        store.save_rulate_chapter_text(other_project, 500, other)
        assert store.get_rulate_chapter_local_text(project, 500)["chapter_html"] == original
        assert store.get_rulate_chapter_local_text(other_project, 500)["chapter_html"] == other
        metadata = store.list_rulate_chapter_metadata(project)
        assert "chapter_html" not in metadata[0]
        assert metadata[0]["text_len"] == len(original)
        store.replace_rulate_chapter_snapshot(project, [_chapter(500, 100)])
        assert store.get_rulate_chapter_local_text(project, 500)["chapter_html"] == original
    finally:
        store.close()

    reopened = ProjectStore(dbfile)
    try:
        assert reopened.get_rulate_chapter_local_text(project, 500)["chapter_html"] == original
        assert reopened.get_rulate_chapter_local_text(other_project, 500)["chapter_html"] == other
    finally:
        reopened.close()


def test_preview_works_for_last_good_copy_after_fetch_error(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "chapters.db")
    try:
        account = store.add_account(login="reader-error", site_user_id=44, account_url="https://tl.rulate.ru/users/44")
        project = _project(store, account, 101)
        store.replace_rulate_chapter_snapshot(project, [_chapter(501, 101)])
        store.save_rulate_chapter_text(project, 501, "<p>Local copy</p>")
        store.mark_rulate_chapter_text_failed(project, 501, "HTTP 503")
        row = store.get_rulate_chapter_local_text(project, 501)
        assert row is not None
        assert row["sync_status"] == "error"
        assert row["last_error"] == "HTTP 503"
        assert row["chapter_html"] == "<p>Local copy</p>"
        assert row["text_len"] > 0
    finally:
        store.close()


def test_preview_column_has_single_click_and_preserves_online_double_click() -> None:
    model = (ROOT / "src/full_cycle_app/projects/ui/card/toc_models.py").read_text(encoding="utf-8")
    shell = (ROOT / "src/full_cycle_app/projects/ui/card/shell.py").read_text(encoding="utf-8")
    glossary = (ROOT / "src/full_cycle_app/projects/ui/card/glossary.py").read_text(encoding="utf-8")
    actions = (ROOT / "src/full_cycle_app/projects/ui/card/rulate_toc.py").read_text(encoding="utf-8")
    ast.parse(model)
    ast.parse(shell)
    ast.parse(glossary)
    ast.parse(actions)
    assert 'LOCAL_TEXT_COLUMN = 3' in model
    assert '"Собранный текст"' in model
    assert '"Открыть" if int(entry.get("text_len") or 0) > 0 else "Не собрана"' in model
    assert 'self.rulate_table.clicked.connect(self._on_rulate_local_text_clicked)' in shell
    assert 'self.rulate_table.doubleClicked.connect(self._on_rulate_double_clicked)' in shell
    assert 'item.column() == self._rulate_toc_model.LOCAL_TEXT_COLUMN' in glossary
    assert 'get_rulate_chapter_local_text(self._project_id, rid)' in actions
    assert 'viewer.exec()' in actions
    assert 'self.open_project_url_requested.emit(self._project_id, url)' in glossary


def test_qt_optional_model_and_local_html_rendering() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import Qt
    from full_cycle_app.projects.ui.card.toc_models import _RulateTocTableModel
    from full_cycle_app.projects.ui.card.rulate_local_viewer import RulateLocalChapterViewer
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    model = _RulateTocTableModel()
    model.set_entries([
        {"rulate_chapter_id": 5, "chapter_title": "First", "text_len": 12, "sync_status": "synced"},
        {"rulate_chapter_id": 6, "chapter_title": "Second", "text_len": 0, "sync_status": "toc"},
    ], [])
    assert model.headerData(3, Qt.Orientation.Horizontal) == "Собранный текст"
    assert model.data(model.index(0, 3)) == "Открыть"
    assert model.data(model.index(1, 3)) == "Не собрана"
    assert model.data(model.index(0, 4)) == ""
    viewer = RulateLocalChapterViewer(chapter_title="Chapter", chapter_html="<p>Hello <b>book</b></p>")
    assert "Hello book" in viewer.reader.toPlainText()
    assert not viewer.reader.openExternalLinks()
    viewer.close()
