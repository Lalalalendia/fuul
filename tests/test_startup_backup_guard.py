"""The startup safety gate must be cheap for data-only changes, strict for migrations."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.storage.startup_guard import StartupBackupGuard


def _projects_db(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    db = root / 'projects.sqlite3'
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE chapters(id INTEGER PRIMARY KEY, text TEXT)')
        con.execute("INSERT INTO chapters(text) VALUES ('first')")
    return db


def _fixture(tmp_path: Path) -> tuple[StartupBackupGuard, Path, Path]:
    package = tmp_path / 'fake_package'
    package.mkdir(parents=True)
    (package / 'schema.py').write_text('OLD_SCHEMA = True\n', encoding='utf-8')
    db = _projects_db(tmp_path / 'data')
    return StartupBackupGuard(db.parent, package), db, package


def test_first_launch_requires_safety_backup_then_unchanged_launch_skips_it(tmp_path: Path) -> None:
    gate, db, _ = _fixture(tmp_path)
    needed, _ = gate.requires_pre_migration_backup()
    assert needed
    gate.mark_ready()  # after MainWindow finished opening all DBs
    assert gate.requires_pre_migration_backup()[0] is False

    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO chapters(text) VALUES ('second')")
    # Ordinary editing changes mtime and data but not schema or application version.
    assert gate.requires_pre_migration_backup()[0] is False


def test_new_code_or_schema_change_requires_presnapshot(tmp_path: Path) -> None:
    gate, db, package = _fixture(tmp_path)
    gate.mark_ready()
    (package / 'schema.py').write_text('OLD_SCHEMA = False\n', encoding='utf-8')
    assert gate.requires_pre_migration_backup()[0] is True
    gate.mark_ready()  # simulate successful migration
    assert gate.requires_pre_migration_backup()[0] is False

    with sqlite3.connect(db) as con:
        con.execute('ALTER TABLE chapters ADD COLUMN updated_at TEXT')
    assert gate.requires_pre_migration_backup()[0] is True
    gate.mark_ready()
    assert gate.requires_pre_migration_backup()[0] is False


def test_marker_is_not_an_implicit_safety_snapshot(tmp_path: Path) -> None:
    gate, _, _ = _fixture(tmp_path)
    gate.mark_ready()
    gate.marker_path.write_text('{bad json', encoding='utf-8')
    assert gate.requires_pre_migration_backup()[0]
    gate.marker_path.unlink()
    assert gate.requires_pre_migration_backup()[0]


def test_guard_only_reads_database_and_never_creates_missing_files(tmp_path: Path) -> None:
    package = tmp_path / 'code'
    package.mkdir(parents=True)
    (package / 'app.py').write_text('pass\n')
    root = tmp_path / 'data'
    gate = StartupBackupGuard(root, package)
    assert not (root / 'projects.sqlite3').exists()
    assert gate.requires_pre_migration_backup()[0]
    assert not root.exists()


def test_preupgrade_snapshot_contains_original_rows(tmp_path: Path) -> None:
    gate, db, _ = _fixture(tmp_path)
    manager = DatabaseBackupManager(db.parent)
    assert gate.requires_pre_migration_backup()[0]
    archived = manager.create_backup(reason='startup', skip_if_unchanged=True)
    assert archived is not None
    assert archived.path.exists()
    with sqlite3.connect(db) as con:
        con.execute('ALTER TABLE chapters ADD COLUMN new_field TEXT')
    gate.mark_ready()
    assert manager.inspect_backup(archived.path, verify_databases=True)
    assert gate.requires_pre_migration_backup()[0] is False


def test_guard_marker_is_written_atomically_and_tolerates_unicode_paths(tmp_path: Path) -> None:
    gate, _, _ = _fixture(tmp_path / 'данные с пробелами')
    gate.mark_ready()
    saved = json.loads(gate.marker_path.read_text(encoding='utf-8'))
    assert saved['version'] == 1
    assert gate.requires_pre_migration_backup()[0] is False
    assert not list(gate.marker_path.parent.glob('.startup_guard_*.tmp'))


def test_main_window_is_shown_before_regular_auto_backup_is_queued() -> None:
    # AST/source-level contract runs without PyQt6 in the CI environment.
    root = Path(__file__).resolve().parents[1]
    code = (root / 'src/full_cycle_app/app/main.py').read_text(encoding='utf-8')
    assert code.index('window.show()') < code.rfind('_queue_idle_startup_backup(window)')
    assert code.index('guard.mark_ready()') > code.index('window = MainWindow()')
    assert 'QTimer.singleShot(3_000, try_launch)' in code
    assert 'startup_backup_error' in code and 'return 2' in code


def _load_main_with_qt_stubs(monkeypatch, tmp_path: Path, events: list[str]):
    """Use a fake Qt loop but the real backup manager and real guard."""
    import importlib.util
    import sys
    from types import ModuleType, SimpleNamespace

    timers: list[tuple[int, object]] = []

    class Timer:
        @staticmethod
        def singleShot(ms, callback):
            timers.append((ms, callback))

    class App:
        @staticmethod
        def instance():
            return None

        def __init__(self, argv):
            events.append('QApplication')

        def exec(self):
            events.append('event_loop')
            return 0

    class Window:
        def __init__(self):
            self._db_backup_thread = None
            events.append('Window.__init__')

        def show(self):
            events.append('show')

        def _start_periodic_db_backup(self):
            events.append('background_backup_start')
            self._db_backup_thread = SimpleNamespace(is_alive=lambda: False)

    qt = ModuleType('PyQt6')
    core = ModuleType('PyQt6.QtCore')
    core.QTimer = Timer
    widgets = ModuleType('PyQt6.QtWidgets')
    widgets.QApplication = App
    widgets.QMessageBox = SimpleNamespace(
        critical=lambda *a: events.append('critical'),
        warning=lambda *a: events.append('warning'),
        information=lambda *a: events.append('information'),
    )
    monkeypatch.setitem(sys.modules, 'PyQt6', qt)
    monkeypatch.setitem(sys.modules, 'PyQt6.QtCore', core)
    monkeypatch.setitem(sys.modules, 'PyQt6.QtWidgets', widgets)

    ui = ModuleType('full_cycle_app.ui')
    ui.MainWindow = Window
    monkeypatch.setitem(sys.modules, 'full_cycle_app.ui', ui)
    import full_cycle_app.config.paths as paths
    import full_cycle_app.common.performance as perf
    monkeypatch.setattr(paths, 'prepare_runtime_environment', lambda: tmp_path / 'data')
    monkeypatch.setattr(paths, 'last_manual_import_result', lambda: None)
    monkeypatch.setattr(perf, 'configure_performance_profiler', lambda _dir: None)
    module_file = Path(__file__).resolve().parents[1] / 'src/full_cycle_app/app/main.py'
    spec = importlib.util.spec_from_file_location('startup_main_stub_for_test', module_file)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod, timers


def test_full_startup_runs_upgrade_snapshot_once_and_defers_regular_backup(
    tmp_path: Path, monkeypatch,
) -> None:
    import full_cycle_app.storage.backup as backups
    events: list[str] = []
    _projects_db(tmp_path / 'data')
    mod, timers = _load_main_with_qt_stubs(monkeypatch, tmp_path, events)
    actual = backups.DatabaseBackupManager.create_backup

    def instrument(manager, *, reason='manual', skip_if_unchanged=False, prune=True):
        events.append(f'backup:{reason}')
        return actual(manager, reason=reason, skip_if_unchanged=skip_if_unchanged, prune=prune)
    monkeypatch.setattr(backups.DatabaseBackupManager, 'create_backup', instrument)

    assert mod.main() == 0
    assert events.index('backup:startup') < events.index('show')
    assert any(ms == 3_000 for ms, _ in timers)
    assert events[-1] == 'event_loop'

    events.clear()
    timers.clear()
    # Simulates an edit to book content between normal launches.
    with sqlite3.connect(tmp_path / 'data/projects.sqlite3') as db:
        db.execute("INSERT INTO chapters(text) VALUES ('updated')")
    assert mod.main() == 0
    assert 'backup:startup' not in events
    assert events.index('show') < events.index('event_loop')
    assert any(ms == 3_000 for ms, _ in timers)
    initial_callback = next(fn for ms, fn in timers if ms == 3_000)
    initial_callback()
    assert events.index('show') < events.index('background_backup_start')


def test_backup_error_fails_closed_before_opening_database(tmp_path: Path, monkeypatch) -> None:
    import full_cycle_app.storage.backup as backups
    events: list[str] = []
    _projects_db(tmp_path / 'data')
    mod, _ = _load_main_with_qt_stubs(monkeypatch, tmp_path, events)

    def broken(*args, **kwargs):
        raise PermissionError('simulated failure')

    monkeypatch.setattr(backups.DatabaseBackupManager, 'create_backup', broken)
    assert mod.main() == 2
    assert 'critical' in events
    assert 'Window.__init__' not in events
    assert not (tmp_path / 'data/db_backups/.startup_backup_guard.json').exists()
