"""Two-stage Rulate bulk flow: no chapter fetch until all TOC retries finish."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
from full_cycle_app.rulate import bulk_collect, chapter_sync
from full_cycle_app.storage.store import ProjectStore


def make_store(tmp_path, count=3):
    store = ProjectStore(tmp_path / "two-phase.sqlite3")
    aid = store.add_account(
        login="two-phase", site_user_id=323, account_url="https://tl.rulate.ru/users/323"
    )
    ids = [
        store.add_project(
            rulate_book_id=900 + i,
            rulate_url=f"https://tl.rulate.ru/book/{900 + i}",
            title_ru=f"Книга {i}", account_id=aid,
        ) for i in range(count)
    ]
    return store, ids


def toc_snapshot(store, pid):
    store.replace_rulate_chapter_snapshot(pid, [
        {"rulate_chapter_id": 1000 + pid * 10 + n,
         "chapter_url": f"https://tl.rulate.ru/book/{pid}/{1000 + pid * 10 + n}"}
        for n in (1, 2)
    ], genres=["приключения"], tags=["система"])


def run_worker(store, ids, monkeypatch):
    monkeypatch.setattr(bulk_collect.time, "sleep", lambda _: None)
    worker = bulk_collect.RulateBulkCollectWorker(
        project_store=store, project_ids=ids, mode="chapters"
    )
    summaries, values, messages = [], [], []
    worker.completed.connect(summaries.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.progress.connect(values.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.status.connect(messages.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.run()
    assert len(summaries) == 1
    return worker, summaries[0], values, messages


def test_collect_all_tocs_retry_toc_then_only_headless_texts(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path)
    calls = []
    try:
        class Stage(QtCore.QObject):
            status = QtCore.pyqtSignal(str)
            progress = QtCore.pyqtSignal(int)
            def __init__(self, *, project_store, project_id, mode):
                super().__init__()
                self.store, self.pid, self.mode = project_store, project_id, mode
            def stop(self):
                pass
            def collect(self):
                calls.append((self.pid, self.mode))
                if self.mode == "toc":
                    if self.pid == ids[0] and calls.count((ids[0], "toc")) == 1:
                        raise RuntimeError("timeout")
                    toc_snapshot(self.store, self.pid)
                    self.progress.emit(100)
                    return {"chapters": 2}
                for row in self.store.list_rulate_chapters_pending_text(self.pid):
                    self.store.save_rulate_chapter_text(
                        self.pid, row["rulate_chapter_id"], "<p>Durable</p>"
                    )
                self.progress.emit(100)
                return {"done": 2}
        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Stage)
        _, summary, values, messages = run_worker(store, ids, monkeypatch)
        assert calls == (
            [(pid, "toc") for pid in ids] + [(ids[0], "toc")] +
            [(pid, "text") for pid in ids]
        )
        assert (summary["toc_collected"], summary["toc_failed"], summary["text_processed"]) == (3, 0, 3)
        assert (summary["complete"], summary["failed"], summary["chapters_downloaded"]) == (3, 0, 6)
        assert (summary["toc_retry_processed"], summary["toc_retry_recovered"], summary["text_retry_processed"]) == (1, 1, 0)
        assert (summary["retry_candidates"], summary["retry_processed"], summary["retry_recovered"]) == (1, 1, 1)
        assert values[-1] == 100 and max(values[:-1]) <= 99
        assert any("Этап 1/2" in item for item in messages)
        assert any("Этап 2/2" in item for item in messages)
        for pid in ids:
            assert store.rulate_sync_counts(pid)["synced"] == 2
    finally:
        store.close()


def test_unavailable_toc_does_not_fetch_using_stale_cached_toc(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path, count=2)
    calls = []
    try:
        # Old TOC exists, but current page is unavailable. It must survive
        # both errors, without initiating text collection from stale rows.
        toc_snapshot(store, ids[0])
        store.save_rulate_chapter_text(ids[0], 1000 + ids[0] * 10 + 1, "<p>Old text</p>")
        class Stage(QtCore.QObject):
            status = QtCore.pyqtSignal(str)
            progress = QtCore.pyqtSignal(int)
            def __init__(self, *, project_store, project_id, mode):
                super().__init__()
                self.store, self.pid, self.mode = project_store, project_id, mode
            def stop(self):
                pass
            def collect(self):
                calls.append((self.pid, self.mode))
                if self.mode == "toc":
                    if self.pid == ids[0]:
                        raise RuntimeError("HTTP 503")
                    toc_snapshot(self.store, self.pid)
                    return {"chapters": 2}
                if self.pid == ids[0]:
                    pytest.fail("A failed current TOC may not start text collection")
                for row in self.store.list_rulate_chapters_pending_text(self.pid):
                    self.store.save_rulate_chapter_text(self.pid, row["rulate_chapter_id"], "<p>New text</p>")
                return {"done": 2}
        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Stage)
        _, summary, _, _ = run_worker(store, ids, monkeypatch)
        assert calls == [
            (ids[0], "toc"), (ids[1], "toc"), (ids[0], "toc"), (ids[1], "text")
        ]
        assert summary["toc_failed"] == 1
        assert summary["text_processed"] == 1
        assert (summary["complete"], summary["failed"]) == (1, 1)
        assert summary["retry_recovered"] == 0
        saved = store.list_rulate_chapters(ids[0])
        assert saved[0]["chapter_html"] == "<p>Old text</p>"
    finally:
        store.close()


def test_stop_during_toc_prevents_hidden_phase(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path)
    calls = []
    holder = []
    try:
        class Stage(QtCore.QObject):
            status = QtCore.pyqtSignal(str)
            progress = QtCore.pyqtSignal(int)
            def __init__(self, *, project_store, project_id, mode):
                super().__init__()
                self.store, self.pid, self.mode = project_store, project_id, mode
            def stop(self):
                pass
            def collect(self):
                calls.append((self.pid, self.mode))
                toc_snapshot(self.store, self.pid)
                holder[0].stop()
                return {"chapters": 2}
        monkeypatch.setattr(bulk_collect, "RulateChapterSyncWorker", Stage)
        monkeypatch.setattr(bulk_collect.time, "sleep", lambda _: None)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
        holder.append(worker)
        results, progress = [], []
        worker.completed.connect(results.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.progress.connect(progress.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        assert results[0]["stopped"] is True
        assert results[0]["processed"] == 1
        assert calls == [(ids[0], "toc")]
        assert progress[-1] < 100
        assert store.rulate_sync_counts(ids[0])["total"] == 2
        assert store.rulate_sync_counts(ids[1])["total"] == 0
    finally:
        store.close()


def test_headless_runs_only_after_visible_context_closes(tmp_path, monkeypatch):
    store, ids = make_store(tmp_path)
    events = []
    active = []
    try:
        class Page:
            def is_closed(self):
                return False
        @contextmanager
        def fake_chrome(profile_dir, account_id, *, headless=False, background_window=False):
            assert background_window is not headless
            assert active == []  # cannot reuse a locked profile concurrently
            page = Page()
            active.append((account_id, headless))
            events.append(("open", headless))
            try:
                yield SimpleNamespace(pages=[page]), page
            finally:
                events.append(("close", headless))
                active.clear()
        monkeypatch.setattr(bulk_collect, "managed_chrome_profile", fake_chrome)
        monkeypatch.setattr(chapter_sync, "get_shared_profile_dir", lambda *_args, **_kwargs: tmp_path / "profile")

        def fake_toc(self):
            project, account, directory = self._project_context()
            with self._browser(directory, int(account["id"]), headless=False):
                toc_snapshot(self._store, self._project_id)
            self.progress.emit(100)
            return {"chapters": 2}

        def fake_text(self):
            project, account, directory = self._project_context()
            with self._browser(directory, int(account["id"]), headless=True):
                for row in self._store.list_rulate_chapters_pending_text(self._project_id):
                    self._store.save_rulate_chapter_text(
                        self._project_id, row["rulate_chapter_id"], "<p>Text</p>"
                    )
            self.progress.emit(100)
            return {"done": 2}

        monkeypatch.setattr(chapter_sync.RulateChapterSyncWorker, "_collect_toc", fake_toc)
        monkeypatch.setattr(chapter_sync.RulateChapterSyncWorker, "_collect_texts", fake_text)
        _, summary, _, _ = run_worker(store, ids, monkeypatch)
        assert summary["complete"] == len(ids)
        assert events == [("open", False), ("close", False), ("open", True), ("close", True)]
    finally:
        store.close()
