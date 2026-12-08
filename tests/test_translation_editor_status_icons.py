from source_contracts import read_feature_source
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EDITOR = ROOT / "src/full_cycle_app/translation/ui/editor/window.py"


def test_translation_editor_status_column_uses_icons_and_tooltips() -> None:
    # Защищает компактный icon-only статус без зависимости теста от установленного PyQt6 runtime.
    source = read_feature_source(EDITOR)
    assert 'STATUS_ICONS = {' in source
    assert 'if role == Qt.ItemDataRole.DecorationRole and index.column() == 3:' in source
    assert 'return self._status_icon(status)' in source
    assert 'if role == Qt.ItemDataRole.ToolTipRole and index.column() == 3:' in source
    assert 'return f"Статус: {self.STATUS_TEXT.get(status, status or \'—\')}"' in source
    assert 'if index.column() == 3:\n                return None' in source


def test_translation_editor_status_column_uses_content_width_and_blank_header() -> None:
    # Колонка статуса должна быть без текстового заголовка и подбираться по содержимому.
    source = read_feature_source(EDITOR)
    assert 'HEADERS = ["№", "Название", "Тип", "", "QC"]' in source
    assert 'header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)' in source
    assert 'self.chapters_table.setColumnWidth(3, 62)' not in source
    assert 'header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)' not in source
