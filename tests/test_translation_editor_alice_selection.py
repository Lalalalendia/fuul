from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "shell.py"
WINDOW = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "window.py"
ALICE = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "alice_selection.py"


def test_editor_exposes_alice_selection_button_and_composed_actions() -> None:
    shell = SHELL.read_text(encoding="utf-8")
    window = WINDOW.read_text(encoding="utf-8")
    assert 'QPushButton("✨ Alice: выделение")' in shell
    assert "Выделите русский текст" in shell
    assert "AliceSelectionEditorActions" in window
    assert "_start_alice_selection_edit" in shell


def test_editor_alice_selection_is_threaded_previewed_and_not_auto_saved() -> None:
    source = ALICE.read_text(encoding="utf-8")
    assert "class _AliceSelectionWorker(QObject)" in source
    assert "QThread(self)" in source
    assert "build_alice_selection_request" in source
    assert "parse_alice_selection_response" in source
    assert "apply_alice_selection_edits" in source
    assert "setDetailedText" in source
    assert "QMessageBox.StandardButton.Yes" in source
    assert "_set_html_everywhere(edited_html)" in source
    assert "_mark_dirty()" in source
    assert "save_chapter_translation_edit" not in source
    assert "save_chapter_translations" not in source


def test_editor_alice_selection_has_transport_stage_status_and_stop() -> None:
    source = ALICE.read_text(encoding="utf-8")
    shell = SHELL.read_text(encoding="utf-8")
    assert "ожидаю ответ" in source
    assert "ответ получен" in source
    assert "safe-gates" in source
    assert "_stop_alice_selection_edit" in source
    assert 'QPushButton("⏹ Alice")' in shell


def test_editor_alice_selection_routes_live_stages_to_project_log_and_supports_multi_segment_result() -> None:
    source = ALICE.read_text(encoding="utf-8")
    window = WINDOW.read_text(encoding="utf-8")
    assert "project_log_requested = pyqtSignal(str)" in window
    assert "_alice_project_log" in source
    assert "[ALICE][EDITOR]" in source
    assert "safe_proposals" in source
    assert "rejected_changes" in source
    assert "apply_alice_selection_edits" in source

