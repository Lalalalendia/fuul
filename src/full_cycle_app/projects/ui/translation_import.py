"""Interactive preview and conflict decisions for existing translated chapters."""
from __future__ import annotations

from hashlib import sha256

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class TranslationImportPreviewDialog(QDialog):
    """Review parsed boundaries, map chapter numbers and choose a destination."""

    def __init__(self, *, candidates: list[dict], sources: list[dict], default_source_id: int = 0, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Загрузить перевод — разметка и сопоставление глав')
        self.resize(1100, 720)
        self._candidates = [dict(row) for row in candidates]
        self._source_by_id = {int(source['source_id']): dict(source) for source in sources}
        self._updating = False
        self._selected: list[dict] = []
        root = QVBoxLayout(self)
        hint = QLabel(
            'Проверьте границы и нумерацию. Галочка означает импорт главы. '
            'Номер и заголовок можно изменить двойным щелчком. '
            'Существующие переводы будут разобраны отдельно перед записью.'
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        destination_row = QHBoxLayout()
        destination_row.addWidget(QLabel('Куда записать переводы:'))
        self.source_combo = QComboBox()
        for source in sources:
            self.source_combo.addItem(str(source['label']), int(source['source_id']))
        preferred = self.source_combo.findData(int(default_source_id))
        self.source_combo.setCurrentIndex(preferred if preferred >= 0 else 0)
        destination_row.addWidget(self.source_combo, 1)
        root.addLayout(destination_row)
        root.addWidget(QLabel('«Отдельный источник переводов» подходит, если исходные китайские главы ещё не добавлены.'))
        self.table = QTableWidget(len(self._candidates), 6)
        self.table.setHorizontalHeaderLabels(['Импорт', '№ главы', 'Название в файле', 'Символов', 'Состояние', 'Файл'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(5, 165)
        for row_index, chapter in enumerate(self._candidates):
            selected = QTableWidgetItem('')
            selected.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            selected.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(row_index, 0, selected)
            self.table.setItem(row_index, 1, QTableWidgetItem(str(int(chapter.get('chapter_index') or row_index + 1))))
            self.table.setItem(row_index, 2, QTableWidgetItem(str(chapter.get('chapter_title') or '')))
            self._readonly(row_index, 3, str(int(chapter.get('chars') or 0)))
            self._readonly(row_index, 4, '')
            self._readonly(row_index, 5, str(chapter.get('origin') or ''))
        root.addWidget(self.table, 3)
        actions = QHBoxLayout()
        all_button = QPushButton('Выбрать все')
        none_button = QPushButton('Снять все')
        all_button.clicked.connect(lambda: self._select_all(True))
        none_button.clicked.connect(lambda: self._select_all(False))
        actions.addWidget(all_button)
        actions.addWidget(none_button)
        actions.addStretch(1)
        actions.addWidget(QLabel('Перенумеровать последовательно с №'))
        self.first_number = QSpinBox()
        self.first_number.setRange(1, 999999)
        self.first_number.setValue(int(self._candidates[0].get('chapter_index') or 1) if self._candidates else 1)
        actions.addWidget(self.first_number)
        renumber_button = QPushButton('Применить')
        renumber_button.clicked.connect(self._renumber)
        actions.addWidget(renumber_button)
        root.addLayout(actions)
        root.addWidget(QLabel('Предпросмотр текста выбранной главы:'))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        root.addWidget(self.preview, 1)
        self.status = QLabel()
        root.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Продолжить импорт')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.source_combo.currentIndexChanged.connect(self._update_destinations)
        self.table.itemChanged.connect(lambda _item: self._update_destinations())
        self.table.itemSelectionChanged.connect(self._show_preview)
        if self._candidates:
            self.table.selectRow(0)
        self._update_destinations()

    def _readonly(self, row: int, column: int, value: str) -> None:
        item = QTableWidgetItem(value)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table.setItem(row, column, item)

    def _select_all(self, selected: bool) -> None:
        self._updating = True
        try:
            for row in range(self.table.rowCount()):
                self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
        finally:
            self._updating = False
        self._update_destinations()

    def _renumber(self) -> None:
        first = int(self.first_number.value())
        self._updating = True
        try:
            for row in range(self.table.rowCount()):
                self.table.item(row, 1).setText(str(first + row))
        finally:
            self._updating = False
        self._update_destinations()

    @property
    def selected_source_id(self) -> int:
        return int(self.source_combo.currentData() or 0)

    def _chapter_number(self, row: int) -> int:
        raw = self.table.item(row, 1).text().strip()
        try:
            value = int(raw)
        except ValueError:
            return 0
        return value if 1 <= value <= 999999 else 0

    def _chapter_info(self, chapter_index: int) -> tuple[str, str]:
        source = self._source_by_id.get(self.selected_source_id) or {}
        allowed = source.get('allowed_indexes')
        if allowed is not None and chapter_index not in allowed:
            return 'Нет в оглавлении источника', 'missing'
        state = (source.get('states') or {}).get(chapter_index) or {}
        if str(state.get('publish_status') or '') in {'published', 'publishing'}:
            return 'Уже опубликована / публикуется', 'published'
        if int(state.get('translated_text_len') or 0) > 0:
            return 'Есть локальный перевод — конфликт', 'conflict'
        return 'Можно импортировать', 'ready'

    def _update_destinations(self) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            chosen = set()
            conflicts = 0
            bad = 0
            count = 0
            for row in range(self.table.rowCount()):
                chapter_index = self._chapter_number(row)
                checked = self.table.item(row, 0).checkState() == Qt.CheckState.Checked
                if chapter_index <= 0:
                    label, kind = 'Неверный номер', 'bad'
                else:
                    label, kind = self._chapter_info(chapter_index)
                if checked:
                    count += 1
                    if chapter_index in chosen:
                        label, kind = 'Дублирующийся номер', 'bad'
                    chosen.add(chapter_index)
                    if kind in {'bad', 'missing', 'published'}:
                        bad += 1
                    elif kind == 'conflict':
                        conflicts += 1
                self.table.item(row, 4).setText(label)
            self.status.setText(f'Выбрано: {count} · конфликтов: {conflicts} · требуют исправления: {bad}')
        finally:
            self._updating = False

    def _show_preview(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._candidates):
            return
        chapter = self._candidates[row]
        text = str(chapter.get('translated_text') or '')
        self.preview.setPlainText(text[:6000] + ('\n\n…' if len(text) > 6000 else ''))

    def accept(self) -> None:
        selected: list[dict] = []
        indexes: set[int] = set()
        errors: list[str] = []
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            chapter_index = self._chapter_number(row)
            if chapter_index <= 0:
                errors.append(f'Строка {row + 1}: неверный номер главы')
                continue
            if chapter_index in indexes:
                errors.append(f'Глава #{chapter_index} назначена нескольким строкам')
                continue
            indexes.add(chapter_index)
            label, kind = self._chapter_info(chapter_index)
            if kind in {'missing', 'published'}:
                errors.append(f'Глава #{chapter_index}: {label}')
                continue
            title = self.table.item(row, 2).text().strip()
            item = dict(self._candidates[row])
            item['chapter_index'] = chapter_index
            item['chapter_title'] = title or f'Глава {chapter_index}'
            selected.append(item)
        if not selected and not errors:
            errors.append('Не выбрана ни одна глава')
        if errors:
            QMessageBox.warning(self, 'Проверьте разметку', '\n'.join(errors[:12]))
            return
        self._selected = selected
        super().accept()

    def selected_chapters(self) -> list[dict]:
        return [dict(item) for item in self._selected]


class TranslationImportConflictsDialog(QDialog):
    """Choose skip/replace per existing translation, with side-by-side comparison."""

    def __init__(self, conflicts: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle('Конфликты переводов — выберите действие')
        self.resize(1100, 730)
        self._conflicts = [dict(row) for row in conflicts]
        root = QVBoxLayout(self)
        explanation = QLabel(
            'Локальные переводы по умолчанию сохраняются. Выберите «Заменить» только там, '
            'где новая версия должна стать основной. Опубликованные главы заменять нельзя.'
        )
        explanation.setWordWrap(True)
        root.addWidget(explanation)
        self.table = QTableWidget(len(conflicts), 4)
        self.table.setHorizontalHeaderLabels(['№ главы', 'Локально (симв.)', 'В файле (симв.)', 'Решение'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._decisions: list[QComboBox] = []
        for row, conflict in enumerate(self._conflicts):
            old = str(conflict.get('old_text') or '')
            new = str(conflict.get('translated_text') or '')
            for column, value in enumerate((str(conflict.get('chapter_index')), str(len(old)), str(len(new)))):
                item = QTableWidgetItem(value)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(row, column, item)
            combo = QComboBox()
            combo.addItem('Оставить локальный (пропустить)', 'skip')
            combo.addItem('Заменить перевод', 'replace')
            self.table.setCellWidget(row, 3, combo)
            self._decisions.append(combo)
        root.addWidget(self.table, 2)
        bulk = QHBoxLayout()
        skip_all = QPushButton('Пропустить все конфликты')
        replace_all = QPushButton('Заменить все')
        skip_all.clicked.connect(lambda: self._set_all('skip'))
        replace_all.clicked.connect(lambda: self._set_all('replace'))
        bulk.addWidget(skip_all)
        bulk.addWidget(replace_all)
        bulk.addStretch(1)
        root.addLayout(bulk)
        compare = QHBoxLayout()
        before = QVBoxLayout()
        before.addWidget(QLabel('Существующий локальный перевод:'))
        self.before = QPlainTextEdit()
        self.before.setReadOnly(True)
        before.addWidget(self.before)
        after = QVBoxLayout()
        after.addWidget(QLabel('Импортируемый перевод:'))
        self.after = QPlainTextEdit()
        self.after.setReadOnly(True)
        after.addWidget(self.after)
        compare.addLayout(before, 1)
        compare.addLayout(after, 1)
        root.addLayout(compare, 2)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Подтвердить решения')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.table.itemSelectionChanged.connect(self._show_comparison)
        if self._conflicts:
            self.table.selectRow(0)
        self._show_comparison()

    def _set_all(self, action: str) -> None:
        for combo in self._decisions:
            idx = combo.findData(action)
            combo.setCurrentIndex(idx)

    def _show_comparison(self) -> None:
        row = self.table.currentRow()
        if not 0 <= row < len(self._conflicts):
            return
        old = str(self._conflicts[row].get('old_text') or '')
        new = str(self._conflicts[row].get('translated_text') or '')
        self.before.setPlainText(old[:20000] + ('\n…' if len(old) > 20000 else ''))
        self.after.setPlainText(new[:20000] + ('\n…' if len(new) > 20000 else ''))

    def decisions(self) -> dict[int, dict[str, str]]:
        result: dict[int, dict[str, str]] = {}
        for conflict, combo in zip(self._conflicts, self._decisions):
            index = int(conflict['chapter_index'])
            result[index] = {
                'on_conflict': str(combo.currentData() or 'skip'),
                'expected_translation_hash': sha256(str(conflict.get('old_text') or '').encode('utf-8')).hexdigest(),
            }
        return result
