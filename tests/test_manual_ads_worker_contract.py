"""Multi-book owner mapping and safe advertising fragment replacement."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from full_cycle_app.storage.store import ProjectStore


def test_tagged_non_last_ad_is_replaced_not_appended(monkeypatch):
    import full_cycle_app.advertising.fragment as frag

    called = []
    dummy_page = object()
    monkeypatch.setattr(frag, "_goto_last_fragments_page_if_needed", lambda page: None)
    monkeypatch.setattr(frag, "_last_fragment_is_ad", lambda page: False)
    monkeypatch.setattr(frag, "_marked_ad_fragment_row", lambda page: object())
    monkeypatch.setattr(frag, "_open_marked_ad_fragment_editor", lambda page: called.append("open"))
    monkeypatch.setattr(frag, "_fill_open_editor", lambda page, html: called.append(("fill", html)))
    monkeypatch.setattr(frag, "append_ad_fragment", lambda *args, **kwargs: called.append("append"))
    action = frag.upsert_ad_fragment(dummy_page, "<p>ad</p>", ensure_running=lambda: None)
    assert action == "replace"
    assert called == ["open", ("fill", "<p>ad</p>")]


def test_new_ad_uses_append_and_second_identical_run_uses_replace(monkeypatch):
    import full_cycle_app.advertising.fragment as frag
    known = {"present": False, "actions": []}
    monkeypatch.setattr(frag, "_goto_last_fragments_page_if_needed", lambda page: None)
    monkeypatch.setattr(frag, "_last_fragment_is_ad", lambda page: known["present"])
    monkeypatch.setattr(frag, "_marked_ad_fragment_row", lambda page: None)
    monkeypatch.setattr(frag, "_open_existing_last_fragment_editor", lambda page: known["actions"].append("open"))
    monkeypatch.setattr(frag, "_fill_open_editor", lambda page, html: known["actions"].append("fill"))

    def append(page, text, *, ensure_running):
        known["present"] = True
        known["actions"].append("append")

    monkeypatch.setattr(frag, "append_ad_fragment", append)
    assert frag.upsert_ad_fragment(object(), "ad", ensure_running=lambda: None) == "create"
    assert frag.upsert_ad_fragment(object(), "ad", ensure_running=lambda: None) == "replace"
    assert known["actions"] == ["append", "open", "fill"]


def _import_maintenance_with_fake_qt(monkeypatch, tmp_path):
    class Signal:
        def __init__(self):
            self._callbacks = []

        def connect(self, callback):
            self._callbacks.append(callback)

        def emit(self, *args):
            for callback in self._callbacks:
                callback(*args)

    class SignalDescriptor:
        def __init__(self):
            self.attr = ""

        def __set_name__(self, owner, name):
            self.attr = f"_fake_signal_{name}"

        def __get__(self, instance, owner):
            if instance is None:
                return self
            if not hasattr(instance, self.attr):
                setattr(instance, self.attr, Signal())
            return getattr(instance, self.attr)

    class QObject:
        def __init__(self, parent=None):
            self.parent = parent

    class QThread(QObject):
        finished = SignalDescriptor()

        def __init__(self, parent=None):
            super().__init__(parent)
            self.start_count = 0

        def start(self):
            self.start_count += 1

        def isRunning(self):
            return False

        def wait(self, _ms=0):
            pass

    pyqt6 = ModuleType("PyQt6")
    core = ModuleType("PyQt6.QtCore")
    core.QObject = QObject
    core.QThread = QThread
    core.pyqtSignal = lambda *args: SignalDescriptor()
    profile = ModuleType("full_cycle_app.browser.profiles")
    profile.ProfileInUseError = type("ProfileInUseError", (Exception,), {})
    profile.get_profile_busy_user_message = lambda: "profile busy"
    profile.get_shared_profile_dir = lambda *args, **kwargs: tmp_path / "chromium"
    runtime = ModuleType("full_cycle_app.browser.runtime")
    runtime.managed_chrome_profile = lambda *args, **kwargs: None
    for name, module in {
        "PyQt6": pyqt6,
        "PyQt6.QtCore": core,
        "full_cycle_app.browser.profiles": profile,
        "full_cycle_app.browser.runtime": runtime,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    path = Path(__file__).resolve().parents[1] / "src/full_cycle_app/advertising/maintenance.py"
    spec = importlib.util.spec_from_file_location("_testing_maintenance_bulk_ads", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bulk_controller_records_each_chapter_under_its_actual_owner(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "database.sqlite3")
    try:
        account = store.add_account(login="tester", site_user_id=1)

        def book(site_id):
            p = store.add_project(
                account_id=account, rulate_book_id=site_id,
                rulate_url=f"https://tl.rulate.ru/book/{site_id}", title_ru=f"Book {site_id}",
            )
            store.update_project_cover(p, f"https://covers/{site_id}.jpg")
            store.replace_rulate_chapter_snapshot(p, [
                {"rulate_chapter_id": site_id * 10, "chapter_title": "First", "toc_order": 1,
                 "chapter_url": f"https://tl.rulate.ru/book/{site_id}/{site_id * 10}"},
                {"rulate_chapter_id": site_id * 10 + 1, "chapter_title": "Last", "toc_order": 2,
                 "chapter_url": f"https://tl.rulate.ru/book/{site_id}/{site_id * 10 + 1}"},
            ])
            return p

        target_a, target_b, advertised = book(300), book(301), book(302)
        maintenance = _import_maintenance_with_fake_qt(monkeypatch, tmp_path)
        controller = maintenance.ChapterAdMaintenanceController(project_store=store)
        summary = controller.start_bulk(account_id=account, owner_project_ids=[target_a, target_b],
                                        advertised_project_ids=[advertised], position="first", delay_sec=5.0)
        assert summary == {"targets": 2, "changed": 2, "skipped": 0}
        assert controller._worker.start_count == 1
        assert controller._worker.delay_sec == 5.0
        first, second = controller._worker.tasks
        assert first["owner_project_id"] != second["owner_project_id"]
        assert first["rulate_chapter_id"] == 3000
        assert second["rulate_chapter_id"] == 3010
        controller._on_item_finished({**first, "action": "create"})
        controller._on_item_finished({**second, "action": "replace"})
        rows = store._conn.execute(
            "SELECT owner_project_id, rulate_chapter_id FROM chapter_ads ORDER BY owner_project_id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [(target_a, 3000), (target_b, 3010)]
        assert store.get_project_ad_summary(target_a)["mapped_chapters"] == 1
        assert store.get_project_ad_summary(target_b)["mapped_chapters"] == 1
        assert store.get_project_ad_summary(advertised)["mapped_chapters"] == 0
        controller._on_worker_finished()
        assert controller._worker is None
    finally:
        store.close()


def test_existing_single_book_maintenance_still_writes_correct_mapping(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "regular.sqlite3")
    try:
        aid = store.add_account(login="single", site_user_id=14)
        owner, ad = [], []
        for site_id in (610, 611):
            pid = store.add_project(account_id=aid, rulate_book_id=site_id,
                                    title_ru=f"Book {site_id}",
                                    rulate_url=f"https://tl.rulate.ru/book/{site_id}")
            store.update_project_cover(pid, f"https://images.test/{site_id}.jpg")
            if site_id == 610:
                owner = pid
            else:
                ad = pid
        store.replace_rulate_chapter_snapshot(owner, [
            {"toc_order": 1, "rulate_chapter_id": 6100,
             "chapter_url": "https://tl.rulate.ru/book/610/6100", "chapter_title": "First"}
        ])
        maintenance = _import_maintenance_with_fake_qt(monkeypatch, tmp_path)
        controller = maintenance.ChapterAdMaintenanceController(project_store=store)
        result = controller.start(project_id=owner, account_id=aid, mode="all", delay_sec=1.0)
        assert result["changed"] == 1
        controller._on_item_finished({**controller._worker.tasks[0], "action": "replace"})
        assert store.get_project_ad_summary(owner)["mapped_chapters"] == 1
        assert store.get_project_ad_summary(ad)["mapped_chapters"] == 0
    finally:
        store.close()


def test_429_stops_ad_batch_without_second_retry_or_following_book(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    maintenance = _import_maintenance_with_fake_qt(monkeypatch, tmp_path)
    counter = {"goto": 0, "upsert": 0}

    class Page:
        def set_default_timeout(self, ms):
            self.default = ms

        def wait_for_timeout(self, ms):
            pass

    @contextmanager
    def browser(*args, **kwargs):
        yield object(), Page()

    def fake_goto(*args, **kwargs):
        counter["goto"] += 1
        return SimpleNamespace(status=429)

    monkeypatch.setattr(maintenance, "managed_browser_profile", browser)
    monkeypatch.setattr(maintenance, "sync_playwright", object())
    monkeypatch.setattr(maintenance, "_perf_goto", fake_goto)
    monkeypatch.setattr(maintenance, "upsert_ad_fragment", lambda *a, **kw: counter.__setitem__("upsert", counter["upsert"] + 1))
    task = {"rulate_chapter_id": 1, "chapter_url": "https://tl.rulate.ru/book/1/1",
            "chapter_title": "First", "ad_html": "<p>ad</p>", "chosen_projects": [{"id": 10}]}
    worker = maintenance.ChapterAdMaintenanceWorker(account={"id": 1, "login": "mock"}, tasks=[task, task], delay_sec=0)
    failures = []
    fatals = []
    worker.item_failed.connect(failures.append)
    worker.fatal.connect(fatals.append)
    worker.run()
    assert counter == {"goto": 1, "upsert": 0}
    assert len(failures) == 1
    assert worker.was_stopped is True
    assert "429" in fatals[0]
