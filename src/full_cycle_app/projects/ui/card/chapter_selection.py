from __future__ import annotations

from .view_helpers import _status_brush_for


from PyQt6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QFont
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
from full_cycle_app.publishing.continuity import analyze_publish_selection, format_publish_gap_summary
from full_cycle_app.sources.chapter_titles import editor_chapter_title
from full_cycle_app.translation.selection import format_chapter_ranges

class _ChapterActionSelectionModel(QAbstractTableModel):
    # Унифицированный explicit picker для ручного перевода и выкладки.
    TRANSLATE_HEADERS = ["Выбрать", "#", "Глава", "Ссылка", "Источник", "Перевод", "Выкладка"]
    PUBLISH_HEADERS = ["Выбрать", "#", "Глава", "Источник", "Перевод", "Статус", "Выкладка", "Платно", "Отложка"]

    def __init__(
        self,
        entries: list[dict],
        checked_indexes: list[int] | None = None,
        *,
        action: str = "translate",
        default_subscription: bool = True,
        default_delayed: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self._entries = [dict(entry) for entry in entries]
        self._checked = {int(value) for value in (checked_indexes or []) if int(value or 0) > 0}
        self._action = str(action or "translate")
        chapter_indexes = {
            int(entry.get("chapter_index") or 0)
            for entry in self._entries
            if int(entry.get("chapter_index") or 0) > 0
        }
        self._paid = set(chapter_indexes) if bool(default_subscription) else set()
        self._delayed = set(chapter_indexes) if bool(default_delayed) else set()

    @property
    def _headers(self) -> list[str]:
        # Возвращает отдельные схемы колонок для перевода и выкладки.
        return self.PUBLISH_HEADERS if self._action == "publish" else self.TRANSLATE_HEADERS

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self._headers):
            return self._headers[section]
        return None

    @staticmethod
    def _source_text(entry: dict) -> str:
        if str(entry.get("edited_at") or "").strip():
            return "Отредактирована"
        return {"saved": "Собрана", "error": "Ошибка"}.get(str(entry.get("parse_status") or "").strip(), "Не собрана")

    @staticmethod
    def _translation_text(entry: dict) -> str:
        status = str(entry.get("translation_status") or "").strip()
        quality = str(entry.get("translation_quality_status") or "").strip()
        if status == "edited":
            return "Отредактирована"
        if status == "stale":
            return "Устарела"
        if status == "failed":
            return "Ошибка"
        if status == "translated":
            if quality == "accepted":
                return "Готова"
            if quality in {"rejected", "error"}:
                return "QC ошибка"
            return "Переведена" if not quality else "Требует проверки"
        return "—"

    @staticmethod
    def _editor_status_text(entry: dict) -> str:
        # Повторяет человекочитаемые статусы редактора перевода для publish picker.
        status = str(entry.get("translation_status") or "translated").strip()
        return {
            "translated": "Переведена",
            "edited": "Отредактирована",
            "stale": "Устарела",
            "failed": "Ошибка",
        }.get(status, status or "—")

    @staticmethod
    def _translated_title(entry: dict) -> str:
        # Показывает русское название из перевода тем же helper-ом, что используется редактором.
        return editor_chapter_title(
            int(entry.get("chapter_index") or 0),
            str(entry.get("chapter_title") or ""),
            str(entry.get("translated_html_head") or ""),
        )

    @staticmethod
    def _publish_text(entry: dict) -> str:
        return {
            "publishing": "В работе",
            "published": "Выложена",
            "failed": "Ошибка",
            "stopped": "Остановлена",
        }.get(str(entry.get("publish_status") or "").strip(), "—")

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        # Отдаёт данные picker-а с отдельной URL-колонкой только в режиме перевода.
        if not index.isValid() or not 0 <= index.row() < len(self._entries):
            return None
        entry = self._entries[index.row()]
        chapter_index = int(entry.get("chapter_index") or 0)
        column = index.column()
        is_publish = self._action == "publish"
        source_column = 3 if is_publish else 4
        translation_column = 4 if is_publish else 5
        status_column = 5 if is_publish else -1
        publish_column = 6 if is_publish else 6
        link_column = -1 if is_publish else 3
        if role == Qt.ItemDataRole.CheckStateRole and column == 0:
            return Qt.CheckState.Checked if chapter_index in self._checked else Qt.CheckState.Unchecked
        if is_publish and role == Qt.ItemDataRole.CheckStateRole and column == 7:
            return Qt.CheckState.Checked if chapter_index in self._paid else Qt.CheckState.Unchecked
        if is_publish and role == Qt.ItemDataRole.CheckStateRole and column == 8:
            return Qt.CheckState.Checked if chapter_index in self._delayed else Qt.CheckState.Unchecked
        if is_publish and role == Qt.ItemDataRole.TextAlignmentRole and column in (7, 8):
            return int(Qt.AlignmentFlag.AlignCenter)
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 1:
                return str(chapter_index)
            if column == 2:
                return str(entry.get("chapter_title") or "")
            if column == link_column:
                return str(entry.get("chapter_url") or "").strip() or "—"
            if column == source_column:
                return self._source_text(entry)
            if column == translation_column:
                return self._translated_title(entry) if is_publish else self._translation_text(entry)
            if column == status_column:
                return self._editor_status_text(entry)
            if column == publish_column:
                return self._publish_text(entry)
        if role == Qt.ItemDataRole.ForegroundRole:
            if column == link_column and str(entry.get("chapter_url") or "").strip():
                return _status_brush_for("link")
            if column == source_column:
                status = str(entry.get("parse_status") or "").strip()
                return _status_brush_for("ok" if status == "saved" else "error" if status == "error" else "warn")
            if column == translation_column and not is_publish:
                status = str(entry.get("translation_status") or "").strip()
                quality = str(entry.get("translation_quality_status") or "").strip()
                if status == "failed" or quality in {"rejected", "error"}:
                    return _status_brush_for("error")
                if status == "stale" or (status == "translated" and quality and quality != "accepted"):
                    return _status_brush_for("warn")
                if status in {"translated", "edited"}:
                    return _status_brush_for("ok")
            if column == status_column:
                status = str(entry.get("translation_status") or "").strip()
                if status == "failed":
                    return _status_brush_for("error")
                if status == "stale":
                    return _status_brush_for("warn")
                if status in {"translated", "edited"}:
                    return _status_brush_for("ok")
            if column == publish_column:
                status = str(entry.get("publish_status") or "").strip()
                return _status_brush_for("ok" if status == "published" else "error" if status == "failed" else "warn" if status in {"publishing", "stopped"} else "neutral")
        if role == Qt.ItemDataRole.FontRole and column == link_column and str(entry.get("chapter_url") or "").strip():
            font = QFont()
            font.setUnderline(True)
            return font
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == link_column:
                url = str(entry.get("chapter_url") or "").strip()
                return f"{url}\n\nДвойной клик — открыть главу" if url else "У этой главы URL не сохранён"
            if column == source_column and entry.get("parse_error"):
                return str(entry.get("parse_error") or "")
            if column == status_column and entry.get("translation_error"):
                return str(entry.get("translation_error") or "")
            if not is_publish and column == translation_column and entry.get("translation_error"):
                return str(entry.get("translation_error") or "")
            if column == publish_column and entry.get("publish_error"):
                return str(entry.get("publish_error") or "")
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0 or (self._action == "publish" and index.column() in (7, 8)):
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid():
            return False
        chapter_index = int(self._entries[index.row()].get("chapter_index") or 0)
        if chapter_index <= 0:
            return False
        checked = value == Qt.CheckState.Checked.value or value == Qt.CheckState.Checked
        column = index.column()
        if column == 0:
            target = self._checked
        elif self._action == "publish" and column == 7:
            target = self._paid
        elif self._action == "publish" and column == 8:
            target = self._delayed
        else:
            return False
        if checked:
            target.add(chapter_index)
        else:
            target.discard(chapter_index)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        return True

    def selected_indexes(self) -> list[int]:
        return sorted(self._checked)

    def selected_publish_options(self) -> list[dict]:
        if self._action != "publish":
            return []
        return [
            {
                "chapter_index": chapter_index,
                "subscription": chapter_index in self._paid,
                "delayed": chapter_index in self._delayed,
            }
            for chapter_index in self.selected_indexes()
        ]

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


class ChapterActionSelectionDialog(QDialog):
    # Такой же explicit checkbox/range UX, как у glossary picker, но со статусами pipeline.
    url_activated = pyqtSignal(str)

    def __init__(
        self,
        entries: list[dict],
        *,
        action: str,
        initial_indexes: list[int] | None = None,
        missing_indexes: list[int] | None = None,
        default_subscription: bool = True,
        default_delayed: bool = True,
        continuity_entries: list[dict] | None = None,
        parent=None,
    ):
        # Показывает selectable главы выбранного действия и отдельный summary пропусков translation source.
        super().__init__(parent)
        self._entries = [dict(entry) for entry in entries]
        self._action = str(action or "translate")
        self._continuity_entries = [dict(entry) for entry in (continuity_entries or [])]
        self._missing_indexes = sorted({int(value) for value in (missing_indexes or []) if int(value or 0) > 0})
        available = [int(entry.get("chapter_index") or 0) for entry in self._entries if int(entry.get("chapter_index") or 0) > 0]
        allowed = set(available)
        checked = [int(value) for value in (initial_indexes or []) if int(value or 0) in allowed]
        if not checked:
            checked = list(available)
        is_publish = self._action == "publish"
        self._model = _ChapterActionSelectionModel(
            self._entries,
            checked,
            action=self._action,
            default_subscription=default_subscription,
            default_delayed=default_delayed,
            parent=self,
        )
        self.setWindowTitle("Главы для выкладки" if is_publish else "Главы для перевода")
        self.resize(940 if is_publish else 1240, 660)

        root = QVBoxLayout(self)
        if is_publish:
            hint_text = "Выберите готовые переводы для Rulate. Галочки «Платно» и «Отложка» задаются отдельно для каждой главы."
        else:
            gap_text = format_chapter_ranges(self._missing_indexes)
            hint_text = f"Показаны только уже собранные source-главы. Пропуски: {gap_text}." if gap_text else "Показаны только уже собранные source-главы. Пропусков нет."
        hint = QLabel(hint_text)
        hint.setWordWrap(True)
        root.addWidget(hint)

        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("Диапазон:"))
        self.start_spin = QSpinBox()
        self.end_spin = QSpinBox()
        minimum, maximum = (min(available), max(available)) if available else (1, 1)
        for spin in (self.start_spin, self.end_spin):
            spin.setRange(minimum, maximum)
        self.start_spin.setValue(minimum)
        self.end_spin.setValue(maximum)
        range_row.addWidget(QLabel("с #"))
        range_row.addWidget(self.start_spin)
        range_row.addWidget(QLabel("по #"))
        range_row.addWidget(self.end_spin)
        select_range = QPushButton("Выбрать диапазон")
        select_all = QPushButton("Выбрать все")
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
        if is_publish:
            for column in (3, 5, 6, 7, 8):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            for column in (4, 5, 6):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.clicked.connect(self._toggle_row_from_noncheck_column)
        self.table.doubleClicked.connect(self._open_chapter_url)
        self._model.dataChanged.connect(lambda *_: self._update_count())
        root.addWidget(self.table, 1)

        self.count_label = QLabel()
        root.addWidget(self.count_label)
        self._update_count()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Выложить выбранные" if is_publish else "Перевести выбранные")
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
        # Клик по URL только выделяет строку; он не должен незаметно менять галочку главы.
        if not index.isValid():
            return
        if self._action == "publish" and index.column() in (7, 8):
            # Checkable delegate сам переключает состояние; повторный toggle здесь вернул бы галочку назад.
            return
        if index.column() == 0 or (self._action == "translate" and index.column() == 3):
            return
        check_index = self._model.index(index.row(), 0)
        current = self._model.data(check_index, Qt.ItemDataRole.CheckStateRole)
        next_state = Qt.CheckState.Unchecked if current == Qt.CheckState.Checked else Qt.CheckState.Checked
        self._model.setData(check_index, next_state, Qt.ItemDataRole.CheckStateRole)

    def _open_chapter_url(self, index: QModelIndex) -> None:
        # Двойной клик по URL передаёт прямую ссылку владельцу карточки для открытия в аккаунтном Chrome.
        if self._action != "translate" or not index.isValid() or index.column() != 3:
            return
        row = int(index.row())
        if not 0 <= row < len(self._entries):
            return
        url = str(self._entries[row].get("chapter_url") or "").strip()
        if url:
            self.url_activated.emit(url)

    def _update_count(self) -> None:
        self.count_label.setText(f"Выбрано глав: {len(self._model.selected_indexes())} из {len(self._entries)}")

    def selected_chapter_indexes(self) -> list[int]:
        return self._model.selected_indexes()

    def selected_publish_options(self) -> list[dict]:
        return self._model.selected_publish_options()

    def accept(self) -> None:
        # Перед закрытием picker-а требует явное подтверждение, если текущая выкладка перескакивает через TOC-элемент.
        chapter_indexes = self.selected_chapter_indexes()
        if not chapter_indexes:
            QMessageBox.information(self, "Выкладка" if self._action == "publish" else "Перевод", "Выберите хотя бы одну главу")
            return
        if self._action == "publish" and self._continuity_entries:
            continuity = analyze_publish_selection(self._continuity_entries, chapter_indexes)
            if continuity.get("broken"):
                warning = QMessageBox(self)
                warning.setIcon(QMessageBox.Icon.Warning)
                warning.setWindowTitle("Непрерывность выкладки")
                warning.setText("Непрерывность нарушена.")
                warning.setInformativeText(f"{format_publish_gap_summary(continuity)}\n\nВсё равно выложить?")
                back_button = warning.addButton("Вернуться к выбору", QMessageBox.ButtonRole.RejectRole)
                publish_button = warning.addButton("Всё равно выложить", QMessageBox.ButtonRole.AcceptRole)
                warning.setDefaultButton(back_button)
                warning.exec()
                if warning.clickedButton() is not publish_button:
                    return
        super().accept()


__all__ = [name for name in globals() if not name.startswith('__')]
