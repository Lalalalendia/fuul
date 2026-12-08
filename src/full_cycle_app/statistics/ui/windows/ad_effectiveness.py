from __future__ import annotations

from datetime import timedelta
from time import perf_counter
from typing import Callable

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QObject, QThread, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
    QPushButton, QTableView, QVBoxLayout, QWidget,
)

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.ui.preferences import ui_preferences

from .helpers import _fmt_int, _parse_iso_date

class _AdEffectivenessLoadWorker(QObject):
    """Build a per-book/day views matrix with advertising overlays away from the GUI thread."""

    finished = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(
        self,
        *,
        request_id: int,
        project_store: ProjectStore,
        account_id: int,
        history_days: int,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.project_store = project_store
        self.account_id = int(account_id or 0)
        self.history_days = max(0, int(history_days or 0))

    def run(self) -> None:
        started = perf_counter()
        try:
            if self.account_id <= 0:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "reason": "no_account",
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return

            campaigns = self.project_store.get_rulate_ad_campaign_analytics(
                account_id=self.account_id,
                limit=10000,
            )
            campaigns = [
                row for row in campaigns
                if str(row.get("status") or "") != "cancelled"
            ]
            if not campaigns:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "reason": "no_campaigns",
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return

            project_ids = sorted({int(row.get("project_id") or 0) for row in campaigns if int(row.get("project_id") or 0) > 0})
            daily_by_project = self.project_store.list_rulate_daily_stats_for_projects(
                project_ids,
                limit_per_project=20000,
            )

            min_date = None
            max_date = None
            for rows in daily_by_project.values():
                for row in rows:
                    dt = _parse_iso_date(str(row.get("stat_date") or ""))
                    if dt is None:
                        continue
                    if min_date is None or dt < min_date:
                        min_date = dt
                    if max_date is None or dt > max_date:
                        max_date = dt
            for campaign in campaigns:
                start = _parse_iso_date(str(campaign.get("start_date") or ""))
                end = _parse_iso_date(str(campaign.get("end_date") or ""))
                for dt in (start, end):
                    if dt is None:
                        continue
                    if min_date is None or dt < min_date:
                        min_date = dt
                    if max_date is None or dt > max_date:
                        max_date = dt

            if max_date is None or min_date is None:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "reason": "no_dates",
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return

            if self.history_days > 0:
                visible_start = max(min_date, max_date - timedelta(days=self.history_days - 1))
            else:
                visible_start = min_date
            visible_end = max_date

            def campaign_cell_status(campaign: dict) -> tuple[str, int]:
                analysis_status = str(campaign.get("analysis_status") or "")
                raw_status = str(campaign.get("status") or "")
                if raw_status in {"scheduled", "active"}:
                    return "purchased", 1
                if analysis_status in {"profitable", "traffic_positive"}:
                    return "effective", 3
                if analysis_status == "negative":
                    return "ineffective", 2
                return "purchased", 1

            project_rows: dict[int, dict] = {}
            all_dates: list = []
            current = visible_start
            while current <= visible_end:
                all_dates.append(current)
                current += timedelta(days=1)

            for campaign in campaigns:
                pid = int(campaign.get("project_id") or 0)
                if pid <= 0:
                    continue
                row = project_rows.setdefault(pid, {
                    "project_id": pid,
                    "title_ru": str(campaign.get("title_ru") or f"Проект {pid}"),
                    "views_by_date": {},
                    "cell_state": {},
                    "campaign_count": 0,
                    "effective_days": 0,
                    "ineffective_days": 0,
                    "purchased_days": 0,
                    "latest_campaign_end": "",
                })
                row["campaign_count"] += 1
                end_text = str(campaign.get("end_date") or "")
                if end_text and end_text > str(row.get("latest_campaign_end") or ""):
                    row["latest_campaign_end"] = end_text
                status_name, priority = campaign_cell_status(campaign)
                start = _parse_iso_date(str(campaign.get("start_date") or ""))
                end = _parse_iso_date(str(campaign.get("end_date") or ""))
                if start is None or end is None or end < start:
                    continue
                cursor = max(start, visible_start)
                finish = min(end, visible_end)
                tooltip = (
                    f"{str(campaign.get('ad_label') or campaign.get('ad_type') or 'Реклама')}\n"
                    f"{str(campaign.get('start_date') or '')} — {str(campaign.get('end_date') or '')}\n"
                    f"Оценка: {str(campaign.get('evaluation') or '—')}"
                )
                while cursor <= finish:
                    day_key = cursor.isoformat()
                    prev = row["cell_state"].get(day_key)
                    prev_priority = int(prev.get("priority") or 0) if isinstance(prev, dict) else 0
                    if prev is None or priority >= prev_priority:
                        row["cell_state"][day_key] = {
                            "status": status_name,
                            "priority": priority,
                            "tooltip": tooltip,
                        }
                    if status_name == "effective":
                        row["effective_days"] += 1
                    elif status_name == "ineffective":
                        row["ineffective_days"] += 1
                    else:
                        row["purchased_days"] += 1
                    cursor += timedelta(days=1)

            for pid, rows in daily_by_project.items():
                target = project_rows.setdefault(pid, {
                    "project_id": pid,
                    "title_ru": f"Проект {pid}",
                    "views_by_date": {},
                    "cell_state": {},
                    "campaign_count": 0,
                    "effective_days": 0,
                    "ineffective_days": 0,
                    "purchased_days": 0,
                    "latest_campaign_end": "",
                })
                for item in rows:
                    dt = _parse_iso_date(str(item.get("stat_date") or ""))
                    if dt is None or dt < visible_start or dt > visible_end:
                        continue
                    target["views_by_date"][dt.isoformat()] = int(item.get("views") or 0)

            rendered_rows = sorted(
                project_rows.values(),
                key=lambda row: (
                    str(row.get("latest_campaign_end") or ""),
                    str(row.get("title_ru") or "").casefold(),
                ),
                reverse=True,
            )
            total_effective_days = sum(int(row.get("effective_days") or 0) for row in rendered_rows)
            total_ineffective_days = sum(int(row.get("ineffective_days") or 0) for row in rendered_rows)
            total_purchased_days = sum(int(row.get("purchased_days") or 0) for row in rendered_rows)
            self.finished.emit(self.request_id, {
                "empty": False,
                "account_id": self.account_id,
                "dates": [dt.isoformat() for dt in all_dates],
                "rows": rendered_rows,
                "visible_start": visible_start.isoformat(),
                "visible_end": visible_end.isoformat(),
                "campaign_count": len(campaigns),
                "project_count": len(rendered_rows),
                "effective_days": total_effective_days,
                "ineffective_days": total_ineffective_days,
                "purchased_days": total_purchased_days,
                "elapsed_ms": (perf_counter() - started) * 1000.0,
            })
        except Exception as exc:
            self.failed.emit(self.request_id, str(exc))


class _AdEffectivenessTableModel(QAbstractTableModel):
    # Virtualized daily matrix: no QTableWidgetItem allocation for book x day cells.
    def __init__(self, *, state_colors: dict[str, str], year_colors: tuple[str, ...], parent=None):
        super().__init__(parent)
        self._state_colors = dict(state_colors)
        self._year_colors = tuple(year_colors)
        self._dates = []
        self._rows: list[dict] = []
        self._year_palette: dict[int, str] = {}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else 1 + len(self._dates)

    def set_payload(self, dates, rows: list[dict]) -> None:
        self.beginResetModel()
        self._dates = list(dates or [])
        self._rows = [dict(row) for row in (rows or [])]
        self._year_palette = {}
        ordered_years = []
        for dt in self._dates:
            if dt.year not in self._year_palette:
                ordered_years.append(dt.year)
                self._year_palette[dt.year] = self._year_colors[(len(ordered_years) - 1) % len(self._year_colors)]
        self.endResetModel()

    def clear(self) -> None:
        self.set_payload([], [])

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        col = index.column()
        if col == 0:
            title = str(row.get("title_ru") or f"Проект {row.get('project_id') or ''}")
            if role == Qt.ItemDataRole.DisplayRole:
                return title
            if role == Qt.ItemDataRole.ToolTipRole:
                return (
                    f"Кампаний: {int(row.get('campaign_count') or 0)}\n"
                    f"Эффективных дней: {int(row.get('effective_days') or 0)}\n"
                    f"Неэффективных дней: {int(row.get('ineffective_days') or 0)}\n"
                    f"Дней с покупкой: {int(row.get('purchased_days') or 0)}"
                )
            return None
        date_index = col - 1
        if date_index < 0 or date_index >= len(self._dates):
            return None
        dt = self._dates[date_index]
        key = dt.isoformat()
        views_by_date = row.get("views_by_date") if isinstance(row.get("views_by_date"), dict) else {}
        state_by_date = row.get("cell_state") if isinstance(row.get("cell_state"), dict) else {}
        value = views_by_date.get(key)
        state = state_by_date.get(key) if isinstance(state_by_date.get(key), dict) else None
        if role == Qt.ItemDataRole.DisplayRole:
            return _fmt_int(value) if value is not None else ""
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignCenter)
        if role == Qt.ItemDataRole.BackgroundRole and state is not None:
            color = self._state_colors.get(str(state.get("status") or ""))
            return QColor(color) if color else None
        if role == Qt.ItemDataRole.ToolTipRole:
            if state is not None:
                tooltip = str(state.get("tooltip") or "").strip()
                extra = f"\nПросмотры: {_fmt_int(value)}" if value is not None else ""
                return (tooltip + extra).strip()
            if value is not None:
                return f"{dt.strftime('%d.%m.%Y')}\nПросмотры: {_fmt_int(value)}"
        if role == Qt.ItemDataRole.UserRole:
            return int(value) if value is not None else -1
        return None

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if section == 0:
                return "Книга" if role == Qt.ItemDataRole.DisplayRole else None
            idx = section - 1
            if idx < 0 or idx >= len(self._dates):
                return None
            dt = self._dates[idx]
            if role == Qt.ItemDataRole.DisplayRole:
                return dt.strftime("%d.%m")
            if role == Qt.ItemDataRole.ToolTipRole:
                return dt.strftime("%d.%m.%Y")
            if role == Qt.ItemDataRole.BackgroundRole:
                color = self._year_palette.get(dt.year)
                return QColor(color) if color else None
        return super().headerData(section, orientation, role)


class AdEffectivenessWidget(QWidget):
    """Dedicated window for per-book/day advertising effectiveness heatmap."""

    _YEAR_COLORS = (
        "#f3f7ff",
        "#eef9f0",
        "#fff7ea",
        "#f7f1ff",
    )
    _STATE_COLORS = {
        "effective": "#c8e6c9",
        "ineffective": "#ffd8b1",
        "purchased": "#fff59d",
    }

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        log_fn: Callable[[str], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.project_store = project_store
        self.log_fn = log_fn or print
        self._thread: QThread | None = None
        self._worker: _AdEffectivenessLoadWorker | None = None
        self._request_serial = 0
        self._latest_request_id = 0
        self._active_request: tuple | None = None
        self._pending_request: tuple | None = None
        self._completed_payload: object | None = None
        self._completed_error = ""
        self._closing = False
        self._build_ui()
        self.refresh_accounts()

    def _log(self, message: str) -> None:
        try:
            self.log_fn(str(message))
        except Exception:
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Rulate-аккаунт:"))
        self.account_combo = QComboBox()
        self.account_combo.currentIndexChanged.connect(self._schedule_reload)
        controls.addWidget(self.account_combo)
        controls.addWidget(QLabel("История:"))
        self.history_combo = QComboBox()
        for label, days in (("30 дней", 30), ("90 дней", 90), ("180 дней", 180), ("1 год", 365), ("Вся", 0)):
            self.history_combo.addItem(label, days)
        saved_history = ui_preferences.get_int("ads.effectiveness.history_days", 180)
        for idx in range(self.history_combo.count()):
            if int(self.history_combo.itemData(idx) or 0) == saved_history:
                self.history_combo.setCurrentIndex(idx)
                break
        self.history_combo.currentIndexChanged.connect(self._on_history_changed)
        controls.addWidget(self.history_combo)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(lambda: self.reload(force_refresh=True))
        controls.addWidget(self.refresh_button)
        controls.addStretch(1)
        self.load_status = QLabel("Готово")
        controls.addWidget(self.load_status)
        root.addLayout(controls)

        self.summary_label = QLabel(
            "Таблица по дням: первый столбец — книга, дальше даты; внутри ячеек — просмотры за день. "
            "Жёлтый — реклама была куплена/эффект не определён, зелёный — реклама дала положительный эффект, "
            "оранжевый — реклама не показала нужного эффекта."
        )
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        legend = QHBoxLayout()
        for caption, color in (("Куплена", self._STATE_COLORS["purchased"]), ("Эффективна", self._STATE_COLORS["effective"]), ("Неэффективна", self._STATE_COLORS["ineffective"])):
            chip = QLabel(f"  {caption}  ")
            chip.setStyleSheet(f"background:{color}; border:1px solid #b0b0b0; padding:3px 8px;")
            legend.addWidget(chip)
        legend.addStretch(1)
        root.addLayout(legend)

        self.table = QTableView()
        self._table_model = _AdEffectivenessTableModel(
            state_colors=self._STATE_COLORS, year_colors=self._YEAR_COLORS, parent=self.table
        )
        self.table.setModel(self._table_model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(20)
        self.table.setWordWrap(False)
        self.table.setStyleSheet(
            "QTableView { font-size: 9pt; } "
            "QTableView::item { padding: 0px 2px; } "
            "QHeaderView::section { padding: 1px 3px; }"
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultSectionSize(42)
        header.setMinimumSectionSize(32)
        header.setStretchLastSection(False)
        root.addWidget(self.table, 1)

    def refresh_accounts(self, preferred_account_id: int | None = None) -> None:
        current = preferred_account_id
        if current is None:
            current = int(self.account_combo.currentData() or 0) if self.account_combo.count() else 0
            if current <= 0:
                current = ui_preferences.get_int("ads.effectiveness.account_id", 0)
        accounts = self.project_store.list_accounts()
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in accounts:
            aid = int(account.get("id") or 0)
            login = str(account.get("login") or f"Аккаунт {aid}")
            self.account_combo.addItem(login, aid)
        if self.account_combo.count():
            index = self.account_combo.findData(int(current or 0))
            self.account_combo.setCurrentIndex(index if index >= 0 else 0)
        self.account_combo.blockSignals(False)
        self.reload(force_refresh=False)

    def _on_history_changed(self, *_args) -> None:
        ui_preferences.set("ads.effectiveness.history_days", int(self.history_combo.currentData() or 0))
        self._schedule_reload()

    def _schedule_reload(self, *_args) -> None:
        if self._closing:
            return
        self.reload(force_refresh=False)

    def _current_request(self) -> tuple:
        self._request_serial += 1
        request_id = self._request_serial
        account_id = int(self.account_combo.currentData() or 0) if self.account_combo.count() else 0
        history_days = max(0, int(self.history_combo.currentData() or 0))
        ui_preferences.set("ads.effectiveness.account_id", account_id)
        return request_id, account_id, history_days

    def reload(self, *, force_refresh: bool = False) -> None:
        if self._closing:
            return
        if force_refresh:
            self._pending_request = None
        request = self._current_request()
        self._latest_request_id = int(request[0])
        if self._thread is not None:
            self._pending_request = request
            self.load_status.setText("Обновляю…")
            return
        self._start_request(request)

    def _start_request(self, request: tuple) -> None:
        request_id, account_id, history_days = request
        self._active_request = request
        self._completed_payload = None
        self._completed_error = ""
        self.refresh_button.setEnabled(False)
        self.load_status.setText("Обновляю в фоне…")
        self.summary_label.setText(
            "Загружаю эффективность рекламы: дневные просмотры по книгам и подсветка дней рекламы."
        )
        thread = QThread(self)
        worker = _AdEffectivenessLoadWorker(
            request_id=request_id,
            project_store=self.project_store,
            account_id=account_id,
            history_days=history_days,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_worker_finished)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(self._on_worker_thread_finished)
        self._thread = thread
        self._worker = worker
        thread.start()

    def _on_worker_finished(self, request_id: int, payload: object) -> None:
        active = self._active_request
        if active is None or int(active[0]) != int(request_id):
            return
        self._completed_payload = payload
        self._completed_error = ""

    def _on_worker_failed(self, request_id: int, message: str) -> None:
        active = self._active_request
        if active is None or int(active[0]) != int(request_id):
            return
        self._completed_payload = None
        self._completed_error = str(message or "Не удалось загрузить эффективность рекламы")

    def _on_worker_thread_finished(self) -> None:
        active = self._active_request
        payload = self._completed_payload
        error = self._completed_error
        thread = self._thread
        self._worker = None
        self._thread = None
        self._active_request = None
        self._completed_payload = None
        self._completed_error = ""
        if thread is not None:
            thread.deleteLater()
        if self._closing:
            return
        pending = self._pending_request
        self._pending_request = None
        self.refresh_button.setEnabled(True)
        if pending is not None:
            self._start_request(pending)
            return
        if active is None or int(active[0]) != int(self._latest_request_id):
            return
        if error:
            self.load_status.setText("Ошибка")
            self.summary_label.setText(f"Ошибка загрузки эффективности рекламы: {error}")
            self._log(f"[ADS_EFFECT] error: {error}")
            return
        if isinstance(payload, dict):
            self._apply_payload(payload)

    def _apply_payload(self, payload: dict) -> None:
        if payload.get("empty"):
            reason = str(payload.get("reason") or "")
            if reason == "no_account":
                text = "Выберите Rulate-аккаунт"
            elif reason == "no_campaigns":
                text = "Для выбранного аккаунта нет сохранённой истории рекламы"
            else:
                text = "Нет данных для отображения эффективности рекламы"
            self._table_model.clear()
            self.summary_label.setText(text)
            self.load_status.setText("Нет данных")
            return

        dates = [_parse_iso_date(value) for value in list(payload.get("dates") or [])]
        dates = [dt for dt in dates if dt is not None]
        rows = list(payload.get("rows") or [])
        self._table_model.set_payload(dates, rows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 300)
        for col in range(1, 1 + len(dates)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, 42)

        self.load_status.setText(f"Данные на {str(payload.get('visible_end') or '')}")
        self.summary_label.setText(
            f"Книг: {int(payload.get('project_count') or 0)} · кампаний: {int(payload.get('campaign_count') or 0)} · "
            f"зелёных дней: {int(payload.get('effective_days') or 0)} · "
            f"оранжевых дней: {int(payload.get('ineffective_days') or 0)} · "
            f"жёлтых дней: {int(payload.get('purchased_days') or 0)}. "
            f"Период: {str(payload.get('visible_start') or '')} — {str(payload.get('visible_end') or '')}."
        )
        self._log(
            f"[PERF] ads.effectiveness.window: worker={float(payload.get('elapsed_ms') or 0.0):.1f} ms | "
            f"rows={int(payload.get('project_count') or 0)} cols={len(dates)} | model=view"
        )

    def shutdown(self) -> None:
        self._closing = True
        self._pending_request = None
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(10000)
        self._thread = None
        self._worker = None

    def resume(self) -> None:
        self._closing = False


class AdEffectivenessWindow(QMainWindow):
    """Top-level daily advertising effectiveness matrix."""

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        log_fn: Callable[[str], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Эффективность рекламы")
        self.setMinimumSize(1100, 700)
        self.resize(1600, 900)
        self.effectiveness_widget = AdEffectivenessWidget(
            project_store=project_store,
            log_fn=log_fn,
            parent=self,
        )
        self.setCentralWidget(self.effectiveness_widget)

    def refresh_accounts(self, preferred_account_id: int | None = None) -> None:
        self.effectiveness_widget.refresh_accounts(preferred_account_id)

    def reload(self, *, force_refresh: bool = False) -> None:
        self.effectiveness_widget.reload(force_refresh=force_refresh)

    def showEvent(self, event) -> None:
        self.effectiveness_widget.resume()
        super().showEvent(event)

    def closeEvent(self, event) -> None:
        self.effectiveness_widget.shutdown()
        super().closeEvent(event)


__all__ = [name for name in globals() if not name.startswith('__')]
