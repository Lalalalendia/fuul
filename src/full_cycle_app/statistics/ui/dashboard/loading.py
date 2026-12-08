from __future__ import annotations

from time import perf_counter

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QTableWidgetItem

from full_cycle_app.ui.preferences import ui_preferences

from .formatting import _SORT_ROLE, _SummarySortItem, _fmt_int, _fmt_money, _fmt_tokens

class LoadingStatisticsWidgetMixin:
    def refresh_accounts(self, preferred_account_id: int | None = None) -> None:
        current = preferred_account_id
        if current is None:
            current = int(self.account_combo.currentData() or 0) if self.account_combo.count() else 0
        accounts = self.project_store.list_accounts()
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in accounts:
            aid = int(account.get("id") or 0)
            login = str(account.get("login") or f"Аккаунт {aid}")
            self.account_combo.addItem(login, aid)
        if self.account_combo.count():
            target = self.account_combo.findData(int(current or 0))
            self.account_combo.setCurrentIndex(target if target >= 0 else 0)
        self.account_combo.blockSignals(False)
        self.reload_summaries()

    def reload_summaries(self) -> None:
        started = perf_counter()
        account_id = int(self.account_combo.currentData() or 0)
        self._summary_loading = True
        self._ad_history_dirty = True
        self._ad_analytics_dirty = True
        self._bookmark_portfolio_dirty = True
        self.summary_table.setRowCount(0)
        if account_id <= 0:
            self._summary_loading = False
            self._clear_details()
            return
        rows = self.project_store.list_account_statistics_summary(account_id)
        checked_key = f"statistics.checked_projects.{account_id}"
        has_saved_checks = ui_preferences.has(checked_key)
        saved_checked_ids = ui_preferences.get_int_set(checked_key) if has_saved_checks else set()
        for row_idx, project in enumerate(rows):
            self.summary_table.insertRow(row_idx)
            project_id = int(project.get("id") or 0)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            if has_saved_checks:
                should_check = project_id in saved_checked_ids
            else:
                should_check = str(project.get("lifecycle_status") or "active") == "active"
            check.setCheckState(Qt.CheckState.Checked if should_check else Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, project_id)
            self.summary_table.setItem(row_idx, self.COL_CHECK, check)

            raw_values = {
                self.COL_PROJECT: str(project.get("title_ru") or f"Проект {project_id}"),
                self.COL_RULATE: int(project.get("rulate_book_id") or 0),
                self.COL_TODAY: float(project.get("income_today") or 0.0),
                self.COL_7D: float(project.get("income_7d") or 0.0),
                self.COL_30D: float(project.get("income_30d") or 0.0),
                self.COL_ALL: float(project.get("income_all") or 0.0),
                self.COL_VIEWS: int(project.get("views_30d") or 0),
                self.COL_PURCHASES: int(project.get("purchases_30d") or 0),
                self.COL_SUBSCRIPTIONS: int(project.get("subscriptions_30d") or 0),
                self.COL_API_REQUESTS: int(project.get("api_requests") or 0),
                self.COL_API_TOKENS: int(project.get("api_total_tokens") or 0),
                self.COL_LAST_DATE: str(project.get("last_stat_date") or ""),
            }
            display_values = {
                self.COL_PROJECT: raw_values[self.COL_PROJECT],
                self.COL_RULATE: str(raw_values[self.COL_RULATE]),
                self.COL_TODAY: _fmt_money(raw_values[self.COL_TODAY]),
                self.COL_7D: _fmt_money(raw_values[self.COL_7D]),
                self.COL_30D: _fmt_money(raw_values[self.COL_30D]),
                self.COL_ALL: _fmt_money(raw_values[self.COL_ALL]),
                self.COL_VIEWS: _fmt_int(raw_values[self.COL_VIEWS]),
                self.COL_PURCHASES: _fmt_int(raw_values[self.COL_PURCHASES]),
                self.COL_SUBSCRIPTIONS: _fmt_int(raw_values[self.COL_SUBSCRIPTIONS]),
                self.COL_API_REQUESTS: _fmt_int(raw_values[self.COL_API_REQUESTS]),
                self.COL_API_TOKENS: _fmt_tokens(raw_values[self.COL_API_TOKENS]),
                self.COL_LAST_DATE: raw_values[self.COL_LAST_DATE] or "—",
            }
            for col, text in display_values.items():
                item = _SummarySortItem(str(text))
                item.setData(Qt.ItemDataRole.UserRole, project_id)
                sort_value = raw_values[col]
                if isinstance(sort_value, str):
                    sort_value = sort_value.casefold()
                item.setData(_SORT_ROLE, sort_value)
                if col != self.COL_PROJECT:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.summary_table.setItem(row_idx, col, item)

            error = str(project.get("last_error") or "").strip()
            if error:
                for col in range(self.summary_table.columnCount()):
                    item = self.summary_table.item(row_idx, col)
                    if item is not None:
                        item.setToolTip(f"Последняя ошибка статистики: {error}")

        if self._summary_sort_column is not None and rows:
            self.summary_table.sortItems(self._summary_sort_column, self._summary_sort_order)
            header = self.summary_table.horizontalHeader()
            header.setSortIndicatorShown(True)
            header.setSortIndicator(self._summary_sort_column, self._summary_sort_order)

        self._summary_loading = False
        if rows:
            self.summary_table.selectRow(0)
        else:
            self._clear_details()
        self._update_selection_status()
        self._load_current_lazy_tab()
        self._log(f"[PERF] statistics.summary: {(perf_counter() - started) * 1000:.1f} ms | projects={len(rows)}")

    def _on_details_tab_changed(self, _index: int) -> None:
        self._load_current_lazy_tab()

    def _load_current_lazy_tab(self) -> None:
        current = self.details_tabs.currentIndex()
        project_id = self._detail_project_id or self._selected_project_id()
        if current == getattr(self, "_daily_tab_index", -1) and project_id > 0:
            if self._daily_loaded_project_id != project_id:
                self._load_daily_details(project_id)
        elif current == getattr(self, "_api_tab_index", -1) and project_id > 0:
            if self._api_loaded_project_id != project_id:
                self._load_api_details(project_id)
        elif current == getattr(self, "_publication_tab_index", -1) and project_id > 0:
            if self._publication_loaded_project_id != project_id:
                self._load_publication_details(project_id)
        elif current == getattr(self, "_bookmark_portfolio_tab_index", -1) and self._bookmark_portfolio_dirty:
            self._reload_bookmark_portfolio()
        elif current == getattr(self, "_ads_tab_index", -1) and self._ad_history_dirty:
            self._reload_ad_history()
        elif current == getattr(self, "_effect_tab_index", -1) and self._ad_analytics_dirty:
            self._reload_ad_analytics()

    def _on_summary_header_clicked(self, column: int) -> None:
        if int(column) == self.COL_CHECK:
            self._toggle_all_projects()
            return

        column = int(column)
        if self._summary_sort_column == column:
            order = (
                Qt.SortOrder.DescendingOrder
                if self._summary_sort_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            order = Qt.SortOrder.AscendingOrder

        self._summary_sort_column = column
        self._summary_sort_order = order

        # QTableWidget can emit itemSelectionChanged while rows are being
        # rearranged.  _reload_details() is intentionally connected to that
        # signal, so sorting must not turn into a synchronous reload of all
        # project statistics/publication rows.
        blocker = QSignalBlocker(self.summary_table)
        try:
            self.summary_table.sortItems(column, order)
        finally:
            del blocker

        header = self.summary_table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column, order)

    def _on_summary_item_changed(self, item: QTableWidgetItem) -> None:
        if self._summary_loading or item is None or item.column() != self.COL_CHECK:
            return
        self._persist_summary_checks()
        self._update_selection_status()

    def _persist_summary_checks(self) -> None:
        account_id = int(self.account_combo.currentData() or 0)
        if account_id <= 0:
            return
        ui_preferences.set(f"statistics.checked_projects.{account_id}", self._checked_project_ids())

    def _toggle_all_projects(self) -> None:
        items = [
            self.summary_table.item(row, self.COL_CHECK)
            for row in range(self.summary_table.rowCount())
        ]
        items = [item for item in items if item is not None]
        if not items:
            return

        all_checked = all(item.checkState() == Qt.CheckState.Checked for item in items)
        target = Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked
        self._summary_loading = True
        try:
            for item in items:
                item.setCheckState(target)
        finally:
            self._summary_loading = False
        self._persist_summary_checks()
        self._update_selection_status()

    def _update_selection_status(self) -> None:
        total = self.summary_table.rowCount()
        checked = len(self._checked_project_ids()) if total else 0
        self.status_label.setText(f"Проектов: {total} · выбрано: {checked}")

    def _selected_project_id(self) -> int:
        row = self.summary_table.currentRow()
        if row < 0:
            return 0
        item = self.summary_table.item(row, self.COL_CHECK)
        return int(item.data(Qt.ItemDataRole.UserRole) or 0) if item else 0

    def _checked_project_ids(self) -> list[int]:
        out: list[int] = []
        for row in range(self.summary_table.rowCount()):
            item = self.summary_table.item(row, self.COL_CHECK)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                pid = int(item.data(Qt.ItemDataRole.UserRole) or 0)
                if pid > 0:
                    out.append(pid)
        return out

    def _reload_details(self) -> None:
        # Selection changes invalidate details, but only the visible tab is populated.
        # This avoids materializing 5000 daily rows + API + publication on every click.
        project_id = self._selected_project_id()
        self._detail_project_id = project_id
        self._daily_loaded_project_id = 0
        self._api_loaded_project_id = 0
        self._publication_loaded_project_id = 0
        if project_id <= 0:
            self._clear_details()
            return
        self._load_current_lazy_tab()

