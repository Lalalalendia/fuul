"""Regression checks for switching Rulate accounts without blocking Qt.

The runtime here has no PyQt6, so the QThread worker is tested with a minimal
signal shim and against a real SQLite ProjectStore. The actual Qt event loop
still requires a desktop smoke test.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import threading
from types import ModuleType

from full_cycle_app.storage.store import ProjectStore

ROOT = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"


class _Signal:
    def __init__(self):
        self.listeners = []

    def connect(self, callback):
        self.listeners.append(callback)

    def emit(self, *args):
        for callback in self.listeners:
            callback(*args)


class _SignalDescriptor:
    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, instance, owner):
        if instance is None:
            return self
        if self.name not in instance.__dict__:
            instance.__dict__[self.name] = _Signal()
        return instance.__dict__[self.name]


def _account_worker(monkeypatch):
    qt = ModuleType("PyQt6")
    qtcore = ModuleType("PyQt6.QtCore")

    class FakeQThread:
        def __init__(self, parent=None):
            self.parent = parent

    qtcore.QThread = FakeQThread
    qtcore.pyqtSignal = lambda *_args: _SignalDescriptor()
    monkeypatch.setitem(sys.modules, "PyQt6", qt)
    monkeypatch.setitem(sys.modules, "PyQt6.QtCore", qtcore)

    spec = importlib.util.spec_from_file_location(
        "_account_load_contract", ROOT / "projects/ui/account_load.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reading_account_projects_uses_worker_thread_and_real_sqlite(tmp_path, monkeypatch):
    module = _account_worker(monkeypatch)
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        a = store.add_account(login="A", site_user_id=781, account_url="https://tl.rulate.ru/users/781")
        b = store.add_account(login="B", site_user_id=782, account_url="https://tl.rulate.ru/users/782")
        a_project = store.add_project(
            account_id=a, rulate_book_id=1201,
            rulate_url="https://tl.rulate.ru/book/1201", title_ru="A book",
        )
        store.add_project(
            account_id=b, rulate_book_id=1202,
            rulate_url="https://tl.rulate.ru/book/1202", title_ru="B book",
        )
        worker = module.AccountProjectsLoadThread(store, a, 11)
        emitted = []
        worker.loaded.connect(lambda *args: emitted.append(args))
        main_thread_id = threading.get_ident()
        running = threading.Thread(target=worker.run)
        running.start()
        running.join(4)
        assert not running.is_alive()
        assert len(emitted) == 1
        generation, account_id, rows, error, elapsed_ms = emitted[0]
        assert (generation, account_id, error) == (11, a, "")
        assert elapsed_ms >= 0
        assert {row["id"] for row in rows} == {a_project}
        assert module.is_current_account_result(
            generation=generation, current_generation=11,
            account_id=account_id, selected_account_id=a,
        )
        assert not module.is_current_account_result(
            generation=generation, current_generation=12,
            account_id=account_id, selected_account_id=b,
        )
    finally:
        store.close()


def test_stale_a_b_a_result_is_discarded(monkeypatch):
    module = _account_worker(monkeypatch)
    # A's old generation must not be applied when user returned to the same A.
    assert not module.is_current_account_result(
        generation=1, current_generation=3, account_id=10, selected_account_id=10,
    )
    assert not module.is_current_account_result(
        generation=2, current_generation=3, account_id=11, selected_account_id=10,
    )
    assert module.is_current_account_result(
        generation=3, current_generation=3, account_id=10, selected_account_id=10,
    )


def test_worker_errors_are_reported_instead_of_killing_qthread(monkeypatch):
    module = _account_worker(monkeypatch)

    class LockedStore:
        def list_projects(self, _account):
            raise RuntimeError("SQLite is busy")

    worker = module.AccountProjectsLoadThread(LockedStore(), 7, 55)
    emitted = []
    worker.loaded.connect(lambda *args: emitted.append(args))
    worker.run()
    assert len(emitted) == 1
    generation, account_id, rows, error, elapsed_ms = emitted[0]
    assert (generation, account_id, rows, error) == (55, 7, [], "SQLite is busy")
    assert elapsed_ms >= 0


def test_account_click_path_does_not_run_sqlite_or_statistics_in_gui():
    account_sync = (ROOT / "ui/main_window/account_sync.py").read_text()
    method = account_sync.split("def _on_account_selected", 1)[1]
    assert "self._request_account_projects_load(int(account_id))" in method
    assert "self._reload_projects()" not in method
    assert "stats_window.refresh_accounts" not in method

    ui = (ROOT / "ui/main_window/projects.py").read_text()
    assert "self._account_projects_timer.start()" in ui
    assert "if self._account_projects_thread is not None:" in ui
    assert "is_current_account_result(" in ui
    assert "self._projects_model.set_rows([])" in ui
    assert "self._account_projects_generation += 1" in ui
    assert "self._account_projects_timer.stop()" in ui

    shell = (ROOT / "ui/main_window/shell.py").read_text()
    assert "header.setResizeContentsPrecision(32)" in shell
    assert "self._account_projects_timer.setInterval(85)" in shell

    shutdown = (ROOT / "ui/main_window/maintenance.py").read_text()
    assert 'account_thread.isRunning()' in shutdown
    assert 'event.ignore()' in shutdown
