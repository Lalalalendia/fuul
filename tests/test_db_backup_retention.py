import sqlite3
from pathlib import Path

from full_cycle_app.storage.backup import DatabaseBackupManager


def _create_projects_db(data_dir: Path) -> None:
    # Создаёт минимальную валидную SQLite БД для реального backup-flow.
    conn = sqlite3.connect(data_dir / "projects.sqlite3")
    try:
        conn.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO sample(value) VALUES ('ok')")
        conn.commit()
    finally:
        conn.close()


def test_backup_retention_never_keeps_more_than_seven_archives(tmp_path: Path) -> None:
    # Проверяет вытеснение самых старых архивов независимо от manual/automatic reason.
    _create_projects_db(tmp_path)
    manager = DatabaseBackupManager(tmp_path)

    created = []
    for index in range(10):
        info = manager.create_backup(reason="manual" if index % 2 else "periodic")
        assert info is not None
        created.append(info.path.name)

    remaining = manager.list_backups()
    assert len(remaining) == 7
    assert set(created[-7:]) == {item.path.name for item in remaining}


def test_backup_manager_prunes_legacy_overflow_on_startup(tmp_path: Path) -> None:
    # Проверяет, что старый overflow сокращается до семи уже при следующем запуске менеджера.
    _create_projects_db(tmp_path)
    manager = DatabaseBackupManager(tmp_path)
    for _index in range(7):
        assert manager.create_backup(reason="manual") is not None
    # Имитируем архив, оставшийся от старой версии без retention.
    source = manager.list_backups()[-1].path
    for index in range(3):
        (manager.backup_dir / f"db_legacy_copy_{index}.zip").write_bytes(source.read_bytes())

    restarted = DatabaseBackupManager(tmp_path)

    assert len(list(restarted.backup_dir.glob("db_*.zip"))) <= 7
