from source_contracts import read_feature_source
from pathlib import Path


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")


def test_projects_default_to_rulate_id_descending() -> None:
    # Проверяет UI-контракт начального порядка: Rulate ID от большего к меньшему.
    text = read_feature_source(MAIN_WINDOW)
    model_init = text.split("class ProjectTableModel", 1)[1].split("def rowCount", 1)[0]
    build_ui = text.split("def _build_ui", 1)[1].split("def _open_statistics_window", 1)[0]

    assert "self._sort_column = 4" in model_init
    assert "self._sort_order = Qt.SortOrder.DescendingOrder" in model_init
    assert "header.setSortIndicator(self.COL_RULATE_ID, Qt.SortOrder.DescendingOrder)" in build_ui
    assert "self._projects_model.sort(self.COL_RULATE_ID, Qt.SortOrder.DescendingOrder)" in build_ui
