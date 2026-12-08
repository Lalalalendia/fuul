from pathlib import Path


PROJECT_GLOSSARY = Path("src/full_cycle_app/translation/ui/glossary.py")


def test_glossary_page_is_sorted_by_click_with_original_ascending_by_default() -> None:
    # Защищает глобальную сортировку glossary до пагинации и default original A-Z indicator.
    source = PROJECT_GLOSSARY.read_text(encoding="utf-8")
    assert "self._sort_column = 0" in source
    assert "self._sort_order = Qt.SortOrder.AscendingOrder" in source
    assert "header.sectionClicked.connect(self._sort_by_column)" in source
    assert "header.setSortIndicator(self._sort_column, self._sort_order)" in source
    assert "ordered = self._ordered_glossary_indices()" in source
    assert "row_indices = ordered[start:start + self.items_per_page]" in source


def test_sorted_glossary_rows_keep_real_indexes_for_edit_and_delete() -> None:
    # Защищает visual-only sort: редактирование/удаление после сортировки адресует исходную запись, а не номер строки страницы.
    source = PROJECT_GLOSSARY.read_text(encoding="utf-8")
    assert "self._row_indices: list[int] = []" in source
    assert "self._row_indices[index.row()]" in source
    assert "Qt.ItemDataRole.UserRole" in source
    remove_block = source.split("def _remove_selected_rows", 1)[1].split("def _request_save", 1)[0]
    assert "real_index = self._page_model.data(model_index, Qt.ItemDataRole.UserRole)" in remove_block
    assert "start + row" not in remove_block


def test_glossary_manager_builds_filter_model_before_connecting_search_and_sorts_by_default() -> None:
    # Защищает crash из лога: _filter_model должен существовать до textChanged.connect и manager сортируется по original A-Z.
    source = PROJECT_GLOSSARY.read_text(encoding="utf-8")
    manager = source.split("class GlossaryManagerDialog", 1)[1].split("class ProjectGlossaryWidget", 1)[0]
    create_pos = manager.index("self._filter_model = _GlossaryFilterProxyModel(self)")
    connect_pos = manager.index("self.search_edit.textChanged.connect(self._filter_model.setFilterFixedString)")
    assert create_pos < connect_pos
    assert "self.table.setSortingEnabled(True)" in manager
    assert "self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)" in manager


def test_glossary_file_import_auto_saves_into_project() -> None:
    source = PROJECT_GLOSSARY.read_text(encoding="utf-8")
    method = source.split("def _import_file", 1)[1].split("def _export_file", 1)[0]
    merge_pos = method.index("_merge_glossaries")
    save_pos = method.index("self._request_save()")
    assert save_pos > merge_pos
    assert "Импортировано и сохранено в проект" in method
