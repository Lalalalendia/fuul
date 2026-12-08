from __future__ import annotations

import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from full_cycle_app.config.paths import prepare_runtime_environment


def _queue_idle_startup_backup(window) -> None:
    """Launch automatic backup after the window is visible, retrying if busy.

    The existing MainWindow worker already serializes backups and refuses to
    compete with source/translation/publication activity.  The timer doesn't
    touch SQLite or zip files on the Qt event loop.
    """
    def try_launch() -> None:
        previous = window._db_backup_thread
        if previous is not None and previous.is_alive():
            return
        window._start_periodic_db_backup()
        if window._db_backup_thread is None or window._db_backup_thread is previous:
            QTimer.singleShot(15_000, try_launch)

    QTimer.singleShot(3_000, try_launch)


def main() -> int:
    # Must precede GUI imports: parser modules resolve data paths during import.
    data_dir = prepare_runtime_environment()

    from full_cycle_app.storage.backup import DatabaseBackupManager
    from full_cycle_app.storage.startup_guard import StartupBackupGuard

    backup_manager = DatabaseBackupManager(data_dir)
    restore_result = None
    restore_error = ""
    try:
        restore_result = backup_manager.apply_pending_restore()
    except Exception as exc:
        restore_error = str(exc)
        print(f"[DB-BACKUP ERROR] pending restore failed: {exc}", flush=True)

    # Important: ProjectStore may run schema/data migrations during MainWindow
    # construction. Preserve a BEFORE-migration snapshot when code/schema differs
    # from the previous successful boot. Do not copy every database on every boot
    # merely because user rows changed since the previous automatic snapshot.
    guard = StartupBackupGuard(data_dir)
    startup_backup_error = ""
    preupgrade_required = True
    try:
        preupgrade_required, why = guard.requires_pre_migration_backup()
        if preupgrade_required:
            print(f"[DB-BACKUP] checking pre-migration safety snapshot: {why}", flush=True)
            created = backup_manager.create_backup(reason="startup", skip_if_unchanged=True)
            if created is not None:
                print(f"[DB-BACKUP] before migration: {created.path.name}", flush=True)
            else:
                print("[DB-BACKUP] existing automatic snapshot is current (or no DB yet)", flush=True)
        else:
            print("[DB-BACKUP] regular startup: backup moved to background", flush=True)
    except Exception as exc:
        startup_backup_error = str(exc)
        print(f"[DB-BACKUP ERROR] safety snapshot failed: {exc}", flush=True)

    if startup_backup_error:
        # Fail closed: avoid mutating SQLite without the required safety snapshot.
        app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(
            None,
            "Не удалось создать защитный бэкап",
            "Приложение не будет открывать базы перед возможной миграцией.\n\n"
            f"Ошибка: {startup_backup_error}\n\n"
            "Проверьте свободное место и доступность папки data/db_backups.",
        )
        return 2

    from full_cycle_app.common.performance import configure_performance_profiler
    configure_performance_profiler(data_dir)

    from full_cycle_app.ui import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.show()

    try:
        guard.mark_ready()
    except Exception as exc:
        # Missing marker means another pre-migration backup on the next boot,
        # never silently forgetting that a new build may have touched the DB.
        print(f"[DB-BACKUP WARN] startup guard was not saved: {exc}", flush=True)

    # Same periodic worker as before, but also run once shortly after the GUI
    # appears so a user's recent changes are backed up without a 30-minute wait.
    _queue_idle_startup_backup(window)

    from full_cycle_app.config.paths import last_manual_import_result
    manual_import_result = last_manual_import_result()
    if manual_import_result:
        source = str(manual_import_result.get("source") or "старой программы")
        rollback = str(manual_import_result.get("rollback") or "")
        text = f"Данные импортированы из:\n{source}"
        if rollback:
            text += f"\n\nПредыдущее состояние сохранено в:\n{rollback}"
        QTimer.singleShot(0, lambda message=text: QMessageBox.information(window, "Импорт старых данных", message))

    if restore_result:
        restored = len(restore_result.get("restored") or [])
        emergency = str(restore_result.get("emergency_backup") or "")
        text = f"Базы восстановлены из {restore_result.get('backup')}.\nВосстановлено файлов: {restored}."
        if emergency:
            text += f"\nАварийный снимок прежнего состояния: {emergency}."
        if restore_result.get("emergency_backup_error"):
            text += "\n\nВнимание: аварийный снимок прежнего состояния создать не удалось."
        QTimer.singleShot(0, lambda message=text: QMessageBox.information(window, "Восстановление БД", message))
    elif restore_error:
        QTimer.singleShot(0, lambda message=restore_error: QMessageBox.warning(window, "Восстановление БД", message))

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
