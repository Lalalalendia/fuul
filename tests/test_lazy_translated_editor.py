from source_contracts import read_feature_source
from pathlib import Path


EDITOR_PATH = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "window.py"


def test_editor_keeps_one_canonical_html_and_materializes_active_tab_only() -> None:
    # Защищает lazy-editor: inactive Qt documents очищаются, а source of truth остаётся canonical HTML.
    source = read_feature_source(EDITOR_PATH)
    assert "self._canonical_html" in source
    assert "self._materialized_editor_tabs" in source
    assert "def _materialize_editor_tab" in source
    assert "def _invalidate_inactive_editor_tabs" in source
    tab_changed = source.split("def _on_editor_tab_changed", 1)[1].split("def _active_text_edit", 1)[0]
    assert "self._invalidate_inactive_editor_tabs(index)" in tab_changed
    assert "self._materialize_editor_tab(index)" in tab_changed
    assert tab_changed.index("_invalidate_inactive_editor_tabs") < tab_changed.index("_materialize_editor_tab")


def test_editor_changes_invalidate_other_materialized_views() -> None:
    # Проверяет, что code/rich edit обновляет canonical snapshot и не синхронизирует три документа на каждую правку.
    source = read_feature_source(EDITOR_PATH)
    code_changed = source.split("def _on_code_changed", 1)[1].split("def _on_rich_changed", 1)[0]
    rich_changed = source.split("def _on_rich_changed", 1)[1].split("def _mark_dirty", 1)[0]
    assert "self._canonical_html = self.code_edit.toPlainText()" in code_changed
    assert "self._invalidate_inactive_editor_tabs(2)" in code_changed
    assert "preview_edit.setHtml" not in code_changed
    assert "rich_edit.setHtml" not in code_changed
    assert "self._canonical_html = self.rich_edit.toHtml()" in rich_changed
    assert "self._invalidate_inactive_editor_tabs(1)" in rich_changed
    assert "preview_edit.setHtml" not in rich_changed
    assert "code_edit.setPlainText" not in rich_changed
