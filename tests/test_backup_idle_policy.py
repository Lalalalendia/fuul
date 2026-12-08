from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.backup import DatabaseBackupManager


def test_automatic_backup_uses_fast_compression_policy() -> None:
    # Защищает различие automatic/manual compression без изменения safety backup semantics.
    text = read_feature_source(Path("src/full_cycle_app/storage/backup.py"))
    assert 'compression_level = 1 if str(reason or "").strip().lower() in _AUTOMATIC_REASONS else 6' in text


def test_periodic_backup_is_gated_by_activity_registry() -> None:
    # Не позволяет таймеру backup конкурировать с тяжёлыми pipeline stages.
    text = read_feature_source(Path("src/full_cycle_app/ui/main_window/window.py"))
    method = text.split("def _start_periodic_db_backup", 1)[1].split("def _ensure_safety_db_backup", 1)[0]
    assert 'activity_registry.is_busy("translation", "source", "publish", "qc", "statistics", "chrome")' in method
    assert 'activity_registry.set_active("backup", True)' in method
    assert 'activity_registry.set_active("backup", False)' in method
