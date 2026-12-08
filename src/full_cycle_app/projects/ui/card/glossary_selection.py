from __future__ import annotations

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableView,
    QVBoxLayout,
)

class _GlossaryChapterSelectionModel(QAbstractTableModel):
    # Отдельная модель выбора для glossary: показывает только реально собранные source-главы.
    HEADERS = ["Выбрать", "#", "Глава", "Симв."]

    def __init__(self, entries: list[dict], checked_indexes: list[int] | None = None, parent=None):
        super().__init__(parent)
        self._entries = [dict(entry) for entry in entries]
        self._checked = {int(value) for value in (checked_indexes or []) if int(value or 0) > 0}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._entries):
            return None
        entry = self._entries[index.row()]
        chapter_index = int(entry.get("chapter_index") or 0)
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            return Qt.CheckState.Checked if chapter_index in self._checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 1:
                return str(chapter_index)
            if index.column() == 2:
                return str(entry.get("chapter_title") or "")
            if index.column() == 3:
                working_len = int(entry.get("edited_text_len") or 0) if str(entry.get("edited_at") or "").strip() else int(entry.get("normalized_text_len") or entry.get("working_text_len") or entry.get("text_len") or 0)
                return str(working_len)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"Source-глава #{chapter_index}: текст собран и доступен для генерации глоссария"
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid() or index.column() != 0:
            return False
        chapter_index = int(self._entries[index.row()].get("chapter_index") or 0)
        if chapter_index <= 0:
            return False
        if value == Qt.CheckState.Checked.value or value == Qt.CheckState.Checked:
            self._checked.add(chapter_index)
        else:
            self._checked.discard(chapter_index)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        return True

    def selected_indexes(self) -> list[int]:
        return sorted(self._checked)

    def set_checked_indexes(self, indexes: list[int]) -> None:
        allowed = {int(entry.get("chapter_index") or 0) for entry in self._entries}
        self._checked = {int(value) for value in indexes if int(value or 0) in allowed}
        if self._entries:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._entries) - 1, 0), [Qt.ItemDataRole.CheckStateRole])

    def set_range(self, start: int, end: int) -> None:
        low, high = sorted((int(start), int(end)))
        self.set_checked_indexes([
            int(entry.get("chapter_index") or 0)
            for entry in self._entries
            if low <= int(entry.get("chapter_index") or 0) <= high
        ])


class GlossaryChapterSelectionDialog(QDialog):
    # Явно отделяет выбор глав для glossary от source/translation selection и не показывает несобранные главы.
    def __init__(self, entries: list[dict], *, initial_indexes: list[int] | None = None, new_only: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Главы для обновления глоссария" if new_only else "Главы для генерации глоссария")
        self.resize(820, 620)
        self._entries = [dict(entry) for entry in entries]
        available = [int(entry.get("chapter_index") or 0) for entry in self._entries if int(entry.get("chapter_index") or 0) > 0]
        checked = [int(value) for value in (initial_indexes or []) if int(value or 0) in set(available)]
        if not checked:
            checked = list(available)
        self._model = _GlossaryChapterSelectionModel(self._entries, checked, self)

        root = QVBoxLayout(self)
        hint = QLabel(
            "Выберите source-главы, по которым Gemini будет собирать глоссарий. "
            "Несобранные главы сюда не попадают."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("Диапазон:"))
        self.start_spin = QSpinBox()
        self.end_spin = QSpinBox()
        if available:
            minimum, maximum = min(available), max(available)
        else:
            minimum = maximum = 1
        for spin in (self.start_spin, self.end_spin):
            spin.setRange(minimum, maximum)
        self.start_spin.setValue(minimum)
        self.end_spin.setValue(maximum)
        range_row.addWidget(QLabel("с #"))
        range_row.addWidget(self.start_spin)
        range_row.addWidget(QLabel("по #"))
        range_row.addWidget(self.end_spin)
        select_range = QPushButton("Выбрать диапазон")
        select_all = QPushButton("Все собранные")
        clear_all = QPushButton("Снять всё")
        select_range.clicked.connect(self._select_range)
        select_all.clicked.connect(lambda: self._set_checked(available))
        clear_all.clicked.connect(lambda: self._set_checked([]))
        range_row.addWidget(select_range)
        range_row.addWidget(select_all)
        range_row.addWidget(clear_all)
        range_row.addStretch(1)
        root.addLayout(range_row)

        self.table = QTableView()
        self.table.setModel(self._model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(26)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.clicked.connect(self._toggle_row_from_noncheck_column)
        self._model.dataChanged.connect(lambda *_: self._update_count())
        root.addWidget(self.table, 1)

        self.count_label = QLabel()
        root.addWidget(self.count_label)
        self._update_count()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _set_checked(self, indexes: list[int]) -> None:
        self._model.set_checked_indexes(indexes)
        self._update_count()

    def _select_range(self) -> None:
        self._model.set_range(self.start_spin.value(), self.end_spin.value())
        self._update_count()

    def _toggle_row_from_noncheck_column(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() == 0:
            return
        check_index = self._model.index(index.row(), 0)
        current = self._model.data(check_index, Qt.ItemDataRole.CheckStateRole)
        next_state = Qt.CheckState.Unchecked if current == Qt.CheckState.Checked else Qt.CheckState.Checked
        self._model.setData(check_index, next_state, Qt.ItemDataRole.CheckStateRole)

    def _update_count(self) -> None:
        selected = self._model.selected_indexes()
        self.count_label.setText(f"Выбрано глав: {len(selected)} из {len(self._entries)}")

    def selected_chapter_indexes(self) -> list[int]:
        return self._model.selected_indexes()

    def accept(self) -> None:
        if not self.selected_chapter_indexes():
            QMessageBox.information(self, "Глоссарий", "Выберите хотя бы одну собранную главу")
            return
        super().accept()


__all__ = [name for name in globals() if not name.startswith('__')]
