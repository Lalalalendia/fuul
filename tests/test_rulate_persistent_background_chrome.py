"""Regression tests for one nonactivating Chrome per Rulate batch/account."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
from full_cycle_app.browser import runtime as browser_runtime
from full_cycle_app.rulate import bulk_collect, chapter_sync
from full_cycle_app.storage.store import ProjectStore


class FakePage:
    def __init__(self):
        self.urls: list[str] = []
        self.closed = False

    def goto(self, url: str) -> None:
        self.urls.append(url)

    def is_closed(self) -> bool:
        return self.closed


@pytest.fixture
def chrome_harness(monkeypatch, tmp_path):
    events: list[tuple] = []

    @contextmanager
    def chrome(profile_dir, account_id, *, headless=False, background_window=False):
        assert background_window is (not headless)
        page = FakePage()
        context = SimpleNamespace(pages=[page])
        events.append(("open", account_id, headless, page))
        try:
            yield context, page
        finally:
            events.append(("close", account_id, headless, page))
            page.closed = True
            context.pages = []

    monkeypatch.setattr(bulk_collect, "managed_chrome_profile", chrome)
    monkeypatch.setattr(chapter_sync, "get_shared_profile_dir", lambda aid, *, login: tmp_path / f"profile_{aid}")
    monkeypatch.setattr(bulk_collect.time, "sleep", lambda _: None)
    return events


def make_store(tmp_path, *, accounts=1):
    store = ProjectStore(tmp_path / "persistent.sqlite3")
    aids = [
        store.add_account(login=f"account-{i}", site_user_id=i + 100, account_url=f"https://tl.rulate.ru/users/{i + 100}")
        for i in range(accounts)
    ]
    ids = [
        store.add_project(rulate_book_id=700 + i, rulate_url=f"https://tl.rulate.ru/book/{700 + i}",
                          title_ru=f"Book {i}", account_id=aids[i % len(aids)])
        for i in range(3 if accounts == 1 else 2)
    ]
    return store, ids, aids


def install_fake_site(monkeypatch):
    stages: list[tuple[int, str, FakePage]] = []

    def toc(self):
        project, account, directory = self._project_context()
        with self._browser(directory, int(account["id"]), headless=False) as (_, page):
            page.goto(f"https://tl.rulate.ru/book/{project['rulate_book_id']}")
            stages.append((self._project_id, "toc", page))
        chapter_id = int(project["rulate_book_id"]) + 10_000
        self._store.replace_rulate_chapter_snapshot(self._project_id, [
            {"rulate_chapter_id": chapter_id, "chapter_url": f"https://tl.rulate.ru/book/700/{chapter_id}"},
        ])
        self.progress.emit(100)
        return {"chapters": 1}

    def texts(self):
        project, account, directory = self._project_context()
        pending = self._store.list_rulate_chapters_pending_text(self._project_id)
        if pending:
            with self._browser(directory, int(account["id"]), headless=True) as (_, page):
                for chapter in pending:
                    page.goto(chapter["chapter_url"])
                    stages.append((self._project_id, "text", page))
                    self._store.save_rulate_chapter_text(
                        self._project_id, chapter["rulate_chapter_id"], "<p>Saved</p>",
                    )
        self.progress.emit(100)
        return {"done": len(pending)}

    monkeypatch.setattr(chapter_sync.RulateChapterSyncWorker, "_collect_toc", toc)
    monkeypatch.setattr(chapter_sync.RulateChapterSyncWorker, "_collect_texts", texts)
    return stages


def test_single_account_reuses_same_visible_tab_for_three_books(tmp_path, monkeypatch, chrome_harness):
    store, ids, _ = make_store(tmp_path)
    try:
        stages = install_fake_site(monkeypatch)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
        summaries = []
        worker.completed.connect(summaries.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        assert summaries[0]["complete"] == 3
        assert [row[:3] for row in chrome_harness] == [
            ("open", 1, False), ("close", 1, False),
            ("open", 1, True), ("close", 1, True),
        ]
        assert [kind for _, kind, _ in stages] == ["toc"] * 3 + ["text"] * 3
        assert len({id(page) for _, kind, page in stages if kind == "toc"}) == 1
        assert len({id(page) for _, kind, page in stages if kind == "text"}) == 1
        assert stages[0][2] is not stages[3][2]
        assert len(stages[0][2].urls) == 3
        assert len(stages[3][2].urls) == 3
    finally:
        store.close()


def test_account_switch_closes_old_chrome_before_opening_next(tmp_path, monkeypatch, chrome_harness):
    store, ids, aids = make_store(tmp_path, accounts=2)
    try:
        stages = install_fake_site(monkeypatch)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
        worker.run()
        assert [row[:3] for row in chrome_harness] == [
            ("open", aids[0], False), ("close", aids[0], False),
            ("open", aids[1], False), ("close", aids[1], False),
            ("open", aids[0], True), ("close", aids[0], True),
            ("open", aids[1], True), ("close", aids[1], True),
        ]
        assert [kind for _, kind, _ in stages] == ["toc", "toc", "text", "text"]
        assert all(stages[i][2] is not stages[j][2] for i,j in ((0,1), (0,2), (1,3)))
    finally:
        store.close()


def test_closed_browser_reopens_once_but_book_error_does_not(tmp_path, monkeypatch, chrome_harness):
    store, ids, _ = make_store(tmp_path)
    try:
        stages = install_fake_site(monkeypatch)
        original_toc = chapter_sync.RulateChapterSyncWorker._collect_toc
        first_calls = [0]

        def interrupted_toc(self):
            if self._project_id == ids[0] and not first_calls[0]:
                first_calls[0] += 1
                project, account, directory = self._project_context()
                with self._browser(directory, int(account["id"]), headless=False) as (_, page):
                    page.goto("https://tl.rulate.ru/error")
                raise RuntimeError("temporary network error")
            return original_toc(self)

        monkeypatch.setattr(chapter_sync.RulateChapterSyncWorker, "_collect_toc", interrupted_toc)
        worker = bulk_collect.RulateBulkCollectWorker(project_store=store, project_ids=ids, mode="chapters")
        results = []
        worker.completed.connect(results.append, QtCore.Qt.ConnectionType.DirectConnection)
        worker.run()
        assert results[0]["complete"] == 3
        assert results[0]["retry_recovered"] == 1
        assert [row[:3] for row in chrome_harness] == [
            ("open", 1, False), ("close", 1, False),
            ("open", 1, True), ("close", 1, True),
        ]
        assert len({id(page) for _, kind, page in stages if kind == "toc"}) == 1
        assert len({id(page) for _, kind, page in stages if kind == "text"}) == 1
    finally:
        store.close()


def test_visible_single_toc_sets_nonactivating_flag(monkeypatch, tmp_path):
    called = []

    @contextmanager
    def browser(*args, **kwargs):
        called.append(kwargs)
        yield object(), object()

    worker = chapter_sync.RulateChapterSyncWorker(project_store=None, project_id=1, mode="toc")
    monkeypatch.setattr(chapter_sync, "managed_browser_profile", browser)
    with worker._browser(tmp_path, 123, headless=False):
        pass
    with worker._browser(tmp_path, 123, headless=True):
        pass
    assert called == [
        {"headless": False, "background_window": True},
        {"headless": True, "background_window": False},
    ]


def test_windows_quiet_launch_uses_nonactivating_restore(monkeypatch, tmp_path):
    """Native HWND behaviour itself is verified on Windows during manual QA."""
    import playwright.sync_api as sync_api
    import full_cycle_app.browser.profiles as profiles
    seen = []
    page = FakePage()

    class FakeChromium:
        def launch_persistent_context(self, **kwargs):
            seen.append(("launch", kwargs))
            return SimpleNamespace(pages=[page], close=lambda: seen.append(("close",)))

    @contextmanager
    def fake_playwright():
        yield SimpleNamespace(chromium=FakeChromium())

    monkeypatch.setattr(sync_api, "sync_playwright", fake_playwright)
    monkeypatch.setattr(browser_runtime, "_is_windows", lambda: True)
    monkeypatch.setattr(browser_runtime, "_profile_chrome_root_pids", lambda _: {54321})
    monkeypatch.setattr(browser_runtime, "_process_tree_pids", lambda _: {54321})
    monkeypatch.setattr(browser_runtime, "_show_owned_chrome_without_activation", lambda pids: seen.append(("show", pids)) or True)
    monkeypatch.setattr(browser_runtime, "terminate_owned_profile_chrome", lambda *args: None)
    monkeypatch.setattr(browser_runtime, "_mark_chrome_profile_clean", lambda _: True)
    monkeypatch.setattr(browser_runtime.time, "sleep", lambda _: None)
    monkeypatch.setattr(profiles, "acquire_profile", lambda *_: object())
    monkeypatch.setattr(profiles, "ensure_fresh_profile", lambda *_: None)
    monkeypatch.setattr(profiles, "release_profile", lambda *_: None)
    monkeypatch.setattr(profiles, "write_profile_marker", lambda *_: None)
    with browser_runtime.managed_chrome_profile(tmp_path, 44, background_window=True):
        pass
    args = seen[0][1]["args"]
    assert "--start-minimized" in args
    assert "--disable-background-timer-throttling" in args
    assert seen[1] == ("show", {54321})
    assert seen[-1] == ("close",)


def test_account_toc_sync_uses_one_nonactivating_visible_browser():
    root = Path(__file__).resolve().parents[1] / "src/full_cycle_app/rulate/account_sync.py"
    text = root.read_text(encoding="utf-8")
    assert "background_window=not self._headless" in text
    assert text.count("with managed_chrome_profile(") == 1
    assert "for index, project in enumerate(projects" in text


def test_interleaved_selection_is_grouped_to_avoid_reopening_profile(tmp_path, monkeypatch, chrome_harness):
    store, ids, aids = make_store(tmp_path, accounts=2)
    try:
        more = [
            store.add_project(
                rulate_book_id=790 + i, rulate_url=f"https://tl.rulate.ru/book/{790 + i}",
                title_ru=f"Extra {i}", account_id=aids[i],
            ) for i in range(2)
        ]
        stages = install_fake_site(monkeypatch)
        worker = bulk_collect.RulateBulkCollectWorker(
            project_store=store, project_ids=[ids[0], ids[1], more[0], more[1]], mode="chapters",
        )
        worker.run()
        assert [row[:3] for row in chrome_harness] == [
            ("open", aids[0], False), ("close", aids[0], False),
            ("open", aids[1], False), ("close", aids[1], False),
            ("open", aids[0], True), ("close", aids[0], True),
            ("open", aids[1], True), ("close", aids[1], True),
        ]
        assert [pid for pid, stage, _ in stages if stage == "toc"] == [
            ids[0], more[0], ids[1], more[1],
        ]
    finally:
        store.close()


def test_windows_reveal_is_pid_scoped_bottom_z_order_and_noactivate(monkeypatch):
    """Exercise the Win32 command sequence without requiring Windows in CI."""
    import ctypes
    from ctypes import wintypes

    class Fn:
        def __init__(self, func):
            self.func = func
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self.func(*args)

    operations = []

    def enum_windows(callback, _):
        for hwnd in (11, 22, 33):
            callback(hwnd, 0)
        return 1

    def process_id(hwnd, pid_pointer):
        ctypes.cast(pid_pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = {
            11: 101, 22: 202, 33: 303,
        }[hwnd]
        return 0

    def class_name(hwnd, buf, _cap):
        buf.value = "Chrome_WidgetWin_1" if hwnd in (11, 22) else "Other"
        return len(buf.value)

    fake_user32 = SimpleNamespace(
        EnumWindows=Fn(enum_windows),
        GetWindowThreadProcessId=Fn(process_id),
        GetClassNameW=Fn(class_name),
        ShowWindow=Fn(lambda hwnd, cmd: operations.append(("show", hwnd, cmd)) or 1),
        SetWindowPos=Fn(lambda hwnd, place, x, y, w, h, flags: operations.append(("order", hwnd, place, flags)) or 1),
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=fake_user32), raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *_: lambda fn: fn, raising=False)
    monkeypatch.setattr(browser_runtime, "_is_windows", lambda: True)
    assert browser_runtime._show_owned_chrome_without_activation({202, 303}) is True
    # Unrelated Chrome (PID 101) and non-Chrome window (PID 303) are untouched.
    assert operations == [
        ("show", 22, 4),
        ("order", 22, 1, 0x0001 | 0x0002 | 0x0010 | 0x0040),
    ]
