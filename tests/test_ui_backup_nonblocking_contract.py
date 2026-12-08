"""Regression contracts for UI freeze fixes; runnable without PyQt6 installed."""
from pathlib import Path
import ast


BASE = Path(__file__).resolve().parents[1] / "src/full_cycle_app"


def _class_methods(relative: str, class_name: str) -> dict[str, str]:
    source = (BASE / relative).read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: ast.get_source_segment(source, n) or ""
            for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_manual_backup_runs_on_qthread_not_ui() -> None:
    methods = _class_methods("storage/ui/backups.py", "DatabaseBackupsDialog")
    worker = _class_methods("storage/ui/backups.py", "_BackupOperationWorker")
    assert '_start_operation("create")' in methods["_create_backup"]
    assert 'create_backup(reason="manual"' not in methods["_create_backup"]
    assert 'schedule_restore(self.path)' in worker["run"]
    assert 'thread.started.connect(worker.run)' in methods["_start_operation"]
    assert 'worker.finished.connect(thread.quit)' in methods["_start_operation"]


def test_backup_workers_guard_parent_dialog_lifetime() -> None:
    methods = _class_methods("ui/settings.py", "SettingsDialog")
    for name in ("reject", "closeEvent"):
        assert "self._backups_busy()" in methods[name]
    methods = _class_methods("storage/ui/backups.py", "DatabaseBackupsDialog")
    for name in ("reject", "closeEvent"):
        assert "self.is_busy()" in methods[name]


def test_timer_callbacks_offload_profiler_io() -> None:
    source = (BASE / "ui/main_window/maintenance.py").read_text(encoding="utf-8")
    assert 'self._run_performance_background("sample")' in source
    assert 'self._run_performance_background("flush")' in source
    assert 'threading.Thread(target=run, name=f"perf-{kind}", daemon=True)' in source
    assert 'active.is_alive()' in source


def test_diagnostics_refresh_does_not_flush_sqlite() -> None:
    methods = _class_methods("ui/performance.py", "PerformanceDiagnosticsDialog")
    assert "self.profiler.flush()" not in methods["_refresh"]
    methods = _class_methods("common/performance.py", "PerformanceProfiler")
    assert "self.flush()" not in methods["list_sessions"]
    assert "return self.current_snapshot()" in methods["load_session"]
