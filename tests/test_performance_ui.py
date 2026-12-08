from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QWidget


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_settings_create_only_visited_pages_and_reuse_them(app, monkeypatch, tmp_path):
    import full_cycle_app.ui
    from full_cycle_app.ui import settings
    from full_cycle_app.translation.ui import settings as api_settings
    built = []
    provided = []
    class Page(QWidget):
        busy = False
        def is_busy(self):
            return self.busy
    def factory(name):
        def create(**kwargs):
            built.append((name, kwargs))
            return Page()
        return create
    monkeypatch.setattr(settings, "PerformanceDiagnosticsDialog", factory("profile"))
    monkeypatch.setattr(settings, "DatabaseBackupsDialog", factory("backup"))
    monkeypatch.setattr(api_settings, "GeminiApiKeysSettingsWidget", factory("keys"))
    manager = object()
    def provide():
        provided.append(True)
        return manager
    dialog = settings.SettingsDialog(profiler=object(), backup_manager=object(), settings_manager=None,
                                     settings_manager_provider=provide, initial_tab=1)
    assert [name for name, _ in built] == ["backup"] and not provided
    backup = dialog.backups_page
    dialog.tabs.setCurrentIndex(0)
    dialog.tabs.setCurrentIndex(1)
    assert dialog.backups_page is backup
    assert [name for name, _ in built] == ["backup", "profile"]
    dialog.tabs.setCurrentIndex(3)
    dialog.tabs.setCurrentIndex(1)
    dialog.tabs.setCurrentIndex(3)
    assert provided == [True]
    assert built[-1][1]["settings_manager"] is manager
    assert dialog.tabs.count() == 6 and dialog.tabs.tabText(3) == "API-ключи"
    backup.busy = True
    assert dialog._backups_busy()
    backup.busy = False
    dialog.close()


def test_required_backup_keeps_gui_event_loop_running(app):
    from full_cycle_app.storage.ui.backups import create_safety_backup_with_progress
    from full_cycle_app.common.activity import activity_registry
    ticks = []
    threads = []
    main_thread = threading.get_ident()
    marker = object()
    class SlowManager:
        def create_backup(self, **kwargs):
            threads.append(threading.get_ident())
            assert kwargs == {"reason": "pre_delete_account", "skip_if_unchanged": False}
            assert activity_registry.is_busy("backup")
            time.sleep(0.15)
            return marker
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(True))
    timer.start(10)
    try:
        assert create_safety_backup_with_progress(SlowManager(), "pre_delete_account") is marker
    finally:
        timer.stop()
    assert len(ticks) >= 3 and threads[0] != main_thread
    assert not activity_registry.is_busy("backup")


def test_main_window_cached_account_switch_is_immediate_and_preserves_selection(app, monkeypatch, tmp_path):
    import full_cycle_app.ui
    from full_cycle_app.ui import MainWindow
    monkeypatch.chdir(tmp_path)
    window = MainWindow()
    try:
        window._account_projects_timer.stop()
        window._account_projects_pending = False
        accounts = []
        books = []
        for n in (1, 2):
            aid = window._project_store.add_account(login=f"ui{n}", site_user_id=n)
            accounts.append(aid)
            own = []
            for offset in (1, 2):
                rid = n * 100 + offset
                own.append(window._project_store.add_project(account_id=aid, rulate_book_id=rid,
                    rulate_url=f"https://tl.rulate.ru/book/{rid}", title_ru=f"Book {rid}"))
            books.append(own)
        for aid in accounts:
            window._project_store.list_projects(aid)
        window._reload_accounts()
        window.accounts_widget.select_account(accounts[0])
        window._select_project_by_id(books[0][0])
        first = window._selected_project_id()
        original_read = window._project_store.list_projects
        def unexpected_read(*args, **kwargs):
            raise AssertionError("Returning to a cached account must not reload its books")
        monkeypatch.setattr(window._project_store, "list_projects", unexpected_read)
        window.accounts_widget.select_account(accounts[1])
        assert window._account_projects_thread is None
        assert window._account_projects_loaded_id == accounts[1]
        assert window._projects_model.rowCount() == 2
        window.accounts_widget.select_account(accounts[0])
        assert window._selected_project_id() == first
        assert not window._account_projects_timer.isActive()
        assert window._gemini_runtime is None
        monkeypatch.setattr(window._project_store, "list_projects", original_read)
        with window._project_store._lock, window._project_store._conn:
            window._project_store._conn.execute("UPDATE projects SET title_ru = 'Fresh data' WHERE id = ?", (first,))
        window._request_account_projects_load(accounts[0])
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and (
            window._account_projects_pending or window._account_projects_thread is not None
        ):
            from PyQt6.QtTest import QTest
            QTest.qWait(10)
        assert window._account_projects_loaded_id == accounts[0]
        assert any(row["id"] == first and row["title_ru"] == "Fresh data" for row in window._account_projects_all_rows)
    finally:
        window._account_projects_timer.stop()
        window.close()
