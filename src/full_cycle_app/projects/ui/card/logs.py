from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPlainTextEdit,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .log_events import ProjectLogEventSpec, parse_project_log_event


_EVENT_ROLE = int(Qt.ItemDataRole.UserRole) + 31
_MAX_EVENTS = 1500
_MAX_EVENT_DETAILS = 30


class _ProjectLogEventsModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._events: list[dict] = []
        self._active_aggregates: dict[str, dict] = {}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._events)

    def event_at(self, row: int) -> dict | None:
        if 0 <= row < len(self._events):
            return self._events[row]
        return None

    def events(self) -> list[dict]:
        return list(self._events)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        event = self.event_at(index.row())
        if event is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return str(event.get("title") or "")
        if role == Qt.ItemDataRole.ToolTipRole:
            lines = event.get("details") or []
            return "\n".join(str(line) for line in lines[-8:]) or None
        if int(role) == _EVENT_ROLE:
            return event
        return None

    def clear(self) -> None:
        self.beginResetModel()
        self._events = []
        self._active_aggregates = {}
        self.endResetModel()

    def append_spec(self, spec: ProjectLogEventSpec) -> None:
        if spec.close_aggregate_key:
            self._active_aggregates.pop(spec.close_aggregate_key, None)

        if spec.aggregate_key:
            current = self._active_aggregates.get(spec.aggregate_key)
            if current is not None and current in self._events:
                current["count"] = int(current.get("count") or 1) + 1
                current["timestamp"] = _timestamp()
                current["title"] = spec.title
                current["summary_base"] = spec.summary
                current["summary"] = _event_summary(spec.summary, int(current["count"]))
                details = current.setdefault("details", [])
                if not details or details[-1] != spec.detail:
                    details.append(spec.detail)
                    if len(details) > _MAX_EVENT_DETAILS:
                        del details[:-_MAX_EVENT_DETAILS]
                row = self._events.index(current)
                self.dataChanged.emit(
                    self.index(row, 0),
                    self.index(row, 0),
                    [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, _EVENT_ROLE],
                )
                return

        row = len(self._events)
        self.beginInsertRows(QModelIndex(), row, row)
        event = {
            "timestamp": _timestamp(),
            "category": spec.category,
            "severity": spec.severity,
            "title": spec.title,
            "summary_base": spec.summary,
            "summary": spec.summary,
            "details": [spec.detail],
            "count": 1,
            "aggregate_key": spec.aggregate_key or "",
        }
        self._events.append(event)
        if spec.aggregate_key:
            self._active_aggregates[spec.aggregate_key] = event
        self.endInsertRows()
        self._trim_old_events()

    def _trim_old_events(self) -> None:
        overflow = len(self._events) - _MAX_EVENTS
        if overflow <= 0:
            return
        self.beginRemoveRows(QModelIndex(), 0, overflow - 1)
        removed = self._events[:overflow]
        del self._events[:overflow]
        self.endRemoveRows()
        for key, event in list(self._active_aggregates.items()):
            if event in removed:
                self._active_aggregates.pop(key, None)


class _ProjectLogFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = "Важные"
        self._query = ""
        self.setDynamicSortFilter(True)

    def set_selected_filter(self, selected: str) -> None:
        selected = str(selected or "Важные")
        if selected == self._selected:
            return
        self._selected = selected
        self.invalidateFilter()

    def set_query(self, query: str) -> None:
        query = str(query or "").strip().casefold()
        if query == self._query:
            return
        self._query = query
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        event = model.event_at(source_row) if isinstance(model, _ProjectLogEventsModel) else None
        if not event:
            return False

        selected = self._selected
        severity = str(event.get("severity") or "")
        category = str(event.get("category") or "")
        if selected == "Важные" and severity not in {"success", "warning", "error"}:
            return False
        if selected == "Проблемы" and severity not in {"warning", "error"}:
            return False
        if selected == "Ошибки" and severity != "error":
            return False
        if selected in {"Gemini", "Alice", "Задачи", "Сеть", "Источник", "Качество", "Rulate"} and category != selected:
            return False

        if self._query:
            haystack = " ".join(
                [
                    str(event.get("title") or ""),
                    str(event.get("summary") or ""),
                    category,
                    *[str(item) for item in (event.get("details") or [])],
                ]
            ).casefold()
            if self._query not in haystack:
                return False
        return True


class _ProjectLogEventDelegate(QStyledItemDelegate):
    ROW_HEIGHT = 66

    def sizeHint(self, option, index) -> QSize:
        return QSize(max(360, int(option.rect.width())), self.ROW_HEIGHT)

    @staticmethod
    def _accent(severity: str) -> QColor:
        return {
            "error": QColor("#c62828"),
            "warning": QColor("#ef8f00"),
            "success": QColor("#2e7d32"),
            "info": QColor("#1565c0"),
        }.get(severity, QColor("#607d8b"))

    @staticmethod
    def _icon(event: dict) -> str:
        category = str(event.get("category") or "")
        severity = str(event.get("severity") or "")
        if severity == "error":
            return "✖"
        if category == "Gemini" and severity == "warning":
            return "☁"
        if severity == "warning":
            return "⚠"
        if severity == "success":
            return "✓"
        return "•"

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        event = index.data(_EVENT_ROLE) or {}
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        card = QRectF(option.rect.adjusted(4, 3, -4, -3))
        background = option.palette.alternateBase().color() if hovered else option.palette.base().color()
        border = option.palette.highlight().color() if selected else option.palette.mid().color()
        painter.setBrush(background)
        painter.setPen(QPen(border, 2 if selected else 1))
        painter.drawRoundedRect(card, 7, 7)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._accent(str(event.get("severity") or "")))
        painter.drawRoundedRect(QRectF(card.left(), card.top(), 5, card.height()), 3, 3)

        text_rect = option.rect.adjusted(17, 6, -11, -6)
        timestamp = str(event.get("timestamp") or "")
        category = str(event.get("category") or "")
        icon = self._icon(event)
        title = f"{icon}  {str(event.get('title') or '')}"
        summary = str(event.get("summary") or "")

        title_font = painter.font()
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(option.palette.text().color())
        right_width = painter.fontMetrics().horizontalAdvance(timestamp) + 8
        title_width = max(0, text_rect.width() - right_width)
        title = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, title_width)
        painter.drawText(
            text_rect.left(),
            text_rect.top(),
            title_width,
            23,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )
        painter.setPen(option.palette.placeholderText().color())
        painter.drawText(
            text_rect.right() - right_width,
            text_rect.top(),
            right_width,
            23,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            timestamp,
        )

        body_font = painter.font()
        body_font.setBold(False)
        painter.setFont(body_font)
        category_width = painter.fontMetrics().horizontalAdvance(category) + 8
        summary_width = max(0, text_rect.width() - category_width)
        summary = painter.fontMetrics().elidedText(summary, Qt.TextElideMode.ElideRight, summary_width)
        painter.setPen(option.palette.text().color())
        painter.drawText(
            text_rect.left(),
            text_rect.top() + 29,
            summary_width,
            21,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            summary,
        )
        painter.setPen(option.palette.placeholderText().color())
        painter.drawText(
            text_rect.right() - category_width,
            text_rect.top() + 29,
            category_width,
            21,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            category,
        )
        painter.restore()


class ProjectLogsWidget(QWidget):
    """Operator-friendly event feed plus lossless raw diagnostics."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.mode_tabs = QTabWidget()
        layout.addWidget(self.mode_tabs, 1)

        events_tab = QWidget()
        events_layout = QVBoxLayout(events_tab)
        events_layout.setContentsMargins(4, 4, 4, 4)
        events_layout.setSpacing(6)

        toolbar = QHBoxLayout()
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(
            [
                "Важные",
                "Все события",
                "Проблемы",
                "Ошибки",
                "Gemini",
                "Alice",
                "Задачи",
                "Сеть",
                "Источник",
                "Качество",
                "Rulate",
            ]
        )
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText("Поиск по событиям…")
        self.summary_label = QLabel("Событий пока нет")
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        toolbar.addWidget(self.filter_combo)
        toolbar.addWidget(self.search_edit, 1)
        toolbar.addWidget(self.summary_label)
        events_layout.addLayout(toolbar)

        self._model = _ProjectLogEventsModel(self)
        self._proxy = _ProjectLogFilterProxy(self)
        self._proxy.setSourceModel(self._model)
        self.filter_combo.currentTextChanged.connect(self._proxy.set_selected_filter)
        self.search_edit.textChanged.connect(self._proxy.set_query)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.events_view = QListView()
        self.events_view.setModel(self._proxy)
        self.events_view.setItemDelegate(_ProjectLogEventDelegate(self.events_view))
        self.events_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.events_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.events_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events_view.setMouseTracking(True)
        self.events_view.setUniformItemSizes(True)
        self.events_view.setSpacing(2)
        splitter.addWidget(self.events_view)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumBlockCount(_MAX_EVENT_DETAILS + 6)
        self.details.setPlaceholderText("Выберите событие — здесь будут его технические детали")
        splitter.addWidget(self.details)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([560, 130])
        events_layout.addWidget(splitter, 1)
        self.mode_tabs.addTab(events_tab, "События")

        raw_tab = QWidget()
        raw_layout = QVBoxLayout(raw_tab)
        raw_layout.setContentsMargins(4, 4, 4, 4)
        raw_layout.setSpacing(4)
        raw_hint = QLabel("Полный технический поток без фильтрации и агрегации")
        raw_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        raw_layout.addWidget(raw_hint)
        self.raw_log = QPlainTextEdit()
        self.raw_log.setReadOnly(True)
        self.raw_log.document().setMaximumBlockCount(8000)
        self.raw_log.setPlaceholderText("Здесь отображаются source/Gemini/QC diagnostics текущего проекта")
        raw_layout.addWidget(self.raw_log, 1)
        self.mode_tabs.addTab(raw_tab, "Технический лог")

        selection = self.events_view.selectionModel()
        if selection is not None:
            selection.currentChanged.connect(self._show_event_details)

    def append_message(self, message: str) -> None:
        # Raw diagnostics are timestamped at the UI sink so parser/event classification
        # still receives the original unmodified message.
        raw = str(message or "")
        self.raw_log.appendPlainText(f"[{_timestamp()}] {raw}")
        spec = parse_project_log_event(raw)
        if spec is None:
            return
        self._model.append_spec(spec)
        self._update_summary()
        # Keep the live feed at the newest visible event unless the user is reading raw diagnostics.
        if self.mode_tabs.currentIndex() == 0:
            self.events_view.scrollToBottom()

    def clear(self) -> None:
        self.raw_log.clear()
        self._model.clear()
        self.details.clear()
        self._update_summary()

    def _show_event_details(self, current: QModelIndex, previous: QModelIndex) -> None:
        _ = previous
        if not current.isValid():
            self.details.clear()
            return
        source_index = self._proxy.mapToSource(current)
        event = self._model.event_at(source_index.row()) or {}
        lines = [
            f"{event.get('timestamp', '')}  ·  {event.get('category', '')}",
            str(event.get("title") or ""),
            str(event.get("summary") or ""),
        ]
        count = int(event.get("count") or 1)
        if count > 1:
            lines.append(f"Сгруппировано событий: {count}")
        lines.append("")
        lines.extend(str(item) for item in (event.get("details") or []))
        self.details.setPlainText("\n".join(lines))

    def _update_summary(self) -> None:
        events = self._model.events()
        if not events:
            self.summary_label.setText("Событий пока нет")
            return
        warnings = sum(1 for item in events if item.get("severity") == "warning")
        errors = sum(1 for item in events if item.get("severity") == "error")
        self.summary_label.setText(f"Событий: {len(events)} · предупреждений: {warnings} · ошибок: {errors}")


def _timestamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _event_summary(summary: str, count: int) -> str:
    if count <= 1:
        return summary
    return f"{summary} · событий: {count}"
