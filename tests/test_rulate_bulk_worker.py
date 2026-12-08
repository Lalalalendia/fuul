"""Qt worker orchestration tests: staged collection without a real browser."""
from __future__ import annotations

import pytest
QtCore = pytest.importorskip("PyQt6.QtCore")
from full_cycle_app.rulate import bulk_collect
from full_cycle_app.storage.store import ProjectStore


def make_store(tmp_path):
    store = ProjectStore(tmp_path / "bulk.sqlite3")
    account = store.add_account(login="bulk", site_user_id=477, account_url="https://tl.rulate.ru/users/477")
    ids = [
        store.add_project(rulate_book_id=300 + n, rulate_url=f"https://tl.rulate.ru/book/{300 + n}",
                          title_ru=f"Книга {n}", account_id=account)
        for n in (1, 2)
    ]
    return store, ids


def test_selected_chapters_refresh_toc_then_fetch_and_report_partial(tmp_path, monkeypatch) -> None:
    store, ids = make_store(tmp_path)
    calls = []
    try:
        class Single(QtCore.QObject):
            status = QtCore.pyqtSignal(str)
            progress = QtCore.pyqtSignal(int)
            def __init__(self, *, project_store, project_id, mode):
                super().__init__()
                self.store, self.pid, self.mode = project_store, project_id, mode
            def stop(self):
                pass
            def collect(self):
                calls.append((self.pid, self.mode))
                self.progress.emit(100)
                if self.mode == "toc":
                    self.store.replace_rulate_chapter_snapshot(self.pid, [
                        {"rulate_chapter_id": 11, "chapter_url": "https://tl.rulate.ru/book/301/11"},
                        {"rulate_chapter_id": 12, "chapter_url": "https://tl.rulate.ru/book/301/12"},
                    ])
                    return {"chapters": 2}
                self.store.save_rulate_chapter_text(self.pid, 11, "<p>Chapter 11</p>")
                return {"done": 1, "skipped": 0}
        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=[ids[0]], mode="chapters")
        results = []
        worker.completed.connect(results.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        # A partial first attempt receives one final text-only retry.
        assert calls == [(ids[0], "toc"), (ids[0], "text"), (ids[0], "text")]
        assert results[0]["processed"] == 1
        assert results[0]["partial"] == 1
        assert results[0]["retry_candidates"] == 1
        assert results[0]["retry_processed"] == 1
        assert results[0]["chapters_downloaded"] == 1
        assert results[0]["chapters_missing"] == 1
        assert store.rulate_sync_counts(ids[1])["total"] == 0
    finally:
        store.close()


def test_metadata_mode_never_fetches_or_modifies_texts(tmp_path, monkeypatch) -> None:
    store, ids = make_store(tmp_path)
    modes = []
    try:
        class Single(QtCore.QObject):
            status = QtCore.pyqtSignal(str)
            progress = QtCore.pyqtSignal(int)
            def __init__(self, *, project_store, project_id, mode):
                super().__init__()
                self.store, self.pid, self.mode = project_store, project_id, mode
            def stop(self):
                pass
            def collect(self):
                modes.append(self.mode)
                self.store.update_rulate_book_taxonomy(self.pid, genres=["приключения"], tags=["магия"])
                self.progress.emit(100)
                return {"genres": 1, "tags": 1, "genres_verified": True, "tags_verified": True}
        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=[ids[0]], mode="metadata")
        done = []
        worker.completed.connect(done.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        assert modes == ["metadata"]
        assert done[0]["complete"] == 1
        assert store.rulate_sync_counts(ids[0])["total"] == 0
    finally:
        store.close()
