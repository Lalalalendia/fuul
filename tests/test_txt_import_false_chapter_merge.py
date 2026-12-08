"""Headless, executable contracts for false chapter boundaries in TXT wizard.

We execute the actual wizard methods from the source AST with small Qt table
fakes so the tests run even on CI machines without PyQt6 or a display server.
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace


SOURCE = Path(__file__).resolve().parents[1] / 'src/full_cycle_app/translation/gemini/utils/txt_importer.py'
METHODS = {
    '_show_toc_context_menu', '_store_edited_toc_titles', '_select_toc_boundary',
    '_refresh_toc_table', 'delete_selected_chapter', 'undo_last_chapter_merge',
    'generate_epub',
}


class FakeDialog:
    def accept(self):
        self.accepted = True


class FakeCell:
    def __init__(self, text):
        self._text = str(text)
        self._data = None
        self._row = -1

    def text(self):
        return self._text

    def setText(self, text):
        self._text = text

    def setData(self, role, data):
        self._data = data

    def data(self, role):
        return self._data

    def row(self):
        return self._row


class FakeTable:
    def __init__(self):
        self.rows = []
        self.selected = -1
        self.sorting = False

    def setSortingEnabled(self, enabled):
        self.sorting = enabled

    def setRowCount(self, count):
        self.rows = [[None] * 4 for _ in range(count)]
        self.selected = -1

    def rowCount(self):
        return len(self.rows)

    def setItem(self, row, column, item):
        item._row = row
        self.rows[row][column] = item

    def item(self, row, column):
        return self.rows[row][column]

    def itemAt(self, pos):
        return self.rows[pos][0] if isinstance(pos, int) and 0 <= pos < len(self.rows) else None

    def currentRow(self):
        return self.selected

    def setCurrentCell(self, row, column):
        self.selected = row

    def viewport(self):
        return self

    def mapToGlobal(self, pos):
        return pos

    def reverse_table(self):
        self.rows.reverse()
        for row, items in enumerate(self.rows):
            for item in items:
                if item is not None:
                    item._row = row


class FakeButton:
    def setEnabled(self, enabled):
        self.enabled = enabled


class FakeMenu:
    last = None

    def __init__(self, parent):
        self.actions = []
        self.__class__.last = self

    def addAction(self, text):
        action = object()
        self.actions.append((text, action))
        return action

    def addSeparator(self):
        pass

    def exec(self, pos):
        return self.actions[0][1]


class FakeEpubCreator:
    last = None

    def __init__(self, title, author):
        self.chapters = []
        self.__class__.last = self

    def add_chapter(self, filename, html, title):
        self.chapters.append((title, html))

    def create_epub(self, output_path):
        self.output_path = output_path


def load_wizard_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'), filename=str(SOURCE))
    original = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'TxtImportWizardDialog')
    body = [node for node in original.body if isinstance(node, ast.FunctionDef) and node.name in METHODS]
    assert {node.name for node in body} == METHODS
    harness = ast.ClassDef(name='WizardHarness', bases=[ast.Name(id='FakeDialog', ctx=ast.Load())],
                           keywords=[], body=body, decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[harness], type_ignores=[]))
    notifications = []
    env = {
        'FakeDialog': FakeDialog,
        'QTableWidgetItem': FakeCell,
        'SortableTableWidgetItem': FakeCell,
        'Qt': SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=99)),
        'QtWidgets': SimpleNamespace(
            QMenu=FakeMenu,
            QMessageBox=SimpleNamespace(
                information=lambda *a: notifications.append(('information', a)),
                critical=lambda *a: notifications.append(('critical', a)),
            ),
        ),
        'EpubCreator': FakeEpubCreator,
        'os': __import__('os'),
        '__name__': __name__,
    }
    exec(compile(module, str(SOURCE), 'exec'), env)
    return env['WizardHarness'], notifications


def make_wizard(tmp_path, lines, boundary_indices):
    klass, messages = load_wizard_methods()
    wizard = klass()
    wizard.toc_table = FakeTable()
    wizard.analyzer = SimpleNamespace(lines=lines, line_lengths=[len(line) + 1 for line in lines])
    wizard.structure_data = [
        {
            'line_idx': index,
            'title': lines[index],
            'char_idx': sum(len(line) + 1 for line in lines[:index]),
        }
        for index in boundary_indices
    ]
    wizard._merged_toc_markers = []
    wizard.undo_merge_button = FakeButton()
    wizard.txt_path = str(tmp_path / 'test_book.txt')
    wizard.output_dir = str(tmp_path)
    wizard.chk_force_renumber = SimpleNamespace(isChecked=lambda: False)
    wizard._refresh_toc_table()
    return wizard, messages


LINES = [
    'Глава 336. Мастер Мель',
    'Первый абзац реальной главы.',
    'Глава Ассоциации придворных магов, мастер Мель, тоже был вне себя от горя.',
    'Продолжение предыдущей главы после ложного заголовка.',
    'Глава 337. Будущий легендарный маг?!',
    'Следующая настоящая глава.',
]


def test_context_menu_excludes_false_heading_but_keeps_all_text(tmp_path):
    wizard, _ = make_wizard(tmp_path, LINES, [0, 2, 4])
    wizard._show_toc_context_menu(1)  # right-click on wrong chapter, not preselected

    assert 'Не считать отдельной главой' in FakeMenu.last.actions[0][0]
    assert [d['line_idx'] for d in wizard.structure_data] == [0, 4]
    assert wizard.undo_merge_button.enabled is True
    assert wizard.toc_table.currentRow() == 0
    assert wizard.toc_table.item(0, 1).text() == f'{sum(len(line) + 1 for line in LINES[:4]):,}'
    wizard.generate_epub()
    chapters = FakeEpubCreator.last.chapters
    assert len(chapters) == 2
    assert chapters[0][0] == 'Глава 336. Мастер Мель'
    assert '<p>Глава Ассоциации придворных магов' in chapters[0][1]
    assert 'Продолжение предыдущей главы после ложного заголовка.' in chapters[0][1]
    assert 'Глава Ассоциации' not in chapters[1][1]
    assert chapters[1][0] == 'Глава 337. Будущий легендарный маг?!'
    assert wizard.accepted is True


def test_right_click_uses_clicked_row_when_table_sorting_has_changed(tmp_path):
    wizard, _ = make_wizard(tmp_path, LINES, [0, 2, 4])
    wizard.toc_table.reverse_table()  # row 1 is still the false heading, row 0 is chapter 337
    wizard.toc_table.setCurrentCell(0, 0)
    wizard._show_toc_context_menu(1)
    assert [d['line_idx'] for d in wizard.structure_data] == [0, 4]


def test_undo_restores_boundary_and_manual_title_edit(tmp_path):
    wizard, _ = make_wizard(tmp_path, LINES, [0, 2, 4])
    wizard.toc_table.item(0, 0).setText('Глава 336 — исправленный заголовок')
    wizard.toc_table.setCurrentCell(1, 0)
    wizard.delete_selected_chapter()
    assert wizard.structure_data[0]['title'] == 'Глава 336 — исправленный заголовок'
    assert wizard.undo_merge_button.enabled is True

    wizard.undo_last_chapter_merge()
    assert [d['line_idx'] for d in wizard.structure_data] == [0, 2, 4]
    assert wizard.undo_merge_button.enabled is False
    assert wizard.toc_table.currentRow() == 1
    assert wizard.structure_data[0]['title'] == 'Глава 336 — исправленный заголовок'


def test_first_chapter_cannot_be_silently_dropped(tmp_path):
    wizard, notifications = make_wizard(tmp_path, LINES, [0, 2, 4])
    wizard.toc_table.setCurrentCell(0, 0)
    wizard.delete_selected_chapter()
    assert len(wizard.structure_data) == 3
    assert not wizard._merged_toc_markers
    assert notifications and notifications[0][0] == 'information'
    assert 'первая в файле' in notifications[0][1][2]


def test_reupload_flow_uses_same_txt_wizard():
    rulate = (SOURCE.parents[3] / 'ui/main_window/rulate.py').read_text(encoding='utf8')
    assert 'wizard = TxtImportWizardDialog(str(wizard_txt), temporary, card)' in rulate


def test_delete_chapter_button_is_restored_alongside_context_menu_merge():
    source = SOURCE.read_text(encoding='utf-8')
    assert 'btn_del = QPushButton("Удалить главу")' in source
    assert 'btn_del.clicked.connect(self.delete_selected_chapter)' in source
    assert 'tools_layout.addWidget(btn_del)' in source
    assert 'menu.addAction("Не считать отдельной главой (объединить с предыдущей)")' in source
    assert 'btn_del = QPushButton("Не считать отдельной главой")' not in source
