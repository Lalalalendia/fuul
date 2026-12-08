from __future__ import annotations

from source_contracts import read_feature_source
from pathlib import Path
from types import SimpleNamespace

from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.projects.deletion import delete_projects_with_optional_backup
from full_cycle_app.projects.listing import project_translation_in_progress
from full_cycle_app.storage.store import ProjectStore


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
PROJECT_DELETE_WORKER = Path("src/full_cycle_app/projects/ui/deletion.py")


def test_translation_activity_classifier_covers_live_translator_phases() -> None:
    # Перевод, подготовка и glossary-фаза одного translator pipeline считаются активностью на главной странице.
    for status in ("translation_preparing", "glossary_preparing", "glossary_running", "translation_running"):
        assert project_translation_in_progress({"stage": "translator", "status": status}) is True
    assert project_translation_in_progress({"stage": "translator", "status": "translation_ready"}) is False
    assert project_translation_in_progress({"stage": "source", "status": "translation_running"}) is False


def test_project_model_pins_translation_rows_without_replacing_user_sort() -> None:
    # Защищает stable two-pass sort: текущий столбец сортируется первым, translator-active затем только поднимается вверх.
    text = read_feature_source(MAIN_WINDOW)
    block = text.split("def _sort_rows", 1)[1].split("def sort", 1)[0]
    assert "self._rows.sort(key=key, reverse=reverse)" in block
    assert "self._rows.sort(key=lambda row: 0 if project_translation_in_progress(row) else 1)" in block
    assert "translation_rank = 0 if project_translation_in_progress(project) else 1" in text


def test_main_project_title_marks_and_highlights_live_translation() -> None:
    # Пользователь видит не только верхнюю позицию, но и явный ▶ marker/выделение строки перевода.
    text = read_feature_source(MAIN_WINDOW)
    assert 'return f"▶ {title}" if project_translation_in_progress(row) else title' in text
    assert 'if project_translation_in_progress(row):\n                return QColor("#fff4cc")' in text
    assert 'parts.append(f"Сейчас: {_STATUS_LABELS.get(status, status)}")' in text


class _BackupOk:
    def __init__(self) -> None:
        self.calls = 0

    def create_backup(self, **_kwargs):
        self.calls += 1
        return SimpleNamespace(path=Path("db_test_pre_delete_project.zip"))


class _BackupFail:
    def create_backup(self, **_kwargs):
        raise OSError("disk full")


class _StoreFake:
    def __init__(self) -> None:
        self.deleted: list[list[int]] = []

    def delete_projects(self, project_ids):
        ids = list(project_ids)
        self.deleted.append(ids)
        return len(ids)


def test_project_delete_core_runs_backup_then_bulk_delete() -> None:
    # UI-free operation сохраняет safety semantics, дедуплицирует ID и делает один bulk DELETE.
    store = _StoreFake()
    backup = _BackupOk()
    result = delete_projects_with_optional_backup(
        project_store=store,
        backup_manager=backup,
        project_ids=[4, 2, 4],
        create_backup=True,
    )

    assert backup.calls == 1
    assert store.deleted == [[2, 4]]
    assert result["ok"] is True
    assert result["backup_name"] == "db_test_pre_delete_project.zip"


def test_project_delete_core_stops_before_delete_when_backup_failed() -> None:
    # До явного согласия пользователя на режим без backup удаление не начинается.
    store = _StoreFake()
    result = delete_projects_with_optional_backup(
        project_store=store,
        backup_manager=_BackupFail(),
        project_ids=[7],
        create_backup=True,
    )

    assert store.deleted == []
    assert result["ok"] is False
    assert result["kind"] == "backup"
    assert "disk full" in result["message"]


def test_project_delete_core_can_continue_without_backup_after_confirmation() -> None:
    # Повторный запуск после GUI-confirmation пропускает backup, но использует тот же bulk delete.
    store = _StoreFake()
    backup = _BackupOk()
    result = delete_projects_with_optional_backup(
        project_store=store,
        backup_manager=backup,
        project_ids=[9, 8],
        create_backup=False,
    )

    assert backup.calls == 0
    assert store.deleted == [[8, 9]]
    assert result["ok"] is True


def test_project_delete_hot_path_is_moved_off_gui_thread() -> None:
    # Click-handler больше не архивирует БД и не делает cascading DELETE в Qt GUI thread.
    text = read_feature_source(MAIN_WINDOW)
    selected = text.split("def _delete_selected_projects", 1)[1].split("def _delete_project_from_card", 1)[0]
    card = text.split("def _delete_project_from_card", 1)[1].split("def _append_log", 1)[0]
    starter = text.split("def _start_project_deletion", 1)[1].split("def _on_project_delete_worker_result", 1)[0]
    worker = read_feature_source(PROJECT_DELETE_WORKER)

    assert "_ensure_safety_db_backup" not in selected
    assert ".delete_projects(" not in selected
    assert "_ensure_safety_db_backup" not in card
    assert ".delete_project(" not in card
    assert "QThread(self)" in starter
    assert "worker.moveToThread(thread)" in starter
    assert "delete_projects_with_optional_backup" in worker


def test_project_delete_core_integrates_real_backup_and_cascade(tmp_path: Path) -> None:
    # Реальный SQLite backup и cascading delete работают последовательно в UI-free core path.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="delete", site_user_id=44001)
        project_id = store.add_project(
            rulate_book_id=44002,
            rulate_url="https://tl.rulate.ru/book/44002",
            title_ru="Удаляемый",
            account_id=account_id,
        )
        store.add_or_update_source(
            project_id=project_id,
            source_book_id=1,
            source_url="https://example.test/book/1",
            domain="example.test",
            external_book_id="1",
            toc_count=3,
        )
        manager = DatabaseBackupManager(tmp_path)
        result = delete_projects_with_optional_backup(
            project_store=store,
            backup_manager=manager,
            project_ids=[project_id],
            create_backup=True,
        )

        assert result["ok"] is True
        assert result["deleted"] == 1
        assert store.get_project(project_id) is None
        assert (tmp_path / "db_backups" / result["backup_name"]).is_file()
    finally:
        store.close()


def test_project_delete_has_index_for_set_null_discovery_fk(tmp_path: Path) -> None:
    # Cascading project delete не должен сканировать всю source-discovery таблицу ради ON DELETE SET NULL.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        with store._read_connection() as conn:
            indexes = {
                str(row[1])
                for row in conn.execute("PRAGMA index_list('rulate_source_discovery')").fetchall()
            }
        assert "idx_rulate_source_discovery_project" in indexes
    finally:
        store.close()
