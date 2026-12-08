from source_contracts import read_feature_source
from pathlib import Path


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")


def test_editor_tab_switch_preserves_relative_scroll_position() -> None:
    # Защищает перенос вертикальной позиции между preview/rich/code при смене режима редактора.
    text = read_feature_source(EDITOR)
    assert "self.editor_tabs.currentChanged.connect(self._on_editor_tab_changed)" in text
    assert "def _capture_editor_scroll_ratio" in text
    assert "float(scroll.value()) / float(maximum)" in text
    assert "def _restore_editor_scroll_ratio" in text
    assert "maximum * max(0.0, min(1.0, float(ratio)))" in text
    assert "QTimer.singleShot(0" in text


def test_editor_scroll_position_resets_for_new_chapter_and_does_not_override_qc_navigation() -> None:
    # Не переносит старую позицию на новую главу и не мешает явному переходу к QC-проблеме.
    text = read_feature_source(EDITOR)
    load = text.split("def _load_chapter", 1)[1].split("def _translation_status_text", 1)[0]
    qc = text.split("def _on_qc_issue_clicked", 1)[1].split("def _on_global_qc_issue_clicked", 1)[0]
    assert "self._editor_scroll_ratio = 0.0" in load
    assert "if self.editor_tabs.currentIndex() != 1:" in qc
    assert "self._suppress_editor_scroll_restore_once = True" in qc
    assert "self.rich_edit.ensureCursorVisible()" in qc
