from __future__ import annotations

from datetime import datetime, timedelta
from time import perf_counter

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QMessageBox, QTableWidgetItem

from full_cycle_app.statistics.bookmarks import enrich_bookmark_dynamics

from .formatting import _SORT_ROLE, _SummarySortItem, _fmt_int, _fmt_money, _fmt_tokens

class SummaryStatisticsWidgetMixin:
    def _load_daily_details(self, project_id: int) -> None:
        daily = self.project_store.list_rulate_daily_stats(project_id, limit=5000)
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
        self._daily_loaded_project_id = project_id

    def _load_api_details(self, project_id: int) -> None:
        api_summary = self.project_store.get_project_api_usage_summary(project_id)
        self.api_summary.setText(
            "API: "
            f"сессий {_fmt_int(api_summary.get('sessions'))} · "
            f"запросов {_fmt_int(api_summary.get('provider_requests'))} · "
            f"input {_fmt_tokens(api_summary.get('input_tokens'))} · "
            f"output {_fmt_tokens(api_summary.get('output_tokens'))} · "
            f"всего {_fmt_tokens(api_summary.get('total_tokens'))}"
        )
        api_rows = self.project_store.list_project_api_usage(project_id, limit=500)
        self.api_table.setUpdatesEnabled(False)
        try:
            self.api_table.setRowCount(len(api_rows))
            for row_idx, row in enumerate(api_rows):
                values = [
                    str(row.get("created_at") or ""), str(row.get("operation") or ""), str(row.get("model") or ""),
                    row.get("chapter_count"), row.get("provider_requests"), row.get("request_attempts"),
                    _fmt_tokens(row.get("input_tokens")), _fmt_tokens(row.get("output_tokens")), _fmt_tokens(row.get("total_tokens")),
                ]
                for col, value in enumerate(values):
                    self.api_table.setItem(row_idx, col, QTableWidgetItem(str(value)))
        finally:
            self.api_table.setUpdatesEnabled(True)
        self._api_loaded_project_id = project_id

    def _load_publication_details(self, project_id: int) -> None:
        pub_rows = self.project_store.list_rulate_chapter_metadata(project_id)
        delayed = sum(1 for row in pub_rows if bool(row.get("is_delayed")))
        delayed_dates = [str(row.get("scheduled_at") or "") for row in pub_rows if str(row.get("scheduled_at") or "").strip()]
        delayed_until = max(delayed_dates) if delayed_dates else ""
        delayed_label = delayed_until.replace("T", " ")[:16] if delayed_until else "—"
        self.publication_summary.setText(
            f"Публикации: глав {len(pub_rows)} · отложено {delayed} · запас до {delayed_label}"
        )
        self.publication_table.setUpdatesEnabled(False)
        try:
            self.publication_table.setRowCount(len(pub_rows))
            for row_idx, row in enumerate(pub_rows):
                scheduled = str(row.get("scheduled_at") or "")
                values = [
                    row.get("chapter_number") or row.get("toc_order") or "",
                    str(row.get("chapter_title") or ""),
                    "Да" if bool(row.get("is_paid")) else "Нет",
                    "Да" if bool(row.get("is_delayed")) else "Нет",
                    scheduled.replace("T", " ")[:16] if scheduled else "",
                ]
                for col, value in enumerate(values):
                    self.publication_table.setItem(row_idx, col, QTableWidgetItem(str(value)))
        finally:
            self.publication_table.setUpdatesEnabled(True)
        self._publication_loaded_project_id = project_id

    def _clear_details(self) -> None:
        self._detail_project_id = 0
        self._daily_loaded_project_id = 0
        self._api_loaded_project_id = 0
        self._publication_loaded_project_id = 0
        self.daily_table.setRowCount(0)
        self.api_table.setRowCount(0)
        self.publication_table.setRowCount(0)
        self.api_summary.setText("API: —")
        self.publication_summary.setText("Публикации: —")

    def _graph_project_ids(self) -> list[int]:
        scope = str(self.graph_scope.currentData() or "checked")
        if scope == "all_accounts":
            return self.project_store.list_project_ids()
        if scope == "all":
            out: list[int] = []
            for row in range(self.summary_table.rowCount()):
                item = self.summary_table.item(row, self.COL_CHECK)
                pid = int(item.data(Qt.ItemDataRole.UserRole) or 0) if item is not None else 0
                if pid > 0:
                    out.append(pid)
            return out
        return self._checked_project_ids()

    def _set_graph_days(self, days: int) -> None:
        days = max(1, int(days or 1))
        self.graph_end.setDate(QDate.currentDate())
        self.graph_start.setDate(QDate.currentDate().addDays(-(days - 1)))
        self._build_graph()

    def _set_graph_all_dates(self) -> None:
        project_ids = self._graph_project_ids()
        if str(self.graph_metric.currentData() or "") == "rulate_id_growth":
            bounds = self.project_store.get_rulate_id_growth_date_bounds(project_ids)
        else:
            bounds = self.project_store.get_rulate_stats_date_bounds(project_ids)
        min_date = str(bounds.get("min_date") or "").strip()
        max_date = str(bounds.get("max_date") or "").strip()
        if min_date:
            qd = QDate.fromString(min_date, "yyyy-MM-dd")
            if qd.isValid():
                self.graph_start.setDate(qd)
        if max_date:
            qd = QDate.fromString(max_date, "yyyy-MM-dd")
            if qd.isValid():
                self.graph_end.setDate(qd)
        self._build_graph()

    def _on_graph_metric_changed(self) -> None:
        growth = str(self.graph_metric.currentData() or "") == "rulate_id_growth"
        self.graph_mode.setEnabled(not growth)

    def _build_graph(self) -> None:
        project_ids = self._graph_project_ids()
        if not project_ids:
            self.graph_chart.clear("Отметьте книги или выберите все книги аккаунта / всех аккаунтов")
            self.graph_summary.setText("Нет выбранных книг")
            return
        start = self.graph_start.date().toString("yyyy-MM-dd")
        end = self.graph_end.date().toString("yyyy-MM-dd")
        if end < start:
            self.graph_chart.clear("Некорректный диапазон дат")
            self.graph_summary.setText("Дата окончания раньше даты начала")
            return
        metric = str(self.graph_metric.currentData() or "income")
        metric_label = self.graph_metric.currentText()
        if metric == "rulate_id_growth":
            points = self.project_store.get_rulate_id_growth_points(
                project_ids, start_date=start, end_date=end
            )
            self.graph_chart.set_points(points, title="Рост каталога Rulate: дата → ID книги", y_label="Rulate ID")
            self.graph_chart.set_ad_periods([])
            if len(points) >= 2:
                first, last = points[0], points[-1]
                d1 = datetime.strptime(str(first.get("stat_date")), "%Y-%m-%d").date()
                d2 = datetime.strptime(str(last.get("stat_date")), "%Y-%m-%d").date()
                days = max(1, (d2 - d1).days)
                delta = max(0, int(last.get("rulate_book_id") or 0) - int(first.get("rulate_book_id") or 0))
                per_day = delta / days
                self.graph_summary.setText(
                    f"Точек: {len(points)} · период: {days} дн. · ΔID ≈ {delta:,} · "
                    f"темп ≈ {per_day:.1f} книг/день · ≈ {per_day * 7:.0f}/неделю".replace(",", " ")
                )
            elif points:
                self.graph_summary.setText("Для оценки темпа нужно минимум две книги с известной датой")
            else:
                self.graph_summary.setText("Нет книг с известной датой создания/первой статистики")
            return

        aggregate = str(self.graph_mode.currentData() or "aggregate") == "aggregate"
        if not aggregate and len(project_ids) > 30:
            QMessageBox.information(
                self, "График", "Для режима «По книгам» выберите не больше 30 книг. Для всех используйте «Сумма»."
            )
            return
        points = self.project_store.get_rulate_stats_chart_series(
            project_ids, metric=metric, start_date=start, end_date=end, aggregate=aggregate
        )
        scope = "сумма" if aggregate else "по книгам"
        self.graph_chart.set_points(points, title=f"{metric_label} · {scope}", y_label=metric_label)
        ad_periods = self.project_store.list_rulate_ad_campaign_periods(
            project_ids, start_date=start, end_date=end
        )
        self.graph_chart.set_ad_periods(ad_periods)
        total = sum(float(item.get("value") or 0) for item in points)
        self.graph_summary.setText(
            f"Книг: {len(project_ids)} · точек: {len(points)} · диапазон {start} — {end} · "
            f"рекламных периодов: {len(ad_periods)} · "
            f"сумма значений: {_fmt_money(total) if metric in {'income', 'author_support'} else _fmt_int(total)}"
        )

    def _mark_bookmark_portfolio_dirty(self, *_args) -> None:
        self._bookmark_portfolio_dirty = True
        if self.details_tabs.currentIndex() == getattr(self, "_bookmark_portfolio_tab_index", -1):
            self._reload_bookmark_portfolio()

    def _reload_bookmark_portfolio(self) -> None:
        started = perf_counter()
        bounds = self.project_store.get_rulate_bookmark_portfolio_date_bounds()
        min_date = str(bounds.get("min_date") or "").strip()
        max_date = str(bounds.get("max_date") or "").strip()
        if not max_date:
            self.bookmark_portfolio_chart.clear("Нет сохранённой статистики закладок")
            self.bookmark_dynamics_table.setRowCount(0)
            self.bookmark_portfolio_summary.setText("Нет сохранённой статистики закладок по книгам Rulate")
            self._bookmark_portfolio_dirty = False
            self._bookmark_portfolio_analysis = {}
            return

        window_days = max(1, int(self.bookmark_window_combo.currentData() or 30))
        raw_rows = self.project_store.get_rulate_bookmark_dynamics(
            end_date=max_date, window_days=window_days
        )
        analysis = enrich_bookmark_dynamics(raw_rows, window_days=window_days, min_observed_days=7)
        self._bookmark_portfolio_analysis = analysis
        rows = list(analysis.get("rows") or [])

        history_days = max(0, int(self.bookmark_history_combo.currentData() or 0))
        chart_start = ""
        if history_days > 0:
            end_dt = datetime.strptime(max_date, "%Y-%m-%d").date()
            chart_start = (end_dt - timedelta(days=history_days - 1)).isoformat()
        elif min_date:
            chart_start = min_date

        chart_mode = str(self.bookmark_chart_mode.currentData() or "aggregate")
        if chart_mode == "aggregate":
            points = self.project_store.get_rulate_cumulative_bookmark_portfolio_series(
                start_date=chart_start, end_date=max_date, aggregate=True
            )
            self.bookmark_portfolio_chart.set_points(
                points,
                title="Накопительные закладки · все книги всех аккаунтов",
                y_label="Всего закладок",
            )
        else:
            if chart_mode == "growth":
                ranked = sorted(
                    rows,
                    key=lambda row: (int(row.get("recent_growth") or 0), int(row.get("total_bookmarks") or 0)),
                    reverse=True,
                )
                chart_title = f"ТОП-12 по приросту закладок за {window_days} дней"
            else:
                ranked = sorted(rows, key=lambda row: int(row.get("total_bookmarks") or 0), reverse=True)
                chart_title = "ТОП-12 по накопленным закладкам"
            top_ids = [int(row.get("project_id") or 0) for row in ranked[:12] if int(row.get("project_id") or 0) > 0]
            points = self.project_store.get_rulate_cumulative_bookmark_portfolio_series(
                start_date=chart_start, end_date=max_date, project_ids=top_ids, aggregate=False
            )
            self.bookmark_portfolio_chart.set_points(points, title=chart_title, y_label="Всего закладок")
        self.bookmark_portfolio_chart.set_ad_periods([])

        recent_header = self.bookmark_dynamics_table.horizontalHeaderItem(5)
        previous_header = self.bookmark_dynamics_table.horizontalHeaderItem(6)
        if recent_header is not None:
            recent_header.setText(f"+{window_days}д")
        if previous_header is not None:
            previous_header.setText(f"+пред.{window_days}д")

        self.bookmark_dynamics_table.setUpdatesEnabled(False)
        self.bookmark_dynamics_table.setSortingEnabled(False)
        try:
            self.bookmark_dynamics_table.setRowCount(len(rows))
            for row_idx, row in enumerate(rows):
                trend = row.get("trend_pct")
                if trend is None and float(row.get("recent_rate") or 0.0) > 0:
                    trend_text = "новый рост"
                    trend_sort = float("inf")
                else:
                    trend_sort = float(trend or 0.0)
                    trend_text = f"{trend_sort:+.1f}%"
                ratio = float(row.get("median_ratio") or 0.0)
                ratio_text = "∞" if ratio == float("inf") else f"{ratio:.2f}×"
                values = [
                    (str(row.get("status") or ""), str(row.get("status") or "")),
                    (str(row.get("title_ru") or f"Проект {row.get('project_id') or ''}"), str(row.get("title_ru") or "").casefold()),
                    (str(row.get("account_login") or "—"), str(row.get("account_login") or "").casefold()),
                    (str(int(row.get("rulate_book_id") or 0)), int(row.get("rulate_book_id") or 0)),
                    (_fmt_int(row.get("total_bookmarks")), int(row.get("total_bookmarks") or 0)),
                    (_fmt_int(row.get("recent_growth")), int(row.get("recent_growth") or 0)),
                    (_fmt_int(row.get("previous_growth")), int(row.get("previous_growth") or 0)),
                    (f"{float(row.get('recent_rate') or 0.0):.2f}", float(row.get("recent_rate") or 0.0)),
                    (trend_text, trend_sort),
                    (ratio_text, ratio),
                    (f"{float(row.get('share_pct') or 0.0):.1f}%", float(row.get("share_pct") or 0.0)),
                    (f"{int(row.get('recent_stat_days') or 0)}/{window_days}", int(row.get("recent_stat_days") or 0)),
                ]
                status = str(row.get("status") or "")
                tooltip = (
                    f"Последний день статистики: {row.get('last_stat_date') or '—'}\n"
                    f"Первый день статистики: {row.get('first_stat_date') or '—'}\n"
                    f"Темп сейчас: {float(row.get('recent_rate') or 0.0):.3f} закладок/день\n"
                    f"Темп предыдущего периода: {float(row.get('previous_rate') or 0.0):.3f} закладок/день"
                )
                for col, (display, sort_value) in enumerate(values):
                    item = _SummarySortItem(str(display))
                    item.setData(_SORT_ROLE, sort_value)
                    item.setData(Qt.ItemDataRole.UserRole, int(row.get("project_id") or 0))
                    item.setToolTip(tooltip)
                    if col != 1:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if status == "Доминирует" and col in (0, 1):
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                    self.bookmark_dynamics_table.setItem(row_idx, col, item)
        finally:
            self.bookmark_dynamics_table.setSortingEnabled(True)
            self.bookmark_dynamics_table.sortItems(5, Qt.SortOrder.DescendingOrder)
            self.bookmark_dynamics_table.setUpdatesEnabled(True)

        median_rate = float(analysis.get("median_rate") or 0.0)
        portfolio_growth = int(analysis.get("portfolio_growth") or 0)
        self.bookmark_portfolio_summary.setText(
            f"Срез на {max_date} · книг: {len(rows)} · прирост за {window_days}д: {_fmt_int(portfolio_growth)} · "
            f"медианный темп: {median_rate:.2f}/день · "
            f"доминируют: {int(analysis.get('dominant_count') or 0)} · "
            f"средние: {int(analysis.get('average_count') or 0)} · "
            f"отстают: {int(analysis.get('lagging_count') or 0)} · "
            f"мало данных: {int(analysis.get('insufficient_count') or 0)}"
        )
        self._bookmark_portfolio_dirty = False
        self._log(
            f"[PERF] bookmark.portfolio: {(perf_counter() - started) * 1000:.1f} ms | "
            f"projects={len(rows)} window={window_days}"
        )

