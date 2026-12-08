from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.statistics.ui.chart import StatisticsChartWidget


def _fmt_int(value) -> str:
    try:
        return f"{int(value or 0):,}".replace(",", " ")
    except Exception:
        return "0"


def _fmt_money(value) -> str:
    try:
        number = float(value or 0.0)
    except Exception:
        number = 0.0
    return f"{number:,.2f}".replace(",", " ")


def _fmt_tokens(value) -> str:
    try:
        number = int(value or 0)
    except Exception:
        number = 0
    if number >= 1_000_000:
        return f"{number / 1_000_000:.2f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}k"
    return str(number)


def build_cumulative_bookmark_points(rows: list[dict]) -> list[dict]:
    """Convert persisted daily bookmark increments into an all-time running total."""
    ordered = sorted(
        (dict(row) for row in (rows or []) if str(row.get("stat_date") or "").strip()),
        key=lambda row: str(row.get("stat_date") or ""),
    )
    total = 0
    points: list[dict] = []
    for row in ordered:
        total += max(0, int(row.get("bookmarks") or 0))
        points.append(
            {
                "stat_date": str(row.get("stat_date") or ""),
                "series": "Всего закладок",
                "value": float(total),
                "bookmarks_new": max(0, int(row.get("bookmarks") or 0)),
                "bookmarks_total": total,
            }
        )
    return points


class ProjectStatisticsWidget(QWidget):
    """Lazy statistics view scoped to exactly one project/book."""

    def __init__(self, *, project_store: ProjectStore, project_id: int = 0, parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self._project_id = int(project_id or 0)
        self._loaded_project_id = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        self.scope_label = QLabel("Статистика книги")
        font = self.scope_label.font()
        font.setBold(True)
        self.scope_label.setFont(font)
        toolbar.addWidget(self.scope_label)
        toolbar.addStretch(1)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(self.reload)
        toolbar.addWidget(self.refresh_button)
        root.addLayout(toolbar)

        summary_splitter = QSplitter(Qt.Orientation.Horizontal)
        summary_splitter.setChildrenCollapsible(False)

        sales_group = QGroupBox("Rulate")
        sales_form = QFormLayout(sales_group)
        self.income_today_label = QLabel("—")
        self.income_7d_label = QLabel("—")
        self.income_30d_label = QLabel("—")
        self.income_all_label = QLabel("—")
        self.views_30d_label = QLabel("—")
        self.bookmarks_total_label = QLabel("—")
        self.purchases_30d_label = QLabel("—")
        self.subscriptions_30d_label = QLabel("—")
        sales_form.addRow("Доход сегодня:", self.income_today_label)
        sales_form.addRow("Доход 7 дней:", self.income_7d_label)
        sales_form.addRow("Доход 30 дней:", self.income_30d_label)
        sales_form.addRow("Доход всего:", self.income_all_label)
        sales_form.addRow("Просмотры 30 дней:", self.views_30d_label)
        sales_form.addRow("Закладки всего:", self.bookmarks_total_label)
        sales_form.addRow("Покупки 30 дней:", self.purchases_30d_label)
        sales_form.addRow("Подписки 30 дней:", self.subscriptions_30d_label)
        summary_splitter.addWidget(sales_group)

        tech_group = QGroupBox("API и публикация")
        tech_form = QFormLayout(tech_group)
        self.api_requests_label = QLabel("—")
        self.api_tokens_label = QLabel("—")
        self.rulate_chapters_label = QLabel("—")
        self.delayed_chapters_label = QLabel("—")
        self.last_stat_date_label = QLabel("—")
        self.last_sync_label = QLabel("—")
        self.sync_error_label = QLabel("—")
        self.sync_error_label.setWordWrap(True)
        tech_form.addRow("API запросов:", self.api_requests_label)
        tech_form.addRow("API токенов:", self.api_tokens_label)
        tech_form.addRow("Глав на Rulate:", self.rulate_chapters_label)
        tech_form.addRow("Отложено глав:", self.delayed_chapters_label)
        tech_form.addRow("Последняя дата статистики:", self.last_stat_date_label)
        tech_form.addRow("Последняя синхронизация:", self.last_sync_label)
        tech_form.addRow("Ошибка синхронизации:", self.sync_error_label)
        summary_splitter.addWidget(tech_group)
        summary_splitter.setStretchFactor(0, 1)
        summary_splitter.setStretchFactor(1, 1)
        root.addWidget(summary_splitter)

        self.details_tabs = QTabWidget()
        root.addWidget(self.details_tabs, 1)

        self.daily_table = QTableWidget(0, 10)
        self.daily_table.setHorizontalHeaderLabels([
            "Дата", "Просмотры", "Лайки", "Спасибо", "Закладки", "Доход",
            "Поддержка автора", "Покупки", "Подписки", "Аудио",
        ])
        self.daily_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.daily_table.setAlternatingRowColors(True)
        self.daily_table.verticalHeader().setVisible(False)
        daily_header = self.daily_table.horizontalHeader()
        daily_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        daily_header.resizeSection(0, 105)
        for col in range(1, self.daily_table.columnCount()):
            daily_header.resizeSection(col, 95)
        self.details_tabs.addTab(self.daily_table, "По дням")

        bookmark_page = QWidget()
        bookmark_root = QVBoxLayout(bookmark_page)
        bookmark_root.setContentsMargins(0, 0, 0, 0)
        bookmark_root.setSpacing(6)
        self.bookmark_hint = QLabel(
            "Накопительный итог считается по сохранённой дневной истории: "
            "к каждому дню прибавляется число новых закладок за этот день."
        )
        self.bookmark_hint.setWordWrap(True)
        bookmark_root.addWidget(self.bookmark_hint)

        bookmark_splitter = QSplitter(Qt.Orientation.Horizontal)
        bookmark_splitter.setChildrenCollapsible(False)
        self.bookmark_chart = StatisticsChartWidget()
        self.bookmark_chart.setMinimumHeight(340)
        bookmark_splitter.addWidget(self.bookmark_chart)

        self.bookmark_table = QTableWidget(0, 3)
        self.bookmark_table.setHorizontalHeaderLabels(["Дата", "+ закладок", "Всего закладок"])
        self.bookmark_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bookmark_table.setAlternatingRowColors(True)
        self.bookmark_table.verticalHeader().setVisible(False)
        self.bookmark_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.bookmark_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.bookmark_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        bookmark_splitter.addWidget(self.bookmark_table)
        bookmark_splitter.setStretchFactor(0, 3)
        bookmark_splitter.setStretchFactor(1, 1)
        bookmark_root.addWidget(bookmark_splitter, 1)
        self.details_tabs.addTab(bookmark_page, "Закладки накопительно")

        self.status_label = QLabel("Откройте вкладку, чтобы загрузить статистику книги")
        root.addWidget(self.status_label)

    @property
    def project_id(self) -> int:
        return self._project_id

    def set_project_id(self, project_id: int) -> None:
        pid = int(project_id or 0)
        if pid == self._project_id:
            return
        self._project_id = pid
        self._loaded_project_id = 0
        self._clear()

    def mark_dirty(self) -> None:
        self._loaded_project_id = 0

    def reload(self) -> None:
        project_id = int(self._project_id or 0)
        if project_id <= 0:
            self._clear()
            return

        project = self.project_store.get_project(project_id) or {}
        title = str(project.get("title_ru") or f"Проект {project_id}")
        rulate_id = int(project.get("rulate_book_id") or 0)
        self.scope_label.setText(f"{title} · Rulate ID {rulate_id}" if rulate_id else title)

        summary = self.project_store.get_project_statistics_summary(project_id)
        # One bounded all-time read feeds both the daily table and the cumulative bookmark chart.
        daily = self.project_store.list_rulate_daily_stats(project_id, limit=20000)
        bookmark_points = build_cumulative_bookmark_points(daily)
        bookmarks_total = int(bookmark_points[-1]["bookmarks_total"]) if bookmark_points else 0

        self.income_today_label.setText(_fmt_money(summary.get("income_today")))
        self.income_7d_label.setText(_fmt_money(summary.get("income_7d")))
        self.income_30d_label.setText(_fmt_money(summary.get("income_30d")))
        self.income_all_label.setText(_fmt_money(summary.get("income_all")))
        self.views_30d_label.setText(_fmt_int(summary.get("views_30d")))
        self.bookmarks_total_label.setText(_fmt_int(bookmarks_total))
        self.purchases_30d_label.setText(_fmt_int(summary.get("purchases_30d")))
        self.subscriptions_30d_label.setText(_fmt_int(summary.get("subscriptions_30d")))
        self.api_requests_label.setText(_fmt_int(summary.get("api_requests")))
        self.api_tokens_label.setText(_fmt_tokens(summary.get("api_total_tokens")))
        self.rulate_chapters_label.setText(_fmt_int(summary.get("rulate_chapters")))
        self.delayed_chapters_label.setText(_fmt_int(summary.get("delayed_chapters")))
        self.last_stat_date_label.setText(str(summary.get("last_stat_date") or "—"))
        self.last_sync_label.setText(str(summary.get("last_synced_at") or "—").replace("T", " ")[:19])
        self.sync_error_label.setText(str(summary.get("last_error") or "—"))

        self._fill_daily_table(daily)
        self._fill_bookmarks(bookmark_points)
        self._loaded_project_id = project_id
        self.status_label.setText(
            f"Дней статистики: {_fmt_int(len(daily))} · накоплено закладок: {_fmt_int(bookmarks_total)}"
        )

    def ensure_loaded(self) -> None:
        if self._loaded_project_id != self._project_id:
            self.reload()

    def _fill_daily_table(self, daily: list[dict]) -> None:
        self.daily_table.setUpdatesEnabled(False)
        try:
            self.daily_table.setRowCount(len(daily))
            for row_idx, row in enumerate(daily):
                values = [
                    row.get("stat_date"), row.get("views"), row.get("likes"), row.get("thanks"), row.get("bookmarks"),
                    _fmt_money(row.get("income")), _fmt_money(row.get("author_support")), row.get("purchases"),
                    row.get("subscriptions"), row.get("audio"),
                ]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(str(value if value not in (None, "") else "0"))
                    if col > 0:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.daily_table.setItem(row_idx, col, item)
        finally:
            self.daily_table.setUpdatesEnabled(True)

    def _fill_bookmarks(self, points: list[dict]) -> None:
        self.bookmark_chart.set_points(
            points,
            title="Накопительное количество закладок",
            y_label="Всего закладок",
        )
        newest_first = list(reversed(points))
        self.bookmark_table.setUpdatesEnabled(False)
        try:
            self.bookmark_table.setRowCount(len(newest_first))
            for row_idx, point in enumerate(newest_first):
                values = [
                    str(point.get("stat_date") or ""),
                    _fmt_int(point.get("bookmarks_new")),
                    _fmt_int(point.get("bookmarks_total")),
                ]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(str(value))
                    if col > 0:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.bookmark_table.setItem(row_idx, col, item)
        finally:
            self.bookmark_table.setUpdatesEnabled(True)

    def _clear(self) -> None:
        self.scope_label.setText("Статистика книги")
        for label in (
            self.income_today_label, self.income_7d_label, self.income_30d_label, self.income_all_label,
            self.views_30d_label, self.bookmarks_total_label, self.purchases_30d_label, self.subscriptions_30d_label,
            self.api_requests_label, self.api_tokens_label, self.rulate_chapters_label, self.delayed_chapters_label,
            self.last_stat_date_label, self.last_sync_label, self.sync_error_label,
        ):
            label.setText("—")
        self.daily_table.setRowCount(0)
        self.bookmark_table.setRowCount(0)
        self.bookmark_chart.clear("Нет сохранённой статистики по этой книге")
        self.status_label.setText("Нет данных")
