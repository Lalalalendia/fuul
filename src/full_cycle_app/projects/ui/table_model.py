from __future__ import annotations
from datetime import date, datetime
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtGui import QColor
from full_cycle_app.projects.listing import project_translation_in_progress
from full_cycle_app.projects.ui.status import _LIFECYCLE_LABELS, _STATUS_LABELS
class ProjectColumns:
    COL_ID = 0
    COL_TITLE = 1
    COL_COVER = 2
    COL_CHAPTERS = 3
    COL_RULATE_ID = 4
    COL_SOURCE = 5
    COL_TRANSLATED = 6
    COL_BUFFER = 7
    COL_READINESS = 8
    COL_BOOKMARKS = 9
def _parse_iso_datetime(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError):
        return None
def _delayed_buffer_summary(project: dict) -> tuple[int, str, str]:
    delayed_until = _parse_iso_datetime(str(project.get("delayed_until") or ""))
    delayed_count = int(project.get("delayed_chapter_count") or 0)
    if delayed_until is None or delayed_count <= 0:
        return 0, "—", "Нет известных отложенных глав с распознанной датой публикации."
    days = max(0, (delayed_until.date() - date.today()).days)
    label = f"{days} дн."
    tooltip = (
        f"Отложенных последних глав: {delayed_count}\n"
        f"Плановая дата последней главы: {delayed_until:%d.%m.%Y %H:%M}\n"
        f"Запас от сегодняшнего дня: {days} дн."
    )
    return days, label, tooltip
def _readiness_summary(project: dict) -> tuple[int, str, str]:
    source_count = max(0, int(project.get("source_chapter_count") or 0))
    rulate_count = max(0, int(project.get("rulate_chapter_count") or 0))
    if source_count <= 0:
        return 0, "—", "У основного источника пока нет полного TOC."
    published = min(rulate_count, source_count)
    percent = max(0, min(100, round(published * 100 / source_count)))
    label = f"{percent}%"
    tooltip = (
        f"Готовность: {published} из {source_count} глав ({percent}%).\n"
        "Расчёт: число глав в актуальном Rulate TOC к числу глав полного TOC основного источника."
    )
    return percent, label, tooltip
def _translation_summary(project: dict) -> tuple[int, int, str, str]:
    source_count = max(0, int(project.get("source_chapter_count") or 0))
    translated_count = max(0, int(project.get("translated_chapter_count") or 0))
    if source_count <= 0:
        return translated_count, 0, "—", "У основного источника пока нет полного TOC."
    translated_count = min(translated_count, source_count)
    percent = max(0, min(100, round(translated_count * 100 / source_count)))
    label = f"{translated_count} / {source_count}"
    tooltip = (
        f"Переведено: {translated_count} из {source_count} глав ({percent}%).\n"
        "Считаются только актуальные локальные переводы; факт выкладки на Rulate не учитывается."
    )
    return translated_count, percent, label, tooltip

def _local_rulate_sync_summary(project: dict) -> tuple[int, int, bool, str]:
    rulate_count = max(0, int(project.get("rulate_chapter_count") or 0))
    synced_count = max(0, int(project.get("rulate_synced_chapter_count") or 0))
    complete = rulate_count > 0 and synced_count >= rulate_count
    if rulate_count <= 0:
        tooltip = "На Rulate пока нет сохранённого числа глав."
    elif complete:
        tooltip = f"Все главы собраны локально: {min(synced_count, rulate_count)} из {rulate_count}."
    else:
        tooltip = f"Локально собраны не все главы: {min(synced_count, rulate_count)} из {rulate_count}."
    return synced_count, rulate_count, complete, tooltip

def _format_share_percent(value) -> str:
    if value is None or str(value).strip() == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.2f}".rstrip("0").rstrip(".")
def _translator_tooltip_lines(project: dict) -> list[str]:
    members = [dict(item) for item in (project.get("translator_hover_members") or ()) if isinstance(item, dict)]
    if not members:
        return []
    rendered: list[str] = []
    for member in members:
        name = str(member.get("display_name") or member.get("login") or "").strip()
        if not name:
            translator_id = int(member.get("translator_id") or 0)
            name = f"#{translator_id}" if translator_id > 0 else "Неизвестный переводчик"
        share = _format_share_percent(member.get("share_percent"))
        rendered.append(f"{name} — {share}%" if share else name)
    if len(rendered) == 1:
        return [f"Переводчик: {rendered[0]}"]
    return ["Переводчики:", *(f"• {item}" for item in rendered)]
def _default_project_sort_key(project: dict) -> tuple:
    """Рабочий порядок: переводящиеся сверху, затем active/completed/archive и запас."""
    pinned_rank = 0 if int(project.get("is_pinned") or 0) else 1
    translation_rank = 0 if project_translation_in_progress(project) else 1
    lifecycle = str(project.get("lifecycle_status") or "active").strip().lower()
    lifecycle_rank = {"active": 0, "completed": 1, "archive": 2}.get(lifecycle, 3)
    buffer_days, _, _ = _delayed_buffer_summary(project)
    # Для активных отсутствие отложенного запаса эквивалентно нулю дней и должно быть сверху.
    active_buffer_rank = int(buffer_days) if lifecycle == "active" else 10**9
    title = str(project.get("title_ru") or "").strip().casefold()
    project_id = int(project.get("id") or 0)
    return (pinned_rank, translation_rank, lifecycle_rank, active_buffer_rank, title, project_id)
class ProjectTableModel(QAbstractTableModel):
    HEADERS = ("ID", "Книга", "Обложка", "Глав", "ID на Rulate", "Источник", "Переведено", "Запас", "Готовность", "Закладки")
    _LIFECYCLE_COLORS = {
        "active": QColor("#e9f7ea"),
        "completed": QColor("#e8f1fb"),
        "archive": QColor("#eeeeee"),
    }
    def __init__(self, parent=None):
        # Инициализирует таблицу с Rulate ID по убыванию как порядком по умолчанию.
        super().__init__(parent)
        self._rows: list[dict] = []
        self._sort_column = 4
        self._sort_order = Qt.SortOrder.DescendingOrder
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)
    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)
    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= int(section) < len(self.HEADERS):
                return self.HEADERS[int(section)]
        return None
    def _prepare_row(self, project: dict) -> dict:
        row = dict(project)
        buffer_days, buffer_label, buffer_tip = _delayed_buffer_summary(row)
        translated_count, translated_percent, translated_label, translated_tip = _translation_summary(row)
        readiness_percent, readiness_label, readiness_tip = _readiness_summary(row)
        local_synced, local_total, local_complete, local_tip = _local_rulate_sync_summary(row)
        row["_buffer_days"] = buffer_days
        row["_buffer_label"] = buffer_label
        row["_buffer_tip"] = buffer_tip
        row["_translated_count"] = translated_count
        row["_translated_percent"] = translated_percent
        row["_translated_label"] = translated_label
        row["_translated_tip"] = translated_tip
        row["_readiness_percent"] = readiness_percent
        row["_readiness_label"] = readiness_label
        row["_readiness_tip"] = readiness_tip
        row["_rulate_synced_chapter_count"] = local_synced
        row["_rulate_local_total_count"] = local_total
        row["_chapters_complete_local"] = local_complete
        row["_chapters_tip"] = local_tip
        return row
    def set_rows(self, rows: list[dict]) -> None:
        selected_sort_column = self._sort_column
        selected_sort_order = self._sort_order
        prepared = [self._prepare_row(row) for row in (rows or [])]
        self.beginResetModel()
        self._rows = prepared
        self._sort_rows(selected_sort_column, selected_sort_order)
        self.endResetModel()
    def upsert_row(self, project: dict) -> int:
        # Обновляет одну строку проекта без reset всей модели и сохраняет сортировку/selection через persistent indexes.
        prepared = self._prepare_row(project)
        project_id = int(prepared.get("id") or 0)
        if project_id <= 0:
            return -1
        old_indexes = self.persistentIndexList()
        old_locations = [(self.project_id_at(index.row()), index.column()) for index in old_indexes]
        self.layoutAboutToBeChanged.emit()
        row_no = self.row_for_project_id(project_id)
        if row_no >= 0:
            self._rows[row_no] = prepared
        else:
            self._rows.append(prepared)
        self._sort_rows(self._sort_column, self._sort_order)
        if old_indexes:
            new_indexes = []
            for old_project_id, column_no in old_locations:
                new_row = self.row_for_project_id(old_project_id)
                new_indexes.append(self.index(new_row, column_no) if new_row >= 0 else QModelIndex())
            self.changePersistentIndexList(old_indexes, new_indexes)
        self.layoutChanged.emit()
        return self.row_for_project_id(project_id)
    def set_project_pinned(self, project_id: int, pinned: bool) -> int:
        # Reorder one row with persistent Qt indexes; do not reset the table.
        row_index = self.row_for_project_id(project_id)
        if row_index < 0:
            return -1
        row = dict(self._rows[row_index])
        row["is_pinned"] = int(bool(pinned))
        return self.upsert_row(row)

    def remove_project(self, project_id: int) -> bool:
        # Удаляет одну строку из текущего представления без полного reset модели.
        row_no = self.row_for_project_id(int(project_id or 0))
        if row_no < 0:
            return False
        self.beginRemoveRows(QModelIndex(), row_no, row_no)
        self._rows.pop(row_no)
        self.endRemoveRows()
        return True
    def _sort_rows(self, column: int, order: Qt.SortOrder) -> None:
        # Column order holds within groups: manually pinned, then translating, then the rest.
        reverse = order == Qt.SortOrder.DescendingOrder
        if int(column) < 0:
            self._rows.sort(key=_default_project_sort_key)
            return
        def key(row: dict):
            if column == ProjectColumns.COL_ID:
                return int(row.get("id") or 0)
            if column == ProjectColumns.COL_TITLE:
                return str(row.get("title_ru") or "").casefold()
            if column == ProjectColumns.COL_COVER:
                return 1 if str(row.get("cover_url") or "").strip() else 0
            if column == ProjectColumns.COL_CHAPTERS:
                return int(row.get("rulate_chapter_count") or 0)
            if column == ProjectColumns.COL_RULATE_ID:
                return int(row.get("rulate_book_id") or 0)
            if column == ProjectColumns.COL_SOURCE:
                return str(row.get("source_domain_display") or "").casefold()
            if column == ProjectColumns.COL_TRANSLATED:
                return (int(row.get("_translated_percent") or 0), int(row.get("_translated_count") or 0))
            if column == ProjectColumns.COL_BUFFER:
                return int(row.get("_buffer_days") or 0)
            if column == ProjectColumns.COL_READINESS:
                return int(row.get("_readiness_percent") or 0)
            if column == ProjectColumns.COL_BOOKMARKS:
                value = row.get("rulate_bookmark_count")
                # Unknown count sorts before verified zero in ascending order.
                return (value is not None, int(value) if value is not None else 0)
            return int(row.get("id") or 0)
        self._rows.sort(key=key, reverse=reverse)
        # Python sort стабилен: второй проход только поднимает translator-active строки, не ломая выбранный порядок внутри групп.
        self._rows.sort(key=lambda row: 0 if project_translation_in_progress(row) else 1)
        self._rows.sort(key=lambda row: 0 if int(row.get("is_pinned") or 0) else 1)
    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._sort_column = int(column)
        self._sort_order = order
        old_indexes = self.persistentIndexList()
        old_locations = [
            (self.project_id_at(index.row()), index.column())
            for index in old_indexes
        ]
        self.layoutAboutToBeChanged.emit()
        self._sort_rows(self._sort_column, self._sort_order)
        new_indexes = []
        for project_id, column_no in old_locations:
            row_no = self.row_for_project_id(project_id)
            new_indexes.append(self.index(row_no, column_no) if row_no >= 0 else QModelIndex())
        if old_indexes:
            self.changePersistentIndexList(old_indexes, new_indexes)
        self.layoutChanged.emit()
    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        col = index.column()
        project_id = int(row.get("id") or 0)
        lifecycle = str(row.get("lifecycle_status") or "active").strip().lower()
        if role == Qt.ItemDataRole.UserRole:
            return project_id
        if role == Qt.ItemDataRole.BackgroundRole:
            if col == ProjectColumns.COL_CHAPTERS and bool(row.get("_chapters_complete_local")):
                return QColor("#d9f2d9")
            if project_translation_in_progress(row):
                return QColor("#fff4cc")
            if col == ProjectColumns.COL_COVER and not str(row.get("cover_url") or "").strip():
                return QColor("#fff3cd")
            return self._LIFECYCLE_COLORS.get(lifecycle)
        if role == Qt.ItemDataRole.ForegroundRole and col == ProjectColumns.COL_COVER:
            if not str(row.get("cover_url") or "").strip():
                return QColor("#a65a00")
        if role == Qt.ItemDataRole.TextAlignmentRole and col != ProjectColumns.COL_TITLE:
            return int(Qt.AlignmentFlag.AlignCenter)
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == ProjectColumns.COL_TITLE:
                parts = [f"Состояние: {_LIFECYCLE_LABELS.get(lifecycle, lifecycle)}"]
                if int(row.get("is_pinned") or 0):
                    parts.insert(0, "Закреплена вверху списка")
                if project_translation_in_progress(row):
                    status = str(row.get("status") or "translation_running").strip()
                    parts.append(f"Сейчас: {_STATUS_LABELS.get(status, status)}")
                source_count = int(row.get("source_chapter_count") or 0)
                if source_count > 0:
                    parts.append(f"Source TOC: {source_count} глав")
                site_status = str(row.get("rulate_site_status") or "").strip()
                if site_status:
                    parts.append(f"Состояние на Rulate: {site_status}")
                parts.extend(_translator_tooltip_lines(row))
                return "\n".join(parts)
            if col == ProjectColumns.COL_COVER:
                cover_url = str(row.get("cover_url") or "").strip()
                if cover_url:
                    return "Обложка собрана. Книга может участвовать в рекламе внутри своего Rulate-аккаунта.\n" + cover_url
                return "⚠ Обложка не собрана. Пока она отсутствует, книга автоматически исключена из рекламного пула. Обложка собирается при ближайшей Rulate-операции."
            if col == ProjectColumns.COL_CHAPTERS:
                return str(row.get("_chapters_tip") or "")
            if col == ProjectColumns.COL_RULATE_ID:
                return "Двойной клик открывает карточку проекта"
            if col == ProjectColumns.COL_SOURCE:
                source_url = str(row.get("source_url_display") or "").strip()
                domain = str(row.get("source_domain_display") or "").strip()
                toc_count = int(row.get("source_chapter_count") or 0)
                status = str(row.get("source_discovery_status") or "").strip()
                parts = []
                if source_url:
                    parts.append(source_url)
                if domain:
                    parts.append(f"Домен: {domain}")
                if toc_count > 0:
                    parts.append(f"TOC источника: {toc_count} глав")
                elif source_url:
                    parts.append("TOC источника ещё не собран")
                if status and status != "found":
                    parts.append(f"Статус поиска источника: {status}")
                return "\n".join(parts)
            if col == ProjectColumns.COL_TRANSLATED:
                return str(row.get("_translated_tip") or "")
            if col == ProjectColumns.COL_BUFFER:
                return str(row.get("_buffer_tip") or "")
            if col == ProjectColumns.COL_READINESS:
                return str(row.get("_readiness_tip") or "")
            if col == ProjectColumns.COL_BOOKMARKS:
                count = row.get("rulate_bookmark_count")
                checked = str(row.get("rulate_bookmark_checked_at") or "").strip()
                if count is None:
                    return "Закладки ещё не получены с Rulate. Обновите оглавление или метаданные."
                return f"В закладках у {int(count)} читателей." + (f"\nПроверено: {checked}" if checked else "")
            return ""
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == ProjectColumns.COL_ID:
            return project_id
        if col == ProjectColumns.COL_TITLE:
            title = str(row.get("title_ru") or "")
            if int(row.get("is_pinned") or 0):
                activity = "▶ " if project_translation_in_progress(row) else ""
                return f"📌 {activity}{title}"
            return f"▶ {title}" if project_translation_in_progress(row) else title
        if col == ProjectColumns.COL_COVER:
            return "✅" if str(row.get("cover_url") or "").strip() else "⚠ Нет"
        if col == ProjectColumns.COL_CHAPTERS:
            return int(row.get("rulate_chapter_count") or 0)
        if col == ProjectColumns.COL_RULATE_ID:
            return int(row.get("rulate_book_id") or 0)
        if col == ProjectColumns.COL_SOURCE:
            return str(row.get("source_domain_display") or "—")
        if col == ProjectColumns.COL_TRANSLATED:
            return str(row.get("_translated_label") or "—")
        if col == ProjectColumns.COL_BUFFER:
            return str(row.get("_buffer_label") or "—")
        if col == ProjectColumns.COL_READINESS:
            return str(row.get("_readiness_label") or "—")
        if col == ProjectColumns.COL_BOOKMARKS:
            count = row.get("rulate_bookmark_count")
            return int(count) if count is not None else "—"
        return None
    def project_id_at(self, row: int) -> int:
        if 0 <= int(row) < len(self._rows):
            return int(self._rows[int(row)].get("id") or 0)
        return 0
    def project_at(self, row: int) -> dict:
        if 0 <= int(row) < len(self._rows):
            return dict(self._rows[int(row)])
        return {}
    def row_for_project_id(self, project_id: int) -> int:
        target = int(project_id or 0)
        for row_idx, row in enumerate(self._rows):
            if int(row.get("id") or 0) == target:
                return row_idx
        return -1
    @property
    def sort_column(self) -> int:
        return self._sort_column
__all__ = ["ProjectColumns", "ProjectTableModel"]
