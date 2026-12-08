from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.projects.filters import project_ids_for_lifecycles, selected_project_lifecycles


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"
ACCOUNTS_UI = ROOT / "src" / "full_cycle_app" / "accounts" / "ui" / "rulate.py"


def _rows() -> list[dict]:
    return [
        {"id": 1, "rulate_book_id": 101, "lifecycle_status": "active"},
        {"id": 2, "rulate_book_id": 102, "lifecycle_status": "completed"},
        {"id": 3, "rulate_book_id": 103, "lifecycle_status": "archive"},
        {"id": 4, "rulate_book_id": 0, "lifecycle_status": "active"},
        {"id": 5, "rulate_book_id": 105, "lifecycle_status": "ACTIVE"},
    ]


def test_account_sync_active_checkbox_excludes_completed_and_archive() -> None:
    lifecycles = selected_project_lifecycles(active=True, completed=False, archive=False)
    assert lifecycles == {"active"}
    assert project_ids_for_lifecycles(_rows(), lifecycles, require_rulate_book=True) == [1, 5]


def test_account_sync_combines_checked_lifecycle_categories() -> None:
    lifecycles = selected_project_lifecycles(active=False, completed=True, archive=True)
    assert lifecycles == {"completed", "archive"}
    assert project_ids_for_lifecycles(_rows(), lifecycles, require_rulate_book=True) == [2, 3]


def test_account_sync_with_no_lifecycle_checkbox_selected_returns_no_projects() -> None:
    lifecycles = selected_project_lifecycles(active=False, completed=False, archive=False)
    assert lifecycles == set()
    assert project_ids_for_lifecycles(_rows(), lifecycles, require_rulate_book=True) == []


def test_lifecycle_filter_can_be_reused_without_rulate_id_requirement() -> None:
    lifecycles = selected_project_lifecycles(active=True, completed=False, archive=False)
    assert project_ids_for_lifecycles(_rows(), lifecycles) == [1, 4, 5]


def test_manual_account_sync_passes_filtered_project_ids_to_worker() -> None:
    source = read_feature_source(MAIN)
    sync = source.split("def _sync_rulate_account_projects", 1)[1].split("def _on_account_sync_status", 1)[0]
    assert "selected_lifecycles = self._selected_project_lifecycles()" in sync
    assert "project_ids = self._account_sync_project_ids(aid)" in sync
    assert "project_ids=project_ids" in sync
    assert "if not selected_lifecycles:" in sync
    assert "if not project_ids:" in sync


def test_project_table_and_account_sync_share_same_lifecycle_selector() -> None:
    source = read_feature_source(MAIN)
    reload_block = source.split("def _reload_projects", 1)[1].split("def _project_lifecycle_visible", 1)[0]
    assert "selected_lifecycles = self._selected_project_lifecycles()" in reload_block
    assert "def _selected_project_lifecycles" in source
    assert "selected_project_lifecycles(" in source


def test_account_sync_tooltip_mentions_lifecycle_checkboxes() -> None:
    source = read_feature_source(ACCOUNTS_UI)
    assert "с учётом галочек Активные / Завершённые / Архив" in source
