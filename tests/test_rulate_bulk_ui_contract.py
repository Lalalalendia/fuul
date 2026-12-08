"""Static contract checks for main-window Rulate batch buttons."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "ui" / "main_window"


def test_rulate_batch_actions_follow_multi_selection_and_are_stoppable():
    shell = (ROOT / "shell.py").read_text(encoding="utf-8")
    actions = (ROOT / "rulate.py").read_text(encoding="utf-8")
    projects = (ROOT / "projects.py").read_text(encoding="utf-8")
    assert "SelectionMode.ExtendedSelection" in shell
    assert 'QPushButton("Собрать главы")' in shell
    assert 'QPushButton("Собрать жанры и теги")' in shell
    assert 'QPushButton("Остановить сбор")' in shell
    assert "self._selected_projects()" in actions
    assert "RulateBulkCollectWorker(" in actions
    assert "worker.project_finished.connect" in actions
    assert "worker.stop()" in actions
    assert "self._bulk_rulate_project_ids" in projects
    assert "Этап 1 — оглавления:" in actions
    assert "Этап 2 — тексты:" in actions
