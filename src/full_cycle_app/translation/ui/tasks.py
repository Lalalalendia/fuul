from __future__ import annotations

import os
from collections import Counter

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)


_STATUS_TEXT = {
    "pending": "⏳ Ожидание…",
    "in_progress": "🔄 В работе…",
    "held": "Заморожено",
    "completion": "✍️ До-генерация…",
    "success": "✅ Успешно",
    "glossary_success": "✅ Сгенерировано",
    "error": "❌ Ошибка",
}


def _matches_filter(task: dict, selected: str) -> bool:
    status = str(task.get("status") or "")
    task_type = str(task.get("task_type") or "")
    if selected == "Ожидание":
        return status in {"pending", "held"}
    if selected == "В работе":
        return status in {"in_progress", "completion"}
    if selected == "Успешно":
        return status in {"success", "glossary_success"}
    if selected == "Ошибки":
        return status == "error"
    if selected == "Глоссарий":
        return task_type == "glossary_batch_task"
    if selected == "Перевод":
        return task_type != "glossary_batch_task"
    return True


def _task_display(task: dict) -> tuple[str, str]:
    task_type = str(task.get("task_type") or "unknown")
    paths = [str(path) for path in (task.get("chapter_paths") or [])]
    if task_type == "glossary_batch_task":
        phase = str(task.get("glossary_phase") or "")
        if phase == "discovery":
            title = f"🔎 Глоссарий · поиск терминов · {len(paths)} глав"
            tooltip = "Этап discovery: поиск новых терминов в выбранных source-главах."
        elif phase == "canonization":
            candidate_count = int(task.get("glossary_candidate_count") or 0)
            title = f"🧩 Глоссарий · канонизация · {candidate_count} терминов"
            tooltip = "Этап canonization: объединение вариантов и выбор единого перевода терминов."
        else:
            title = f"✨ Глоссарий · {len(paths)} глав"
            tooltip = "Задача генерации проектного глоссария."
        if paths:
            tooltip += "\n\nГлавы:\n" + "\n".join(os.path.basename(path) for path in paths)
        return title, tooltip
    if task_type == "epub_batch":
        title = f"📦 Пакет из {len(paths)} глав"
        if paths:
            title += f" (начиная с '{os.path.basename(paths[0])}')"
        return title, "Содержимое пакета:\n" + "\n".join(paths)
    if task_type == "epub":
        path = paths[0] if paths else "???"
        return f"📄 HTML: {os.path.basename(path)}", path
    if task_type == "epub_chunk":
        path = paths[0] if paths else "???"
        index = int(task.get("chunk_index") or 0) + 1
        total = int(task.get("chunk_total") or 0)
        return f"ЧАНК {index}/{total} из '{os.path.basename(path)}'", path
    if task_type == "repair_verify_task":
        return "🩹 Проверка repair-кандидата", "Служебная задача quality/repair pipeline"
    title = str(task.get("title") or "").strip()
    return (f"✨ {title}" if title else f"Задача типа: '{task_type}'"), str(task.get("preview") or "")


def _status_display(task: dict) -> str:
    status = str(task.get("status") or "")
    errors = task.get("errors") if isinstance(task.get("errors"), dict) else {}
    if status == "error":
        if "CONTENT_FILTER" in errors:
            return "🛡️ Фильтр"
        if "NETWORK" in errors:
            return "🔌 Сеть"
        if "VALIDATION" in errors:
            return "📋 Невалидно"
        if "QUOTA_EXCEEDED" in errors:
            return "⛔ Лимит"
    return _STATUS_TEXT.get(status, f"❓ {status or 'unknown'}")


class _TranslationTasksModel(QAbstractTableModel):
    """Compact task model that updates changed rows instead of rebuilding Qt items."""

    HEADERS = ["Задача", "Статус", "Позиция"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tasks_by_id: dict[str, dict] = {}
        self._order: list[str] = []
        self._row_by_id: dict[str, int] = {}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._order)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def task_at(self, row: int) -> dict | None:
        if not (0 <= row < len(self._order)):
            return None
        return self._tasks_by_id.get(self._order[row])

    def tasks(self) -> list[dict]:
        return [self._tasks_by_id[task_id] for task_id in self._order if task_id in self._tasks_by_id]

    @staticmethod
    def _normalize_task(task: dict) -> tuple[str, dict] | tuple[None, None]:
        if not isinstance(task, dict):
            return None, None
        task_id = str(task.get("task_id") or "")
        if not task_id:
            return None, None
        return task_id, dict(task)

    def set_snapshot(self, tasks: list[dict] | None) -> None:
        by_id: dict[str, dict] = {}
        order: list[str] = []
        for task in tasks or []:
            task_id, normalized = self._normalize_task(task)
            if task_id is None:
                continue
            by_id[task_id] = normalized
            order.append(task_id)
        self.beginResetModel()
        self._tasks_by_id = by_id
        self._order = order
        self._row_by_id = {task_id: row for row, task_id in enumerate(order)}
        self.endResetModel()

    def apply_delta(self, event: dict) -> None:
        snapshot = event.get("snapshot")
        if isinstance(snapshot, list):
            self.set_snapshot(snapshot)
            return

        changed: dict[str, dict] = {}
        for task in event.get("changed_tasks") or []:
            task_id, normalized = self._normalize_task(task)
            if task_id is not None:
                changed[task_id] = normalized
        removed = {str(task_id) for task_id in (event.get("removed_task_ids") or []) if str(task_id)}
        requested_order = [str(task_id) for task_id in (event.get("task_order") or []) if str(task_id)]

        # Insert/delete/reorder is comparatively rare and legitimately changes model structure.
        structural_change = bool(removed)
        if requested_order and requested_order != self._order:
            structural_change = True
        if any(task_id not in self._tasks_by_id for task_id in changed):
            structural_change = True

        if structural_change:
            by_id = dict(self._tasks_by_id)
            for task_id in removed:
                by_id.pop(task_id, None)
            by_id.update(changed)
            order = requested_order or [task_id for task_id in self._order if task_id not in removed]
            for task_id in changed:
                if task_id not in order:
                    order.append(task_id)
            order = [task_id for task_id in order if task_id in by_id]
            self.beginResetModel()
            self._tasks_by_id = by_id
            self._order = order
            self._row_by_id = {task_id: row for row, task_id in enumerate(order)}
            self.endResetModel()
            return

        # Normal status/error transitions touch only the changed rows.
        for task_id, task in changed.items():
            row = self._row_by_id.get(task_id)
            if row is None:
                continue
            if self._tasks_by_id.get(task_id) == task:
                continue
            self._tasks_by_id[task_id] = task
            self.dataChanged.emit(
                self.index(row, 0),
                self.index(row, len(self.HEADERS) - 1),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole],
            )

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        task = self.task_at(index.row())
        if task is None:
            return None
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return _task_display(task)[0]
            if column == 1:
                return _status_display(task)
            if column == 2:
                return str(index.row() + 1)
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 0:
                details = _task_display(task)[1]
                queue_note = f"Позиция в очереди: {index.row() + 1}"
                if int(task.get("priority") or 0) > 0:
                    queue_note += "\n↑ Высокий приоритет: выполняется раньше обычных задач."
                return f"{details}\n\n{queue_note}" if details else queue_note
            if column == 1:
                errors = task.get("errors") if isinstance(task.get("errors"), dict) else {}
                if errors:
                    return "\n".join(f"{key}: {value}" for key, value in sorted(errors.items()))
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 2:
            return Qt.AlignmentFlag.AlignCenter
        return None


class _TranslationTasksFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = "Все задачи"
        self.setDynamicSortFilter(True)

    def set_selected_filter(self, selected: str) -> None:
        selected = str(selected or "Все задачи")
        if selected == self._selected:
            return
        self._selected = selected
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        task = model.task_at(source_row) if isinstance(model, _TranslationTasksModel) else None
        return bool(task and _matches_filter(task, self._selected))


class _TranslationTaskTileDelegate(QStyledItemDelegate):
    TILE_SIZE = QSize(220, 72)

    def sizeHint(self, option, index) -> QSize:
        # Возвращает единый размер плитки, чтобы QListView мог быстро раскладывать большую очередь.
        return self.TILE_SIZE

    @staticmethod
    def _task_from_index(index: QModelIndex) -> tuple[dict, int]:
        # Возвращает task и её реальную позицию в полной execution-очереди, даже когда включён фильтр.
        model = index.model()
        if not isinstance(model, QSortFilterProxyModel):
            return {}, index.row()
        source_model = model.sourceModel()
        if not isinstance(source_model, _TranslationTasksModel):
            return {}, index.row()
        source_index = model.mapToSource(index)
        return source_model.task_at(source_index.row()) or {}, source_index.row()

    @staticmethod
    def _status_color(status: str) -> QColor:
        # Возвращает цвет акцентной полосы плитки по состоянию задачи.
        return {
            "error": QColor("#c62828"),
            "success": QColor("#2e7d32"),
            "glossary_success": QColor("#2e7d32"),
            "in_progress": QColor("#1565c0"),
            "completion": QColor("#1565c0"),
            "pending": QColor("#f9a825"),
            "held": QColor("#757575"),
        }.get(status, QColor("#546e7a"))

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        # Рисует компактную карточку задачи со статусом и порядком вместо табличной строки.
        task, source_row = self._task_from_index(index)
        status = str(task.get("status") or "")
        title = _task_display(task)[0] if task else str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        status_text = _status_display(task) if task else ""
        queue_position = source_row + 1
        is_priority = int(task.get("priority") or 0) > 0 if task else False
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        card = QRectF(option.rect.adjusted(4, 4, -4, -4))
        background = option.palette.alternateBase().color() if hovered else option.palette.base().color()
        border = option.palette.highlight().color() if selected else option.palette.mid().color()
        painter.setBrush(background)
        painter.setPen(QPen(border, 2 if selected else 1))
        painter.drawRoundedRect(card, 8, 8)

        accent = self._status_color(status)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(card.left(), card.top(), 5, card.height()), 3, 3)

        text_rect = option.rect.adjusted(16, 7, -10, -7)
        painter.setPen(option.palette.text().color())
        title_font = painter.font()
        title_font.setBold(True)
        painter.setFont(title_font)
        title_text = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(text_rect.left(), text_rect.top(), text_rect.width(), 22, Qt.AlignmentFlag.AlignVCenter, title_text)

        body_font = painter.font()
        body_font.setBold(False)
        painter.setFont(body_font)

        position_text = f"#{queue_position}"
        if is_priority:
            position_text += " · ↑"
        position_width = painter.fontMetrics().horizontalAdvance(position_text)
        gap = 10
        status_width = max(0, text_rect.width() - position_width - gap)
        status_text = painter.fontMetrics().elidedText(status_text, Qt.TextElideMode.ElideRight, status_width)
        row_top = text_rect.top() + 28

        painter.setPen(option.palette.text().color())
        painter.drawText(
            text_rect.left(),
            row_top,
            status_width,
            20,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            status_text,
        )

        painter.setPen(option.palette.placeholderText().color())
        painter.drawText(
            text_rect.right() - position_width,
            row_top,
            position_width,
            20,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            position_text,
        )
        painter.restore()


class TranslationTasksWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = "Gemini Translator: ожидание запуска"
        self._build_ui()

    def _build_ui(self) -> None:
        # Собирает вкладку очереди с плиточным QListView и нижними индикаторами Gemini.
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        self.filter_combo = QComboBox()
        self.filter_combo.addItems([
            "Все задачи",
            "Ожидание",
            "В работе",
            "Успешно",
            "Ошибки",
            "Глоссарий",
            "Перевод",
        ])
        self.summary_label = QLabel("Задач пока нет")
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        toolbar.addWidget(self.filter_combo)
        toolbar.addWidget(self.summary_label, 1)
        layout.addLayout(toolbar)

        self._model = _TranslationTasksModel(self)
        self._proxy = _TranslationTasksFilterProxy(self)
        self._proxy.setSourceModel(self._model)
        self.filter_combo.currentTextChanged.connect(self._proxy.set_selected_filter)

        self.tasks_view = QListView()
        self.tasks_view.setModel(self._proxy)
        self.tasks_view.setItemDelegate(_TranslationTaskTileDelegate(self.tasks_view))
        self.tasks_view.setViewMode(QListView.ViewMode.IconMode)
        self.tasks_view.setFlow(QListView.Flow.LeftToRight)
        self.tasks_view.setWrapping(True)
        self.tasks_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.tasks_view.setMovement(QListView.Movement.Static)
        self.tasks_view.setGridSize(_TranslationTaskTileDelegate.TILE_SIZE)
        self.tasks_view.setSpacing(4)
        self.tasks_view.setUniformItemSizes(True)
        self.tasks_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.tasks_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tasks_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tasks_view.setMouseTracking(True)
        layout.addWidget(self.tasks_view, 1)

        self.phase_label = QLabel(self._phase)
        self.phase_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.network_label = QLabel("🌐 Сеть: ожидание запуска")
        self.network_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.phase_label)
        layout.addWidget(self.network_label)
        layout.addWidget(self.progress)

    def set_tasks(self, tasks: list[dict] | None) -> None:
        self._model.set_snapshot(tasks)
        self._update_summary()

    def apply_delta(self, event: dict | None) -> None:
        if not isinstance(event, dict):
            return
        self._model.apply_delta(event)
        counts = event.get("status_counts") if isinstance(event.get("status_counts"), dict) else None
        total = event.get("total_tasks")
        self._update_summary(counts=counts, total=total)

    def clear(self) -> None:
        # Очищает очередь и возвращает transport-индикатор в нейтральное состояние перед новой сессией.
        self._model.set_snapshot([])
        self.progress.setValue(0)
        self.set_network_state({"health_state": "IDLE"})
        self._update_summary()

    def set_phase(self, text: str) -> None:
        self._phase = str(text or "Gemini Translator")
        self.phase_label.setText(self._phase)

    def set_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, int(value or 0))))

    def set_network_state(self, state: dict | None) -> None:
        # Показывает adaptive network health без popup и без смешивания transport-состояния со статусом задач.
        snapshot = dict(state or {})
        health = str(snapshot.get("health_state") or snapshot.get("state") or "IDLE").upper()
        if health in {"IDLE", "IDLE_STATE"}:
            self.network_label.setText("🌐 Сеть: ожидание запуска")
            return
        if health == "HEALTHY":
            self.network_label.setText("🌐 Сеть: стабильно")
            return
        if health == "PROVIDER_UNAVAILABLE":
            retry_in = max(0.0, float(snapshot.get("circuit_remaining") or snapshot.get("delay_seconds") or 0.0))
            self.network_label.setText(f"☁️ Gemini временно недоступен · повтор через {retry_in:.0f} с · ключи не штрафуются")
            return
        if health == "PROVIDER_PROBING":
            self.network_label.setText("☁️ Проверяю восстановление Gemini · один пробный запрос")
            return
        if health == "PROVIDER_RECOVERING":
            inflight = snapshot.get("max_inflight")
            base = snapshot.get("base_max_inflight")
            suffix = f" · inflight {inflight}/{base}" if inflight is not None and base is not None else ""
            self.network_label.setText(f"☁️ Gemini снова отвечает · плавное возобновление{suffix}")
            return
        if health == "PROVIDER_DEGRADED":
            inflight = snapshot.get("max_inflight")
            base = snapshot.get("base_max_inflight")
            suffix = f" · inflight {inflight}/{base}" if inflight is not None and base is not None else ""
            self.network_label.setText(f"☁️ Gemini отвечает нестабильно{suffix}")
            return
        if health == "OFFLINE":
            retry_in = max(0.0, float(snapshot.get("circuit_remaining") or snapshot.get("delay_seconds") or 0.0))
            self.network_label.setText(f"🌐 Нет стабильного соединения · повторная проверка через {retry_in:.0f} с · готовые результаты сохранены")
            return
        if health == "PROBING":
            self.network_label.setText("🌐 Проверяю соединение · один пробный запрос")
            return
        if health == "RECOVERING":
            inflight = snapshot.get("max_inflight")
            base = snapshot.get("base_max_inflight")
            suffix = f" · inflight {inflight}/{base}" if inflight is not None and base is not None else ""
            self.network_label.setText(f"🌐 Соединение восстановлено · плавное возобновление{suffix}")
            return
        ratio = float(snapshot.get("recent_error_ratio") or 0.0) * 100.0
        inflight = snapshot.get("max_inflight")
        base = snapshot.get("base_max_inflight")
        saved = int(snapshot.get("saved_segments") or 0)
        expected = int(snapshot.get("expected_segments") or 0)
        parts = ["🌐 Нестабильное соединение"]
        if inflight is not None and base is not None:
            parts.append(f"inflight {inflight}/{base}")
        if ratio > 0:
            parts.append(f"ошибок {ratio:.0f}%")
        if saved:
            parts.append(f"сохранено сегментов {saved}/{expected}" if expected else f"сохранено сегментов {saved}")
        self.network_label.setText(" · ".join(parts))

    def _update_summary(self, *, counts: dict | None = None, total: int | None = None) -> None:
        if counts is None:
            counts = Counter(str(task.get("status") or "") for task in self._model.tasks())
        else:
            counts = {str(key): int(value or 0) for key, value in counts.items()}
        if total is None:
            total = len(self._model.tasks())
        success = counts.get("success", 0) + counts.get("glossary_success", 0)
        if int(total or 0) <= 0:
            self.summary_label.setText("Задач пока нет")
            return
        self.summary_label.setText(
            f"Всего: {int(total)}   |   Ожидание: {counts.get('pending', 0) + counts.get('held', 0)}"
            f"   |   В работе: {counts.get('in_progress', 0) + counts.get('completion', 0)}"
            f"   |   Успешно: {success}   |   Ошибки: {counts.get('error', 0)}"
        )
