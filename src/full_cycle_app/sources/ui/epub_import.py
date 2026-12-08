from __future__ import annotations

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableView,
    QVBoxLayout,
)

from full_cycle_app.sources.importers.files import EpubChapterCandidate


class _EpubChapterSelectionModel(QAbstractTableModel):
    HEADERS = ["Выбрать", "#", "Глава", "Файл"]

    def __init__(self, chapters: list[EpubChapterCandidate], parent=None):
        super().__init__(parent)
        self._chapters = list(chapters)
        self._checked = {item.internal_path for item in self._chapters}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._chapters)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def flags(self, index: QModelIndex):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.isValid() and index.column() == 0:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._chapters)):
            return None
        item = self._chapters[index.row()]
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            return Qt.CheckState.Checked if item.internal_path in self._checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 1:
                return str(index.row() + 1)
            if index.column() == 2:
                return item.title
            if index.column() == 3:
                return item.internal_path
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() in (0, 1):
            return Qt.AlignmentFlag.AlignCenter
        return None

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.column() != 0 or role != Qt.ItemDataRole.CheckStateRole:
            return False
        path = self._chapters[index.row()].internal_path
        if value == Qt.CheckState.Checked:
            self._checked.add(path)
        else:
            self._checked.discard(path)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        return True

    def set_all(self, checked: bool) -> None:
        self.beginResetModel()
        self._checked = {item.internal_path for item in self._chapters} if checked else set()
        self.endResetModel()

    def selected_paths(self) -> list[str]:
        return [item.internal_path for item in self._chapters if item.internal_path in self._checked]


class EpubChapterImportDialog(QDialog):
    """Compact descendant of old Gemini's EpubHtmlSelectorDialog selection flow."""

    def __init__(self, *, epub_name: str, chapters: list[EpubChapterCandidate], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Выберите главы из '{epub_name}'")
        self.resize(900, 650)
        self._model = _EpubChapterSelectionModel(chapters, self)

        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "Порядок глав определён старым Gemini-алгоритмом: EPUB spine, затем естественная сортировка остальных HTML/XHTML.\n"
            "Снимите галки с файлов, которые не нужно загружать в источник."
        ))

        self.table = QTableView()
        self.table.setModel(self._model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        header.resizeSection(0, 70)
        header.resizeSection(1, 60)
        header.resizeSection(2, 420)
        self.table.clicked.connect(self._toggle_noncheck)
        self._model.dataChanged.connect(lambda *_: self._update_count())
        root.addWidget(self.table, 1)

        actions = QHBoxLayout()
        all_button = QPushButton("Выбрать все")
        none_button = QPushButton("Снять все")
        all_button.clicked.connect(lambda: self._set_all(True))
        none_button.clicked.connect(lambda: self._set_all(False))
        actions.addWidget(all_button)
        actions.addWidget(none_button)
        actions.addStretch(1)
        self.count_label = QLabel()
        actions.addWidget(self.count_label)
        root.addLayout(actions)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Загрузить выбранные")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._update_count()

    def _toggle_noncheck(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() == 0:
            return
        check_index = self._model.index(index.row(), 0)
        current = self._model.data(check_index, Qt.ItemDataRole.CheckStateRole)
        self._model.setData(
            check_index,
            Qt.CheckState.Unchecked if current == Qt.CheckState.Checked else Qt.CheckState.Checked,
            Qt.ItemDataRole.CheckStateRole,
        )
        self._update_count()

    def _set_all(self, checked: bool) -> None:
        self._model.set_all(checked)
        self._update_count()

    def _update_count(self) -> None:
        self.count_label.setText(f"Выбрано: {len(self._model.selected_paths())} из {self._model.rowCount()}")

    def selected_paths(self) -> list[str]:
        return self._model.selected_paths()

    def accept(self) -> None:
        if not self.selected_paths():
            return
        super().accept()
