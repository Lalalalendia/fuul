from __future__ import annotations

import json
from PyQt6.QtCore import QAbstractTableModel, QMimeData, QModelIndex, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import QApplication, QStyle
from full_cycle_app.sources.chapter_titles import (
    classify_chapter_title_pair,
    editor_chapter_title,
    extract_chapter_number_smart,
    extract_translated_title_from_html,
    format_chapter_title_tooltip,
)
from full_cycle_app.sources.parsers.site_profiles import ChapterTitleRules

class _TranslatedChaptersModel(QAbstractTableModel):
    reorder_requested = pyqtSignal(object)
    MIME_TYPE = "application/x-fullcycle-source-chapter-ids"
    HEADERS = ["№", "Название", "Тип", "", "QC"]
    STATUS_TEXT = {
        "missing": "Нет перевода",
        "translated": "Переведена",
        "edited": "Отредактирована",
        "stale": "Устарела",
        "failed": "Ошибка",
    }
    STATUS_COLORS = {
        "missing": QColor(255, 175, 175),
        "translated": QColor(205, 255, 205),
        "edited": QColor(255, 242, 170),
        "stale": QColor(255, 220, 180),
        "failed": QColor(255, 190, 190),
    }
    STATUS_ICONS = {
        "missing": QStyle.StandardPixmap.SP_MessageBoxCritical,
        "translated": QStyle.StandardPixmap.SP_DialogApplyButton,
        "edited": QStyle.StandardPixmap.SP_DialogSaveButton,
        "stale": QStyle.StandardPixmap.SP_BrowserReload,
        "failed": QStyle.StandardPixmap.SP_DialogCancelButton,
    }
    QC_COLORS = {
        "ok": QColor(205, 255, 205),
        "warn": QColor(255, 242, 170),
        "error": QColor(255, 190, 190),
    }

    def __init__(self, parent=None):
        # Инициализирует lightweight model и кэш классификации особых названий глав.
        super().__init__(parent)
        self._chapters: list[dict] = []
        self._row_by_chapter: dict[int, int] = {}
        self._title_rules = ChapterTitleRules().normalized()
        self._title_classification_cache: dict[int, dict] = {}
        self._status_icon_cache: dict[str, object] = {}

    def set_title_rules(self, rules: ChapterTitleRules) -> None:
        # Обновляет глобальные правила title detector и инвалидирует рассчитанные типы строк.
        self._title_rules = rules.normalized()
        self._title_classification_cache.clear()
        if self._chapters:
            self.dataChanged.emit(self.index(0, 2), self.index(len(self._chapters) - 1, 2), [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole])

    def set_chapters(self, chapters: list[dict]) -> None:
        # Заменяет chapter metadata и сбрасывает row/type caches для нового snapshot книги.
        self.beginResetModel()
        self._chapters = list(chapters)
        self._row_by_chapter = {
            int(chapter.get("chapter_index") or 0): row
            for row, chapter in enumerate(self._chapters)
            if int(chapter.get("chapter_index") or 0) > 0
        }
        self._title_classification_cache.clear()
        self.endResetModel()

    def flags(self, index):
        # Разрешает internal row drag/drop без редактирования ячеек.
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled

    def supportedDropActions(self):
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return [self.MIME_TYPE]

    def mimeData(self, indexes):
        # Кодирует DB row identity, а не chapter_index, потому что именно index меняется при перестановке.
        mime = QMimeData()
        rows = sorted({index.row() for index in indexes if index.isValid()})
        chapter_ids = [
            int(self._chapters[row].get("id") or 0)
            for row in rows
            if 0 <= row < len(self._chapters) and int(self._chapters[row].get("id") or 0) > 0
        ]
        mime.setData(self.MIME_TYPE, json.dumps(chapter_ids).encode("utf-8"))
        return mime

    def dropMimeData(self, data, action, row, column, parent):
        # Вычисляет новый видимый порядок и передаёт persistence владельцу; model reload выполняется после commit.
        if action == Qt.DropAction.IgnoreAction:
            return True
        if action != Qt.DropAction.MoveAction or not data.hasFormat(self.MIME_TYPE):
            return False
        try:
            dragged_ids = [int(value) for value in json.loads(bytes(data.data(self.MIME_TYPE)).decode("utf-8"))]
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
        dragged_ids = [value for value in dragged_ids if value > 0]
        if not dragged_ids or len(dragged_ids) != len(set(dragged_ids)):
            return False
        current_ids = [int(chapter.get("id") or 0) for chapter in self._chapters]
        if not set(dragged_ids).issubset(set(current_ids)):
            return False
        target_row = int(row) if int(row) >= 0 else (parent.row() if parent.isValid() else len(current_ids))
        source_rows = [position for position, value in enumerate(current_ids) if value in set(dragged_ids)]
        remaining = [value for value in current_ids if value not in set(dragged_ids)]
        removed_before = sum(1 for position in source_rows if position < target_row)
        insert_at = max(0, min(target_row - removed_before, len(remaining)))
        ordered = remaining[:insert_at] + dragged_ids + remaining[insert_at:]
        if ordered == current_ids:
            return True
        QTimer.singleShot(0, lambda values=list(ordered): self.reorder_requested.emit(values))
        return True

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._chapters)

    def columnCount(self, parent=QModelIndex()) -> int:
        # Возвращает число видимых колонок редактора с отдельным типом особой главы.
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def _status_icon(self, status: str):
        # Возвращает компактную platform-native иконку статуса и кэширует её для Qt data-role запросов.
        cached = self._status_icon_cache.get(status)
        if cached is not None:
            return cached
        app = QApplication.instance()
        if app is None:
            return None
        pixmap = self.STATUS_ICONS.get(status, QStyle.StandardPixmap.SP_MessageBoxInformation)
        icon = app.style().standardIcon(pixmap)
        self._status_icon_cache[status] = icon
        return icon

    @staticmethod
    def _qc(chapter: dict) -> dict:
        raw = chapter.get("translation_qc_json")
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(str(raw or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    @classmethod
    def _qc_text(cls, chapter: dict) -> str:
        qc = cls._qc(chapter)
        if not qc:
            return "—"
        issues = [item for item in (qc.get("issues") or []) if isinstance(item, dict)]
        severity = str(qc.get("severity") or "ok")
        if severity == "error":
            return f"⛔ {len(issues)}"
        if severity == "warn":
            return f"⚠ {len(issues)}"
        return "OK"

    def _title_classification(self, chapter: dict) -> dict:
        # Кэширует source↔translated title classification для многократных Qt data-role запросов.
        chapter_index = int(chapter.get("chapter_index") or 0)
        cached = self._title_classification_cache.get(chapter_index)
        if cached is not None:
            return cached
        translated_title = extract_translated_title_from_html(
            str(chapter.get("translated_html_head") or ""),
            str(chapter.get("translated_text_head") or ""),
        )
        result = classify_chapter_title_pair(str(chapter.get("chapter_title") or ""), translated_title, self._title_rules)
        self._title_classification_cache[chapter_index] = result
        return result

    @staticmethod
    def _display_title(chapter: dict) -> str:
        # Возвращает русское нормализованное название из перевода вместо китайского source title.
        return editor_chapter_title(
            int(chapter.get("chapter_index") or 0),
            str(chapter.get("chapter_title") or ""),
            str(chapter.get("translated_html_head") or ""),
            str(chapter.get("translated_text_head") or ""),
        )

    @staticmethod
    def _translation_status(chapter: dict) -> str:
        # Пустой target — отдельное состояние TOC. Terminal failed сохраняем как более точную причину,
        # но оба состояния рисуются красным и остаются доступными для ручного заполнения.
        if int(chapter.get("translated_text_len") or 0) <= 0:
            return "failed" if str(chapter.get("translation_status") or "") == "failed" else "missing"
        return str(chapter.get("translation_status") or "translated")

    @classmethod
    def _title_tooltip(cls, chapter: dict) -> str:
        # Показывает русский display title, исходный target heading и китайский source title без потери provenance.
        display = cls._display_title(chapter)
        raw = extract_translated_title_from_html(
            str(chapter.get("translated_html_head") or ""),
            str(chapter.get("translated_text_head") or ""),
        )
        source = str(chapter.get("chapter_title") or "").strip()
        if int(chapter.get("translated_text_len") or 0) <= 0:
            lines = ["Перевод: отсутствует — откройте строку и вставьте русский текст во вкладке «Редактор»"]
        else:
            lines = [f"Перевод: {display}"]
        if raw and raw != display:
            lines.append(f"Как пришло от переводчика: {raw}")
        if source:
            lines.append(f"Оригинал: {source}")
        return "\n".join(lines)

    @staticmethod
    def _title_number_mismatch(chapter: dict) -> tuple[int, int] | None:
        # Ловит безопасный mismatch только когда и source TOC, и русский target явно содержат номер главы.
        source_num = extract_chapter_number_smart(str(chapter.get("chapter_title") or ""))
        target_title = extract_translated_title_from_html(
            str(chapter.get("translated_html_head") or ""),
            str(chapter.get("translated_text_head") or ""),
        )
        target_num = extract_chapter_number_smart(target_title)
        if source_num is None or target_num is None or source_num == target_num:
            return None
        return source_num, target_num

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        # Возвращает table data, включая тип особой главы и source↔target diagnostic tooltip.
        if not index.isValid() or not 0 <= index.row() < len(self._chapters):
            return None
        chapter = self._chapters[index.row()]
        chapter_index = int(chapter.get("chapter_index") or 0)
        status = self._translation_status(chapter)
        classification = self._title_classification(chapter) if index.column() == 2 or role == Qt.ItemDataRole.ToolTipRole else None
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return str(chapter_index)
            if index.column() == 1:
                return self._display_title(chapter)
            if index.column() == 2:
                return classification.get("display") if classification and classification.get("effective_category") != "normal" else "—"
            if index.column() == 3:
                return None
            if index.column() == 4:
                qc_text = self._qc_text(chapter)
                return "⚠ №" if self._title_number_mismatch(chapter) and qc_text in {"—", "OK"} else qc_text
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 3:
            return self._status_icon(status)
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 1:
            return self._title_tooltip(chapter)
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 3:
            return f"Статус: {self.STATUS_TEXT.get(status, status or '—')}"
        if role == Qt.ItemDataRole.AccessibleTextRole and index.column() == 3:
            return self.STATUS_TEXT.get(status, status or "—")
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 2 and classification:
            return format_chapter_title_tooltip(classification)
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 4:
            mismatch = self._title_number_mismatch(chapter)
            if mismatch:
                return f"Номер главы в переводе: {mismatch[1]}\nНомер главы в source TOC: {mismatch[0]}"
        if role == Qt.ItemDataRole.UserRole:
            return chapter_index
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() in {0, 2, 3, 4}:
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.BackgroundRole:
            # Пустой перевод всегда красный и не маскируется старым QC. Для заполненных глав QC имеет приоритет.
            if int(chapter.get("translated_text_len") or 0) <= 0:
                return QBrush(self.STATUS_COLORS[status])
            qc = self._qc(chapter)
            severity = str(qc.get("severity") or "")
            issues = [item for item in (qc.get("issues") or []) if isinstance(item, dict)]
            if severity in {"warn", "error"} or issues or self._title_number_mismatch(chapter):
                color = self.QC_COLORS["warn"]
            elif index.column() == 4 and severity == "ok":
                color = self.QC_COLORS["ok"]
            else:
                color = self.STATUS_COLORS.get(status)
            return QBrush(color) if color is not None else None
        return None

    def update_qc(self, qc_by_chapter_index: dict[int, dict]) -> None:
        # Обновляет только QC-ячейки/подсветку существующих строк без полного reset model.
        for raw_index, qc in qc_by_chapter_index.items():
            chapter_index = int(raw_index or 0)
            row = self._row_by_chapter.get(chapter_index, -1)
            if row < 0:
                continue
            self._chapters[row]["translation_qc_json"] = dict(qc) if isinstance(qc, dict) else {}
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(self.HEADERS) - 1),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
            )

    def row_for_chapter(self, chapter_index: int) -> int:
        return self._row_by_chapter.get(int(chapter_index or 0), -1)

    def chapter_id_at(self, row: int) -> int:
        if 0 <= int(row) < len(self._chapters):
            return int(self._chapters[int(row)].get("id") or 0)
        return 0

    def chapter_index_at(self, row: int) -> int:
        if 0 <= int(row) < len(self._chapters):
            return int(self._chapters[int(row)].get("chapter_index") or 0)
        return 0


__all__ = [name for name in globals() if not name.startswith('__')]
