from __future__ import annotations
from .view_helpers import (
    _format_number_ranges,
    _format_schedule_short,
    _status_brush_for,
)
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtGui import QFont
class _SourceTocTableModel(QAbstractTableModel):
    # Model/view TOC: хранит только исходные dict-строки и вычисляет представление лениво по запросу Qt.
    HEADERS = ["#", "Глава", "Источник", "Симв.", "Перевод", "Рус. симв.", "Выкладка", "URL"]
    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: list[dict] = []
        self._links_by_source: dict[int, list[int]] = {}
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)
    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)
    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None
    def set_entries(self, entries: list[dict], links: list[dict]) -> None:
        self.beginResetModel()
        self._entries = entries
        self._links_by_source = self._build_links(links)
        self.endResetModel()
    def update_entries(self, updates: list[dict]) -> list[int]:
        # Обновляет только затронутые source-главы и invalidates лишь их видимые строки.
        by_index = {int(row.get("chapter_index") or 0): dict(row) for row in updates if int(row.get("chapter_index") or 0) > 0}
        if not by_index:
            return []
        changed_rows: list[int] = []
        for row, entry in enumerate(self._entries):
            chapter_index = int(entry.get("chapter_index") or 0)
            patch = by_index.get(chapter_index)
            if not patch:
                continue
            entry.update(patch)
            changed_rows.append(row)
        for row in changed_rows:
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, self.columnCount() - 1),
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.ForegroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                    Qt.ItemDataRole.FontRole,
                ],
            )
        return changed_rows
    def set_links(self, links: list[dict]) -> None:
        self._links_by_source = self._build_links(links)
        if self._entries:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._entries) - 1, 1),
                [Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.ToolTipRole],
            )
    @staticmethod
    def _build_links(links: list[dict]) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        for link in links:
            source_index = int(link.get("source_chapter_index") or 0)
            toc_order = int(link.get("rulate_toc_order") or 0)
            if source_index > 0 and toc_order > 0:
                result.setdefault(source_index, []).append(toc_order)
        return result
    def entry_at(self, row: int) -> dict | None:
        return self._entries[row] if 0 <= row < len(self._entries) else None
    @staticmethod
    def _translation_text(entry: dict) -> str:
        translation_status = str(entry.get("translation_status") or "").strip()
        translation_text = {
            "translated": "Переведена",
            "edited": "Отредактирована",
            "stale": "Устарела",
            "failed": "Ошибка",
        }.get(translation_status, "—")
        quality_status = str(entry.get("translation_quality_status") or "").strip()
        if translation_status == "translated" and quality_status == "accepted":
            translation_text = "Готова"
        elif translation_status == "translated" and quality_status in {"rejected", "error"}:
            translation_text = "QC ошибка"
        elif translation_status == "translated" and quality_status:
            translation_text = "Требует проверки"
        return translation_text
    @staticmethod
    def _translation_kind(entry: dict) -> str:
        translation_status = str(entry.get("translation_status") or "").strip()
        quality_status = str(entry.get("translation_quality_status") or "").strip()
        if translation_status == "failed" or quality_status in {"rejected", "error"}:
            return "error"
        if translation_status == "stale" or (translation_status == "translated" and quality_status and quality_status != "accepted"):
            return "warn"
        if translation_status in {"translated", "edited"}:
            return "ok"
        return "neutral"
    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        # Возвращает отображение source TOC с отдельной визуализацией найденных дублей заголовков.
        if not index.isValid() or not (0 <= index.row() < len(self._entries)):
            return None
        entry = self._entries[index.row()]
        column = index.column()
        source_index = int(entry.get("chapter_index") or 0)
        linked_orders = self._links_by_source.get(source_index, [])
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return str(source_index)
            if column == 1:
                return str(entry.get("chapter_title") or "")
            if column == 2:
                status = str(entry.get("parse_status") or "").strip()
                if str(entry.get("edited_at") or "").strip():
                    return "Отредактирована"
                return {"saved": "Собрана", "error": "Ошибка"}.get(status, "—")
            if column == 3:
                status = str(entry.get("parse_status") or "").strip()
                if not status:
                    return ""
                edited_at = str(entry.get("edited_at") or "").strip()
                effective_len = int(entry.get("edited_text_len") or 0) if edited_at else int(entry.get("normalized_text_len") or entry.get("working_text_len") or entry.get("text_len") or 0)
                return str(effective_len)
            if column == 4:
                return self._translation_text(entry)
            if column == 5:
                translation_status = str(entry.get("translation_status") or "").strip()
                return str(int(entry.get("translated_text_len") or 0)) if translation_status else ""
            if column == 6:
                return {
                    "publishing": "В работе",
                    "published": "Выложена",
                    "failed": "Ошибка",
                    "stopped": "Остановлена",
                }.get(str(entry.get("publish_status") or "").strip(), "—")
            if column == 7:
                return str(entry.get("chapter_url") or "")
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 0:
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.ForegroundRole:
            if column == 1 and entry.get("duplicate_title_issue"):
                return _status_brush_for("warn")
            if column in (0, 1) and linked_orders:
                return _status_brush_for("link")
            if column == 2:
                status = str(entry.get("parse_status") or "").strip()
                return _status_brush_for("error" if status == "error" else "ok" if status == "saved" else "neutral")
            if column == 4:
                return _status_brush_for(self._translation_kind(entry))
            if column == 6:
                status = str(entry.get("publish_status") or "").strip()
                kind = "ok" if status == "published" else "error" if status == "failed" else "warn" if status in {"publishing", "stopped"} else "neutral"
                return _status_brush_for(kind)
        if role == Qt.ItemDataRole.ToolTipRole:
            link_tip = f"Связь с Rulate: {_format_number_ranges(linked_orders)}" if linked_orders else ""
            duplicate_tip = str(entry.get("duplicate_title_issue") or "").strip() if column == 1 else ""
            if column in (0, 1) and (duplicate_tip or link_tip):
                return "\n".join(part for part in (duplicate_tip, link_tip) if part)
            if column == 2 and entry.get("parse_error"):
                return str(entry.get("parse_error") or "")
            if column == 4:
                if entry.get("translation_error"):
                    return str(entry.get("translation_error") or "")
                translation_status = str(entry.get("translation_status") or "").strip()
                if translation_status in {"translated", "edited", "stale"}:
                    tooltip = "Нажмите, чтобы открыть редактор переведённых глав"
                    quality_status = str(entry.get("translation_quality_status") or "").strip()
                    if quality_status:
                        tooltip += f"\nGemini quality: {quality_status}"
                    return tooltip
            if column == 6:
                details: list[str] = []
                rulate_id = int(entry.get("rulate_chapter_id") or 0)
                if rulate_id > 0:
                    details.append(f"Rulate chapter ID: {rulate_id}")
                if entry.get("publish_error"):
                    details.append(str(entry.get("publish_error") or ""))
                return "\n".join(details) if details else None
        if role == Qt.ItemDataRole.FontRole and column == 4:
            translation_status = str(entry.get("translation_status") or "").strip()
            if translation_status in {"translated", "edited", "stale"}:
                font = QFont()
                font.setUnderline(True)
                return font
        return None
class _RulateTocTableModel(QAbstractTableModel):
    # Rulate TOC model: no QTableWidgetItem allocation; visual state is computed only for visible cells.
    LOCAL_TEXT_COLUMN = 3
    LINK_COLUMN = 4
    URL_COLUMN = 5
    HEADERS = ["#", "Глава Rulate", "Доступ", "Собранный текст", "Источник ↔", "URL"]
    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: list[dict] = []
        self._links_by_rulate: dict[int, list[int]] = {}
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)
    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)
    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None
    def set_entries(self, entries: list[dict], links: list[dict]) -> None:
        self.beginResetModel()
        self._entries = entries
        self._links_by_rulate = self._build_links(links)
        self.endResetModel()
    def set_links(self, links: list[dict]) -> None:
        self._links_by_rulate = self._build_links(links)
        if self._entries:
            self.dataChanged.emit(
                self.index(0, self.LINK_COLUMN),
                self.index(len(self._entries) - 1, self.LINK_COLUMN),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.ToolTipRole],
            )
    @staticmethod
    def _build_links(links: list[dict]) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        for link in links:
            rid = int(link.get("rulate_chapter_id") or 0)
            source_index = int(link.get("source_chapter_index") or 0)
            if rid > 0 and source_index > 0:
                result.setdefault(rid, []).append(source_index)
        return result
    def entry_at(self, row: int) -> dict | None:
        return self._entries[row] if 0 <= row < len(self._entries) else None
    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._entries)):
            return None
        entry = self._entries[index.row()]
        column = index.column()
        rid = int(entry.get("rulate_chapter_id") or 0)
        delayed = bool(entry.get("is_delayed"))
        sync_status = str(entry.get("sync_status") or "toc")
        source_indexes = self._links_by_rulate.get(rid, [])
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                number = entry.get("chapter_number")
                return str(int(number)) if number is not None else str(int(entry.get("toc_order") or index.row() + 1))
            if column == 1:
                return str(entry.get("chapter_title") or "")
            if column == 2:
                if delayed:
                    scheduled = _format_schedule_short(str(entry.get("scheduled_at") or ""))
                    return f"Отложена · {scheduled}" if scheduled else "Отложена"
                return "Платная" if bool(entry.get("is_paid")) else "Бесплатная"
            if column == self.LOCAL_TEXT_COLUMN:
                return "Открыть" if int(entry.get("text_len") or 0) > 0 else "Не собрана"
            if column == self.LINK_COLUMN:
                return _format_number_ranges(source_indexes)
            if column == self.URL_COLUMN:
                return str(entry.get("chapter_url") or "")
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (0, self.LOCAL_TEXT_COLUMN):
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.ForegroundRole:
            if entry.get("numbering_issue") and column in {0, 1}:
                return _status_brush_for("error")
            if column == 1:
                return _status_brush_for("error" if sync_status == "error" else "warn" if delayed else "ok")
            if column == 2:
                return _status_brush_for("warn" if delayed else "ok")
            if column == self.LOCAL_TEXT_COLUMN:
                if int(entry.get("text_len") or 0) > 0:
                    return _status_brush_for("link")
                return _status_brush_for("error" if sync_status == "error" else "neutral")
            if column == self.LINK_COLUMN and source_indexes:
                return _status_brush_for("link")
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == self.LOCAL_TEXT_COLUMN:
                if int(entry.get("text_len") or 0) > 0:
                    tip = "Нажмите, чтобы открыть сохранённую главу (без обращения к Rulate)."
                    if sync_status == "error":
                        tip += "\nПоследняя попытка обновления завершилась ошибкой; показана сохранённая копия."
                    return tip
                if sync_status == "error" and entry.get("last_error"):
                    return f"Текст не собран. Последняя ошибка: {entry.get('last_error')}"
                return "Текст ещё не собран. Используйте «Собрать тексты»."
            if column in {0, 1} and entry.get("numbering_issue"):
                prefix = str(entry.get("numbering_issue") or "").strip()
                if column == 0:
                    return prefix
            if column == 1:
                details = ["Есть на Rulate: перевод и выкладка подтверждены сайтом."]
                if entry.get("numbering_issue"):
                    details.insert(0, "⚠ " + str(entry.get("numbering_issue") or "").replace("\n", "\n⚠ "))
                if delayed:
                    details.append("Публикация отложенная.")
                if sync_status == "synced":
                    details.append(f"Текст также сохранён локально: {int(entry.get('text_len') or 0)} симв.")
                elif sync_status == "error" and entry.get("last_error"):
                    details.append(f"Ошибка локального скачивания текста: {entry.get('last_error')}")
                return "\n".join(details)
            if column == 2 and delayed:
                scheduled = _format_schedule_short(str(entry.get("scheduled_at") or ""))
                raw = str(entry.get("scheduled_text") or "").strip()
                parts = ["Отложенная публикация на Rulate."]
                if scheduled:
                    parts.append(f"Плановая дата: {scheduled}.")
                if raw:
                    parts.append(f"Строка сайта: {raw}")
                return "\n".join(parts)
            if column == self.LINK_COLUMN and source_indexes:
                return "Связь с выбранным источником. При нашей выкладке она фиксируется автоматически по факту созданной Rulate-главы; остальные связи задаются вручную."
        if role == Qt.ItemDataRole.FontRole and column == self.LOCAL_TEXT_COLUMN and int(entry.get("text_len") or 0) > 0:
            font = QFont()
            font.setUnderline(True)
            return font
        return None
__all__ = [name for name in globals() if not name.startswith('__')]
