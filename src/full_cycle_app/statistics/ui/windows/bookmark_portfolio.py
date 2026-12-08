from __future__ import annotations

from datetime import datetime
from time import perf_counter
from typing import Callable

from PyQt6.QtCore import QObject, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
    QPushButton, QSplitter, QTabWidget, QTableWidget, QVBoxLayout, QWidget,
)

from full_cycle_app.statistics.bookmarks import enrich_bookmark_dynamics
from full_cycle_app.statistics.ui.chart import StatisticsChartWidget
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.ui.preferences import ui_preferences

from .helpers import (
    _SORT_ROLE, _SortItem, _fmt_int, _normalize_growth_points, _rank_dynamics, _start_for_days,
)

class _BookmarkPortfolioLoadWorker(QObject):
    """Load all bookmark workspaces away from the GUI thread."""

    finished = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(
        self,
        *,
        request_id: int,
        project_store: ProjectStore,
        window_days: int,
        overview_history_days: int,
        dynamics_mode: str,
        cumulative_history_days: int,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.project_store = project_store
        self.window_days = max(1, int(window_days or 30))
        self.overview_history_days = max(0, int(overview_history_days or 0))
        self.dynamics_mode = str(dynamics_mode or "growth")
        self.cumulative_history_days = max(0, int(cumulative_history_days or 0))

    def run(self) -> None:
        started = perf_counter()
        try:
            bounds = self.project_store.get_rulate_bookmark_portfolio_date_bounds()
            min_date = str(bounds.get("min_date") or "").strip()
            max_date = str(bounds.get("max_date") or "").strip()
            if not max_date:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return

            raw_rows = self.project_store.get_rulate_bookmark_dynamics(
                end_date=max_date,
                window_days=self.window_days,
            )
            analysis = enrich_bookmark_dynamics(
                raw_rows,
                window_days=self.window_days,
                min_observed_days=7,
            )
            rows = list(analysis.get("rows") or [])
            min_observed_days = int(analysis.get("min_observed_days") or 7)

            # 1) Общая динамика сайта: always the entire portfolio.
            overview_start = _start_for_days(max_date, self.overview_history_days, min_date)
            overview_points = self.project_store.get_rulate_cumulative_bookmark_portfolio_series(
                start_date=overview_start,
                end_date=max_date,
                aggregate=True,
            )
            overview_growth = sum(int(point.get("bookmarks_new") or 0) for point in overview_points)
            if overview_points:
                try:
                    first_dt = datetime.strptime(str(overview_points[0].get("stat_date") or "")[:10], "%Y-%m-%d").date()
                    last_dt = datetime.strptime(str(overview_points[-1].get("stat_date") or "")[:10], "%Y-%m-%d").date()
                    overview_calendar_days = max(1, (last_dt - first_dt).days + 1)
                except ValueError:
                    overview_calendar_days = max(1, self.overview_history_days or 1)
            else:
                overview_calendar_days = max(1, self.overview_history_days or 1)

            if self.overview_history_days > 0:
                if self.overview_history_days == self.window_days:
                    overview_rows = rows
                else:
                    overview_raw = self.project_store.get_rulate_bookmark_dynamics(
                        end_date=max_date,
                        window_days=self.overview_history_days,
                    )
                    overview_rows = overview_raw
                overview_books_with_growth = sum(
                    1 for row in overview_rows if int(row.get("recent_growth") or 0) > 0
                )
            else:
                overview_books_with_growth = sum(
                    1 for row in rows if int(row.get("total_bookmarks") or 0) > 0
                )

            total_bookmarks = sum(int(row.get("total_bookmarks") or 0) for row in rows)

            # 2) Сравнение динамики книг.  The chart period always equals the
            # analysis window and is normalized to growth from zero at its start.
            ranked = _rank_dynamics(rows, self.dynamics_mode, min_days=min_observed_days)
            dynamics_ids = [
                int(row.get("project_id") or 0)
                for row in ranked[:12]
                if int(row.get("project_id") or 0) > 0
            ]
            dynamics_start = _start_for_days(max_date, self.window_days, min_date)
            dynamics_points_raw = self.project_store.get_rulate_cumulative_bookmark_portfolio_series(
                start_date=dynamics_start,
                end_date=max_date,
                project_ids=dynamics_ids,
                aggregate=False,
            )
            dynamics_points = _normalize_growth_points(dynamics_points_raw)
            dynamics_titles = {
                "growth": f"Кто дал больше прироста за {self.window_days} дней",
                "total": f"Крупнейшие книги: прирост за последние {self.window_days} дней",
                "lagging": f"Книги с самым слабым темпом за {self.window_days} дней",
                "acceleration": f"Книги, которые сильнее всего ускорились за {self.window_days} дней",
            }

            # 3) Absolute cumulative leaders.  This is deliberately separated
            # from growth analytics so a large old title cannot masquerade as a
            # current growth leader.
            cumulative_ranked = sorted(
                rows,
                key=lambda row: (
                    int(row.get("total_bookmarks") or 0),
                    int(row.get("recent_growth") or 0),
                ),
                reverse=True,
            )
            cumulative_ids = [
                int(row.get("project_id") or 0)
                for row in cumulative_ranked[:12]
                if int(row.get("project_id") or 0) > 0
            ]
            cumulative_start = _start_for_days(max_date, self.cumulative_history_days, min_date)
            cumulative_points = self.project_store.get_rulate_cumulative_bookmark_portfolio_series(
                start_date=cumulative_start,
                end_date=max_date,
                project_ids=cumulative_ids,
                aggregate=False,
            )

            self.finished.emit(self.request_id, {
                "empty": False,
                "min_date": min_date,
                "max_date": max_date,
                "window_days": self.window_days,
                "overview_history_days": self.overview_history_days,
                "dynamics_mode": self.dynamics_mode,
                "cumulative_history_days": self.cumulative_history_days,
                "analysis": analysis,
                "rows": rows,
                "total_bookmarks": total_bookmarks,
                "overview_points": overview_points,
                "overview_growth": overview_growth,
                "overview_calendar_days": overview_calendar_days,
                "overview_books_with_growth": overview_books_with_growth,
                "dynamics_points": dynamics_points,
                "dynamics_title": dynamics_titles.get(self.dynamics_mode, dynamics_titles["growth"]),
                "cumulative_points": cumulative_points,
                "cumulative_rows": cumulative_ranked,
                "elapsed_ms": (perf_counter() - started) * 1000.0,
            })
        except Exception as exc:
            self.failed.emit(self.request_id, str(exc))


class BookmarkPortfolioWidget(QWidget):
    """Three clear bookmark workspaces: site growth, book dynamics and totals."""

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
        self._loaded_once = False
        self._thread: QThread | None = None
        self._worker: _BookmarkPortfolioLoadWorker | None = None
        self._request_serial = 0
        self._latest_request_id = 0
        self._active_request: tuple | None = None
        self._pending_request: tuple | None = None
        self._completed_payload: object | None = None
        self._completed_error = ""
        self._data_revision = 0
        self._result_cache: dict[tuple, dict] = {}
        self._rendered_dynamics_table_key: tuple | None = None
        self._rendered_cumulative_table_key: tuple | None = None
        self._closing = False
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(180)
        self._reload_timer.timeout.connect(self._begin_reload)
        self._build_ui()

    def _log(self, message: str) -> None:
        try:
            self.log_fn(str(message))
        except Exception:
            pass

    @staticmethod
    def _select_combo_data(combo: QComboBox, value) -> None:
        for idx in range(combo.count()):
            if combo.itemData(idx) == value:
                combo.setCurrentIndex(idx)
                return

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        scope_label = QLabel("Все книги всех аккаунтов")
        scope_font = scope_label.font()
        scope_font.setBold(True)
        scope_label.setFont(scope_font)
        top.addWidget(scope_label)
        top.addStretch(1)
        self.load_status = QLabel("Готово")
        top.addWidget(self.load_status)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(self._force_reload)
        top.addWidget(self.refresh_button)
        root.addLayout(top)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_overview_tab()
        self._build_dynamics_tab()
        self._build_cumulative_tab()

        # Restore the last useful view before connecting change signals.
        self._select_combo_data(
            self.overview_history_combo,
            ui_preferences.get_int("bookmarks.overview.history_days", 90),
        )
        self._select_combo_data(
            self.window_combo,
            ui_preferences.get_int("bookmarks.dynamics.window_days", 30),
        )
        self._select_combo_data(
            self.dynamics_mode_combo,
            str(ui_preferences.get("bookmarks.dynamics.mode", "growth") or "growth"),
        )
        self._select_combo_data(
            self.cumulative_history_combo,
            ui_preferences.get_int("bookmarks.cumulative.history_days", 365),
        )
        saved_tab = max(0, min(2, ui_preferences.get_int("bookmarks.active_tab", 0)))
        self.tabs.setCurrentIndex(saved_tab)

        self.overview_history_combo.currentIndexChanged.connect(self._controls_changed)
        self.window_combo.currentIndexChanged.connect(self._controls_changed)
        self.dynamics_mode_combo.currentIndexChanged.connect(self._controls_changed)
        self.cumulative_history_combo.currentIndexChanged.connect(self._controls_changed)
        self.tabs.currentChanged.connect(lambda index: ui_preferences.set("bookmarks.active_tab", int(index)))

    def _build_overview_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Период графика:"))
        self.overview_history_combo = QComboBox()
        for label, days in (
            ("30 дней", 30),
            ("90 дней", 90),
            ("180 дней", 180),
            ("1 год", 365),
            ("Всё", 0),
        ):
            self.overview_history_combo.addItem(label, days)
        controls.addWidget(self.overview_history_combo)
        controls.addStretch(1)
        layout.addLayout(controls)

        intro = QLabel(
            "Суммарное накопленное число закладок всех наших книг. "
            "Этот график отвечает только на вопрос: растёт ли весь портфель на Rulate."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        kpis = QHBoxLayout()
        self.kpi_total = QLabel()
        self.kpi_growth = QLabel()
        self.kpi_daily = QLabel()
        self.kpi_books = QLabel()
        for label in (self.kpi_total, self.kpi_growth, self.kpi_daily, self.kpi_books):
            label.setMinimumWidth(180)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            kpis.addWidget(label, 1)
        layout.addLayout(kpis)

        self.overview_chart = StatisticsChartWidget()
        self.overview_chart.setMinimumHeight(520)
        layout.addWidget(self.overview_chart, 1)
        self.tabs.addTab(tab, "📈 Общий рост")

    def _build_dynamics_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Период анализа:"))
        self.window_combo = QComboBox()
        for label, days in (
            ("7 дней", 7),
            ("14 дней", 14),
            ("30 дней", 30),
            ("60 дней", 60),
            ("90 дней", 90),
        ):
            self.window_combo.addItem(label, days)
        controls.addWidget(self.window_combo)
        controls.addSpacing(16)
        controls.addWidget(QLabel("Показать на графике:"))
        self.dynamics_mode_combo = QComboBox()
        self.dynamics_mode_combo.addItem("ТОП по приросту", "growth")
        self.dynamics_mode_combo.addItem("Крупнейшие книги", "total")
        self.dynamics_mode_combo.addItem("Худшие по росту", "lagging")
        self.dynamics_mode_combo.addItem("Быстрее всех ускоряются", "acceleration")
        controls.addWidget(self.dynamics_mode_combo)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.dynamics_summary = QLabel()
        self.dynamics_summary.setWordWrap(True)
        layout.addWidget(self.dynamics_summary)
        explanation = QLabel(
            "Статусы: 🔥 основной источник прироста; 🟢 заметно быстрее большинства; "
            "⚪ стабильный темп; 🟠 темп сильно упал к предыдущему такому же периоду; "
            "🔴 слабый или нулевой рост; ⚫ недостаточно истории."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        self.dynamics_chart = StatisticsChartWidget()
        self.dynamics_chart.setMinimumHeight(340)
        splitter.addWidget(self.dynamics_chart)

        self.dynamics_table = QTableWidget(0, 10)
        self.dynamics_table.setHorizontalHeaderLabels([
            "Статус", "Книга", "Аккаунт", "Rulate ID", "Всего", "+30д",
            "Пред. 30д", "Изм. темпа", "Доля роста", "Дней данных",
        ])
        self._configure_table(self.dynamics_table, stretch_column=1, widths={
            0: 145, 2: 115, 3: 90, 4: 90, 5: 85, 6: 95, 7: 100, 8: 95, 9: 95,
        })
        splitter.addWidget(self.dynamics_table)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.tabs.addTab(tab, "🚀 Динамика книг")

    def _build_cumulative_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("История:"))
        self.cumulative_history_combo = QComboBox()
        for label, days in (
            ("90 дней", 90),
            ("180 дней", 180),
            ("1 год", 365),
            ("Всё", 0),
        ):
            self.cumulative_history_combo.addItem(label, days)
        controls.addWidget(self.cumulative_history_combo)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.cumulative_summary = QLabel(
            "Абсолютный накопленный итог. Здесь крупная старая книга показывается как крупная, "
            "но это не означает, что она сейчас растёт быстрее остальных."
        )
        self.cumulative_summary.setWordWrap(True)
        layout.addWidget(self.cumulative_summary)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        self.cumulative_chart = StatisticsChartWidget()
        self.cumulative_chart.setMinimumHeight(380)
        splitter.addWidget(self.cumulative_chart)

        self.cumulative_table = QTableWidget(0, 6)
        self.cumulative_table.setHorizontalHeaderLabels([
            "Книга", "Аккаунт", "Rulate ID", "Всего закладок", "Доля портфеля", "Последняя дата",
        ])
        self._configure_table(self.cumulative_table, stretch_column=0, widths={
            1: 130, 2: 100, 3: 120, 4: 115, 5: 105,
        })
        splitter.addWidget(self.cumulative_table)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.tabs.addTab(tab, "📚 Накопительные")

    @staticmethod
    def _configure_table(table: QTableWidget, *, stretch_column: int, widths: dict[int, int]) -> None:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(stretch_column, QHeaderView.ResizeMode.Stretch)
        for col, width in widths.items():
            table.setColumnWidth(col, width)

    def _controls_changed(self, *_args) -> None:
        ui_preferences.update({
            "bookmarks.overview.history_days": int(self.overview_history_combo.currentData() or 0),
            "bookmarks.dynamics.window_days": int(self.window_combo.currentData() or 30),
            "bookmarks.dynamics.mode": str(self.dynamics_mode_combo.currentData() or "growth"),
            "bookmarks.cumulative.history_days": int(self.cumulative_history_combo.currentData() or 0),
        })
        self._schedule_reload()

    def _current_request(self) -> tuple:
        window_days = max(1, int(self.window_combo.currentData() or 30))
        overview_history_days = max(0, int(self.overview_history_combo.currentData() or 0))
        dynamics_mode = str(self.dynamics_mode_combo.currentData() or "growth")
        cumulative_history_days = max(0, int(self.cumulative_history_combo.currentData() or 0))
        self._request_serial += 1
        request_id = self._request_serial
        key = (
            self._data_revision,
            window_days,
            overview_history_days,
            dynamics_mode,
            cumulative_history_days,
        )
        return (
            request_id,
            key,
            window_days,
            overview_history_days,
            dynamics_mode,
            cumulative_history_days,
        )

    def _schedule_reload(self, *_args) -> None:
        if self._closing:
            return
        self._reload_timer.start()

    def _force_reload(self, *_args) -> None:
        if self._closing:
            return
        self._data_revision += 1
        self._result_cache.clear()
        self._rendered_dynamics_table_key = None
        self._rendered_cumulative_table_key = None
        self._reload_timer.stop()
        self._begin_reload()

    def reload(self, *, force_refresh: bool = False) -> None:
        if self._closing:
            return
        if force_refresh:
            self._data_revision += 1
            self._result_cache.clear()
            self._rendered_dynamics_table_key = None
            self._rendered_cumulative_table_key = None
        self._reload_timer.stop()
        self._begin_reload()

    def _begin_reload(self) -> None:
        if self._closing:
            return
        request = self._current_request()
        request_id, key, *_rest = request
        self._latest_request_id = request_id

        cached = self._result_cache.get(key)
        if cached is not None:
            self._pending_request = None
            self._apply_payload(cached, key=key, from_cache=True)
            return

        if self._thread is not None:
            self._pending_request = request
            self.load_status.setText("Обновляю…")
            return
        self._start_request(request)

    def _start_request(self, request: tuple) -> None:
        if self._closing:
            return
        (
            request_id,
            _key,
            window_days,
            overview_history_days,
            dynamics_mode,
            cumulative_history_days,
        ) = request
        self._active_request = request
        self._completed_payload = None
        self._completed_error = ""
        self.refresh_button.setEnabled(False)
        self.load_status.setText("Обновляю в фоне…")

        thread = QThread(self)
        worker = _BookmarkPortfolioLoadWorker(
            request_id=request_id,
            project_store=self.project_store,
            window_days=window_days,
            overview_history_days=overview_history_days,
            dynamics_mode=dynamics_mode,
            cumulative_history_days=cumulative_history_days,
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
        self._completed_error = str(message or "Не удалось загрузить аналитику закладок")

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

        if active is not None and isinstance(payload, dict):
            key = active[1]
            self._result_cache[key] = payload
            while len(self._result_cache) > 6:
                oldest_key = next(iter(self._result_cache))
                self._result_cache.pop(oldest_key, None)

        pending = self._pending_request
        self._pending_request = None
        if pending is not None:
            pending_cached = self._result_cache.get(pending[1])
            if pending_cached is not None:
                self.refresh_button.setEnabled(True)
                self._apply_payload(pending_cached, key=pending[1], from_cache=True)
            else:
                self._start_request(pending)
            return

        self.refresh_button.setEnabled(True)
        if active is None or int(active[0]) != int(self._latest_request_id):
            return
        if error:
            self.load_status.setText("Ошибка")
            self.dynamics_summary.setText(f"Ошибка загрузки аналитики: {error}")
            self._log(f"[BOOKMARKS] analytics error: {error}")
            return
        if isinstance(payload, dict):
            self._apply_payload(payload, key=active[1], from_cache=False)

    def _fill_dynamics_table(self, rows: list[dict], *, window_days: int) -> None:
        recent_header = self.dynamics_table.horizontalHeaderItem(5)
        previous_header = self.dynamics_table.horizontalHeaderItem(6)
        if recent_header is not None:
            recent_header.setText(f"+{window_days}д")
        if previous_header is not None:
            previous_header.setText(f"Пред. {window_days}д")

        table = self.dynamics_table
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        try:
            table.setRowCount(len(rows))
            for row_idx, row in enumerate(rows):
                trend = row.get("trend_pct")
                if trend is None and float(row.get("recent_rate") or 0.0) > 0:
                    trend_text = "новый рост"
                    trend_sort = 1_000_000.0
                else:
                    trend_sort = float(trend or 0.0)
                    trend_text = f"{trend_sort:+.1f}%"
                values = [
                    (str(row.get("status_label") or row.get("status") or ""), str(row.get("status_code") or "")),
                    (
                        str(row.get("title_ru") or f"Проект {row.get('project_id') or ''}"),
                        str(row.get("title_ru") or "").casefold(),
                    ),
                    (str(row.get("account_login") or "—"), str(row.get("account_login") or "").casefold()),
                    (str(int(row.get("rulate_book_id") or 0)), int(row.get("rulate_book_id") or 0)),
                    (_fmt_int(row.get("total_bookmarks")), int(row.get("total_bookmarks") or 0)),
                    (_fmt_int(row.get("recent_growth")), int(row.get("recent_growth") or 0)),
                    (_fmt_int(row.get("previous_growth")), int(row.get("previous_growth") or 0)),
                    (trend_text, trend_sort),
                    (f"{float(row.get('share_pct') or 0.0):.1f}%", float(row.get("share_pct") or 0.0)),
                    (f"{int(row.get('recent_stat_days') or 0)}/{window_days}", int(row.get("recent_stat_days") or 0)),
                ]
                tooltip = (
                    f"Первый день статистики: {row.get('first_stat_date') or '—'}\n"
                    f"Последний день статистики: {row.get('last_stat_date') or '—'}\n"
                    f"Текущий темп: {float(row.get('recent_rate') or 0.0):.3f} закладок/день\n"
                    f"Предыдущий темп: {float(row.get('previous_rate') or 0.0):.3f} закладок/день\n"
                    f"К медианному темпу: {float(row.get('median_ratio') or 0.0):.2f}×"
                )
                project_id = int(row.get("project_id") or 0)
                for col, (display, sort_value) in enumerate(values):
                    item = _SortItem(str(display))
                    item.setData(_SORT_ROLE, sort_value)
                    item.setData(Qt.ItemDataRole.UserRole, project_id)
                    item.setToolTip(tooltip)
                    if col != 1:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if str(row.get("status_code") or "") == "dominant" and col in (0, 1):
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                    table.setItem(row_idx, col, item)
        finally:
            table.setSortingEnabled(True)
            table.sortItems(5, Qt.SortOrder.DescendingOrder)
            table.setUpdatesEnabled(True)

    def _fill_cumulative_table(self, rows: list[dict], *, total_bookmarks: int) -> None:
        table = self.cumulative_table
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        try:
            table.setRowCount(len(rows))
            denominator = max(0, int(total_bookmarks or 0))
            for row_idx, row in enumerate(rows):
                total = int(row.get("total_bookmarks") or 0)
                share = (total / denominator * 100.0) if denominator > 0 else 0.0
                values = [
                    (
                        str(row.get("title_ru") or f"Проект {row.get('project_id') or ''}"),
                        str(row.get("title_ru") or "").casefold(),
                    ),
                    (str(row.get("account_login") or "—"), str(row.get("account_login") or "").casefold()),
                    (str(int(row.get("rulate_book_id") or 0)), int(row.get("rulate_book_id") or 0)),
                    (_fmt_int(total), total),
                    (f"{share:.2f}%", share),
                    (str(row.get("last_stat_date") or "—"), str(row.get("last_stat_date") or "")),
                ]
                project_id = int(row.get("project_id") or 0)
                for col, (display, sort_value) in enumerate(values):
                    item = _SortItem(str(display))
                    item.setData(_SORT_ROLE, sort_value)
                    item.setData(Qt.ItemDataRole.UserRole, project_id)
                    if col != 0:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    table.setItem(row_idx, col, item)
        finally:
            table.setSortingEnabled(True)
            table.sortItems(3, Qt.SortOrder.DescendingOrder)
            table.setUpdatesEnabled(True)

    @staticmethod
    def _period_label(days: int) -> str:
        if days <= 0:
            return "за всё время"
        if days == 365:
            return "за 1 год"
        return f"за {days} дней"

    def _apply_payload(self, payload: dict, *, key: tuple, from_cache: bool) -> None:
        render_started = perf_counter()
        if payload.get("empty"):
            self.overview_chart.clear("Нет сохранённой статистики закладок")
            self.dynamics_chart.clear("Нет сохранённой статистики закладок")
            self.cumulative_chart.clear("Нет сохранённой статистики закладок")
            self.dynamics_table.setRowCount(0)
            self.cumulative_table.setRowCount(0)
            self.load_status.setText("Нет данных")
            self._loaded_once = True
            return

        max_date = str(payload.get("max_date") or "")
        window_days = max(1, int(payload.get("window_days") or 30))
        overview_history_days = max(0, int(payload.get("overview_history_days") or 0))
        cumulative_history_days = max(0, int(payload.get("cumulative_history_days") or 0))
        rows = list(payload.get("rows") or [])
        analysis = dict(payload.get("analysis") or {})
        total_bookmarks = int(payload.get("total_bookmarks") or 0)

        # Общий рост.
        self.overview_chart.set_points(
            list(payload.get("overview_points") or []),
            title="Общий накопительный рост всех книг",
            y_label="Всего закладок",
        )
        self.overview_chart.set_ad_periods([])
        overview_growth = int(payload.get("overview_growth") or 0)
        overview_days = max(1, int(payload.get("overview_calendar_days") or 1))
        overview_books_with_growth = int(payload.get("overview_books_with_growth") or 0)
        self.kpi_total.setText(f"<b>Всего закладок</b><br><span style='font-size:18pt'>{_fmt_int(total_bookmarks)}</span>")
        self.kpi_growth.setText(
            f"<b>Прирост {self._period_label(overview_history_days)}</b><br>"
            f"<span style='font-size:18pt'>+{_fmt_int(overview_growth)}</span>"
        )
        self.kpi_daily.setText(
            f"<b>Средний прирост / день</b><br>"
            f"<span style='font-size:18pt'>+{overview_growth / overview_days:.1f}</span>"
        )
        self.kpi_books.setText(
            f"<b>Книг с ростом</b><br>"
            f"<span style='font-size:18pt'>{_fmt_int(overview_books_with_growth)} / {_fmt_int(len(rows))}</span>"
        )

        # Динамика книг.
        self.dynamics_chart.set_points(
            list(payload.get("dynamics_points") or []),
            title=str(payload.get("dynamics_title") or "Динамика книг"),
            y_label=f"Прирост за {window_days} дней",
        )
        self.dynamics_chart.set_ad_periods([])
        self.dynamics_summary.setText(
            f"Срез на {max_date}: за {window_days} дней +{_fmt_int(analysis.get('portfolio_growth'))} закладок · "
            f"книг с ростом: {int(analysis.get('books_with_growth') or 0)} · "
            f"🔥 доминируют: {int(analysis.get('dominant_count') or 0)} · "
            f"🟢 быстро растут: {int(analysis.get('fast_count') or 0)} · "
            f"⚪ стабильно: {int(analysis.get('stable_count') or 0)} · "
            f"🟠 замедляются: {int(analysis.get('slowing_count') or 0)} · "
            f"🔴 отстают: {int(analysis.get('lagging_count') or 0)} · "
            f"⚫ мало данных: {int(analysis.get('insufficient_count') or 0)}"
        )
        dynamics_table_key = (key[0], max_date, window_days)
        if self._rendered_dynamics_table_key != dynamics_table_key:
            self._fill_dynamics_table(rows, window_days=window_days)
            self._rendered_dynamics_table_key = dynamics_table_key

        # Накопительные лидеры.
        self.cumulative_chart.set_points(
            list(payload.get("cumulative_points") or []),
            title="ТОП-12 книг по накопленным закладкам",
            y_label="Всего закладок",
        )
        self.cumulative_chart.set_ad_periods([])
        self.cumulative_summary.setText(
            f"На {max_date}: {_fmt_int(total_bookmarks)} закладок по {_fmt_int(len(rows))} книгам. "
            f"График показывает абсолютный итог {self._period_label(cumulative_history_days)}; "
            "текущий темп роста оценивается отдельно на вкладке «Динамика книг»."
        )
        cumulative_rows = list(payload.get("cumulative_rows") or [])
        cumulative_table_key = (key[0], max_date, total_bookmarks)
        if self._rendered_cumulative_table_key != cumulative_table_key:
            self._fill_cumulative_table(cumulative_rows, total_bookmarks=total_bookmarks)
            self._rendered_cumulative_table_key = cumulative_table_key

        self.load_status.setText(f"Данные на {max_date}")
        self._loaded_once = True
        self.refresh_button.setEnabled(True)
        self._log(
            f"[PERF] bookmark.portfolio.window: worker={float(payload.get('elapsed_ms') or 0.0):.1f} ms | "
            f"render={(perf_counter() - render_started) * 1000:.1f} ms | "
            f"projects={len(rows)} window={window_days} cache={int(from_cache)}"
        )

    def shutdown(self) -> None:
        self._closing = True
        self._reload_timer.stop()
        self._pending_request = None
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(10000)
        self._thread = None
        self._worker = None

    def resume(self) -> None:
        self._closing = False


class BookmarkPortfolioWindow(QMainWindow):
    """Top-level cumulative bookmark analytics window."""

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        log_fn: Callable[[str], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Закладки — рост и динамика книг")
        self.setMinimumSize(1050, 700)
        self.resize(1500, 920)
        self.bookmark_widget = BookmarkPortfolioWidget(
            project_store=project_store,
            log_fn=log_fn,
            parent=self,
        )
        self.setCentralWidget(self.bookmark_widget)

    def reload(self, *, force_refresh: bool = False) -> None:
        self.bookmark_widget.reload(force_refresh=force_refresh)

    def showEvent(self, event) -> None:
        self.bookmark_widget.resume()
        super().showEvent(event)

    def closeEvent(self, event) -> None:
        self.bookmark_widget.shutdown()
        super().closeEvent(event)


__all__ = [name for name in globals() if not name.startswith('__')]
