"""The chapter bulk operation repairs incomplete books once after the first pass."""
from __future__ import annotations

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
from full_cycle_app.rulate import bulk_collect
from full_cycle_app.storage.store import ProjectStore


def make_store(tmp_path, *, count: int = 2):
    store = ProjectStore(tmp_path / "bulk_retry.sqlite3")
    account = store.add_account(login="bulk-retry", site_user_id=422, account_url="https://tl.rulate.ru/users/422")
    ids = [
        store.add_project(
            rulate_book_id=500 + i,
            rulate_url=f"https://tl.rulate.ru/book/{500 + i}",
            title_ru=f"Книга {i}", account_id=account,
        )
        for i in range(1, count + 1)
    ]
    return store, ids


def seed_toc(store, pid, first):
    store.replace_rulate_chapter_snapshot(pid, [
        {"rulate_chapter_id": first, "chapter_url": f"https://tl.rulate.ru/book/501/{first}"},
        {"rulate_chapter_id": first + 1, "chapter_url": f"https://tl.rulate.ru/book/501/{first + 1}"},
    ])


def collect(store, ids, monkeypatch):
    monkeypatch.setattr(bulk_collect.time, "sleep", lambda _: None)
    worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
    outcome, progress = [], []
    worker.completed.connect(outcome.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.progress.connect(progress.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.run()
    assert len(outcome) == 1
    return outcome[0], progress


def test_retry_partial_only_pending_text_after_all_books(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path)
    calls, opened_chapters = [], []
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
                first = 101 if self.pid == ids[0] else 201
                if self.mode == "toc":
                    seed_toc(self.store, self.pid, first)
                    return {"chapters": 2}
                pending = self.store.list_rulate_chapters_pending_text(self.pid)
                opened_chapters.extend((self.pid, row["rulate_chapter_id"]) for row in pending)
                for row in pending:
                    if self.pid == ids[0] and calls.count((ids[0], "text")) == 1 and row["rulate_chapter_id"] == 102:
                        continue
                    self.store.save_rulate_chapter_text(self.pid, row["rulate_chapter_id"], "<p>Saved</p>")
                return {"done": 1}

        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        summary, progress = collect(store, ids, monkeypatch)
        assert calls == [
            (ids[0], "toc"), (ids[1], "toc"),
            (ids[0], "text"), (ids[1], "text"),
            (ids[0], "text"),
        ]
        assert opened_chapters == [
            (ids[0], 101), (ids[0], 102),
            (ids[1], 201), (ids[1], 202),
            (ids[0], 102),
        ]
        assert (summary["processed"], summary["complete"], summary["partial"], summary["failed"]) == (2, 2, 0, 0)
        assert (summary["retry_candidates"], summary["retry_processed"], summary["retry_recovered"]) == (1, 1, 1)
        assert summary["chapters_downloaded"] == 4
        assert summary["chapters_skipped"] == 0
        assert summary["chapters_missing"] == 0
        assert summary["toc_collected"] == 2
        assert summary["text_processed"] == 2
        assert summary["text_retry_candidates"] == 1
        assert summary["toc_retry_candidates"] == 0
        assert progress[-1] == 100
        assert 90 in progress
        assert summary["books"][0]["attempts"] == 2
        assert summary["books"][1]["attempts"] == 1
    finally:
        store.close()


def test_failed_toc_is_retried_only_after_other_books(tmp_path, monkeypatch):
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
                    if self.pid == ids[0] and calls.count((ids[0], "toc")) == 1:
                        raise RuntimeError("temporary network timeout")
                    seed_toc(self.store, self.pid, 101 if self.pid == ids[0] else 201)
                    return {"chapters": 2}
                for row in self.store.list_rulate_chapters_pending_text(self.pid):
                    self.store.save_rulate_chapter_text(self.pid, row["rulate_chapter_id"], "<p>Saved</p>")
                return {"done": 2}

        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        summary, _ = collect(store, ids, monkeypatch)
        assert calls == [
            (ids[0], "toc"), (ids[1], "toc"),
            (ids[0], "toc"),
            (ids[0], "text"), (ids[1], "text"),
        ]
        assert summary["complete"] == 2
        assert summary["failed"] == 0
        assert summary["toc_retry_candidates"] == 1
        assert summary["toc_retry_recovered"] == 1
        assert summary["text_retry_candidates"] == 0
        assert summary["retry_recovered"] == 1
        assert summary["chapters_downloaded"] == 4
        assert summary["chapters_missing"] == 0
    finally:
        store.close()


def test_permanently_unavailable_chapter_is_retried_once(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path, count=1)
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
                calls.append(self.mode)
                self.progress.emit(100)
                if self.mode == "toc":
                    seed_toc(self.store, self.pid, 101)
                    return {"chapters": 2}
                self.store.save_rulate_chapter_text(self.pid, 101, "<p>Saved</p>")
                self.store.mark_rulate_chapter_text_failed(self.pid, 102, "paywall")
                return {"done": 1, "failed": 1}

        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        summary, _ = collect(store, ids, monkeypatch)
        assert calls == ["toc", "text", "text"]
        assert summary["processed"] == 1
        assert summary["partial"] == 1
        assert summary["failed"] == 0
        assert summary["retry_processed"] == 1
        assert summary["retry_recovered"] == 0
        assert summary["chapters_downloaded"] == 1
        assert summary["chapters_missing"] == 1
    finally:
        store.close()


def test_stop_during_retry_does_not_schedule_more_attempts(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path, count=2)
    calls = []
    worker_holder = []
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
                    seed_toc(self.store, self.pid, 101 if self.pid == ids[0] else 201)
                    return {"chapters": 2}
                if self.pid == ids[0] and calls.count((ids[0], "text")) == 2:
                    worker_holder[0].stop()
                    return {"done": 0}
                return {"done": 0}

        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        monkeypatch.setattr(bulk_collect.time, "sleep", lambda _: None)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
        worker_holder.append(worker)
        outcome = []
        worker.completed.connect(outcome.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        assert outcome[0]["stopped"] is True
        assert outcome[0]["processed"] == 2
        assert outcome[0]["retry_processed"] == 1
        assert (ids[1], "text") in calls
        assert calls[-1] == (ids[0], "text")
        assert outcome[0]["partial"] == 2
    finally:
        store.close()


def test_retry_after_text_stage_crashes_keeps_committed_chapters(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path, count=1)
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
                calls.append(self.mode)
                self.progress.emit(100)
                if self.mode == "toc":
                    seed_toc(self.store, self.pid, 101)
                    return {"chapters": 2}
                if calls.count("text") == 1:
                    self.store.save_rulate_chapter_text(self.pid, 101, "<p>Durable</p>")
                    raise RuntimeError("unexpected browser disconnection")
                assert [row["rulate_chapter_id"] for row in self.store.list_rulate_chapters_pending_text(self.pid)] == [102]
                self.store.save_rulate_chapter_text(self.pid, 102, "<p>Recovered</p>")
                return {"done": 1}

        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Single)
        summary, _ = collect(store, ids, monkeypatch)
        assert calls == ["toc", "text", "text"]
        assert summary["retry_recovered"] == 1
        assert summary["complete"] == 1
        assert summary["failed"] == 0
        assert summary["chapters_downloaded"] == 2
        assert summary["chapters_missing"] == 0
        assert store.rulate_sync_counts(ids[0])["synced"] == 2
    finally:
        store.close()
