from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.book_snapshot import rulate_lifecycle_from_site_status


ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS_UI = ROOT / "src" / "full_cycle_app" / "accounts" / "ui" / "rulate.py"
MAIN = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"
ACCOUNT_SYNC = ROOT / "src" / "full_cycle_app" / "rulate" / "account_sync.py"


def _make_project(store: ProjectStore) -> tuple[int, int]:
    account_id = store.add_account(login="owner", site_user_id=6578)
    project_id = store.add_project(
        rulate_book_id=205823,
        rulate_url="https://tl.rulate.ru/book/205823",
        title_ru="Книга",
        account_id=account_id,
    )
    return account_id, project_id


def test_rulate_visible_state_maps_to_local_lifecycle() -> None:
    assert rulate_lifecycle_from_site_status("В работе") == "active"
    assert rulate_lifecycle_from_site_status("В процессе") == "active"
    assert rulate_lifecycle_from_site_status("Завершён") == "completed"
    assert rulate_lifecycle_from_site_status("Завершен") == "completed"
    assert rulate_lifecycle_from_site_status("Брошен") == "archive"
    assert rulate_lifecycle_from_site_status("Заброшена") == "archive"
    assert rulate_lifecycle_from_site_status("Неизвестно") is None


def test_rulate_snapshot_updates_toc_raw_site_state_and_lifecycle_atomically(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        _account_id, project_id = _make_project(store)
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {
                    "rulate_chapter_id": 11,
                    "chapter_number": 1,
                    "chapter_title": "Глава 1",
                    "chapter_url": "https://tl.rulate.ru/book/205823/11",
                }
            ],
            site_status="Завершён",
            lifecycle_status="completed",
        )
        project = store.get_project(project_id)
        assert project is not None
        assert project["rulate_chapter_count"] == 1
        assert project["rulate_site_status"] == "Завершён"
        assert project["lifecycle_status"] == "completed"

        # Unknown Rulate wording is remembered but must not overwrite a known local lifecycle.
        store.replace_rulate_chapter_snapshot(
            project_id,
            [],
            site_status="Приостановлен владельцем",
            lifecycle_status=None,
        )
        project = store.get_project(project_id)
        assert project is not None
        assert project["rulate_site_status"] == "Приостановлен владельцем"
        assert project["lifecycle_status"] == "completed"
    finally:
        store.close()


def test_account_ui_uses_compact_sync_button_and_double_click_profile() -> None:
    source = read_feature_source(ACCOUNTS_UI)
    assert 'QPushButton("🔄")' in source
    assert 'QPushButton("Профиль")' not in source
    assert "itemDoubleClicked.connect(self._on_item_double_clicked)" in source
    assert "if item is None or int(item.column()) != self.COL_LOGIN" in source
    assert "self._open_profile()" in source
    assert "sync_requested = pyqtSignal(int)" in source


def test_account_sync_reuses_one_browser_and_updates_every_project() -> None:
    worker = read_feature_source(ACCOUNT_SYNC)
    main = read_feature_source(MAIN)
    assert "with managed_chrome_profile(" in worker
    assert "for index, project in enumerate(projects, start=1)" in worker
    assert "collect_rulate_book_page_snapshot(page)" in worker
    assert "replace_rulate_chapter_snapshot(" in worker
    assert "sync_requested.connect(self._sync_rulate_account_projects)" in main
    assert "RulateAccountProjectsSyncWorker" in main
