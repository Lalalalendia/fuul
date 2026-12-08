from __future__ import annotations

from time import perf_counter

from PyQt6.QtCore import QThread, Qt
from PyQt6.QtWidgets import QMessageBox, QTableWidgetItem

from full_cycle_app.rulate.statistics import RulateStatsSyncWorker

from .formatting import _fmt_money, _fmt_pct

class ExportStatisticsWidgetMixin:
    def _reload_ad_analytics(self) -> None:
        account_id = int(self.account_combo.currentData() or 0) if self.account_combo.count() else 0
        if account_id <= 0:
            self.ad_project_effect_table.setRowCount(0)
            self.ad_campaign_effect_table.setRowCount(0)
            self.ad_effect_summary.setText("\u042d\u0444\u0444\u0435\u043a\u0442\u0438\u0432\u043d\u043e\u0441\u0442\u044c \u0440\u0435\u043a\u043b\u0430\u043c\u044b: \u2014")
            return

        started = perf_counter()
        campaigns = self.project_store.get_rulate_ad_campaign_analytics(account_id=account_id, limit=10000)
        projects = self.project_store.get_rulate_ad_project_analytics(
            account_id=account_id, campaign_analytics=campaigns
        )

        self.ad_project_effect_table.setRowCount(len(projects))
        analyzed_campaigns = sum(int(row.get("analyzed_campaigns") or 0) for row in projects)
        history_campaigns = sum(1 for row in campaigns if "history" in str(row.get("record_source") or ""))
        self.ad_effect_summary.setText(
            f"\u041a\u0430\u043c\u043f\u0430\u043d\u0438\u0439: {len(campaigns)} \u00b7 \u0438\u0437 \u0438\u0441\u0442\u043e\u0440\u0438\u0438 Rulate: {history_campaigns} \u00b7 "
            f"\u0441 \u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u044b\u043c\u0438 \u0434\u0430\u043d\u043d\u044b\u043c\u0438: {analyzed_campaigns}. "
            "\u041a\u0430\u0436\u0434\u0430\u044f \u043a\u0430\u043c\u043f\u0430\u043d\u0438\u044f \u0441\u0440\u0430\u0432\u043d\u0438\u0432\u0430\u0435\u0442\u0441\u044f \u0441 \u043f\u0440\u0435\u0434\u044b\u0434\u0443\u0449\u0438\u043c\u0438 \u0434\u043e 14 \u0434\u043d\u044f\u043c\u0438 \u0431\u0435\u0437 \u0440\u0435\u043a\u043b\u0430\u043c\u044b; "
            "\u044d\u0442\u043e \u0441\u0440\u0430\u0432\u043d\u0435\u043d\u0438\u0435 \u0434\u0438\u043d\u0430\u043c\u0438\u043a\u0438, \u0430 \u043d\u0435 \u0434\u043e\u043a\u0430\u0437\u0430\u0442\u0435\u043b\u044c\u0441\u0442\u0432\u043e \u043f\u0440\u0438\u0447\u0438\u043d\u043d\u043e\u0441\u0442\u0438."
        )
        for row_idx, row in enumerate(projects):
            values = [
                str(row.get("title_ru") or ""),
                int(row.get("campaigns") or 0),
                _fmt_pct(row.get("views_delta_pct")),
                _fmt_pct(row.get("bookmarks_delta_pct")),
                _fmt_pct(row.get("purchases_delta_pct")),
                _fmt_pct(row.get("subscriptions_delta_pct")),
                _fmt_pct(row.get("income_delta_pct")),
                str(row.get("evaluation") or ""),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if col > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.ad_project_effect_table.setItem(row_idx, col, item)

        self.ad_campaign_effect_table.setRowCount(len(campaigns))
        for row_idx, row in enumerate(campaigns):
            deltas = row.get("deltas_pct") if isinstance(row.get("deltas_pct"), dict) else {}
            post_deltas = row.get("post_deltas_pct") if isinstance(row.get("post_deltas_pct"), dict) else {}
            ad_label = str(row.get("ad_label") or "").strip() or str(row.get("ad_type") or "")
            values = [
                str(row.get("title_ru") or ""),
                ad_label,
                f"{row.get('start_date') or ''} \u2014 {row.get('end_date') or ''}",
                int(row.get("observed_days") or 0),
                _fmt_pct(deltas.get("views")),
                _fmt_pct(deltas.get("bookmarks")),
                _fmt_pct(deltas.get("purchases")),
                _fmt_pct(deltas.get("subscriptions")),
                _fmt_pct(deltas.get("income")),
                _fmt_pct(post_deltas.get("bookmarks")),
                str(row.get("evaluation") or ""),
            ]
            baseline = row.get("baseline") if isinstance(row.get("baseline"), dict) else {}
            during = row.get("during") if isinstance(row.get("during"), dict) else {}
            post = row.get("post") if isinstance(row.get("post"), dict) else {}
            tooltip = (
                f"\u0411\u0430\u0437\u0430: {int(row.get('baseline_days') or 0)} \u0434\u043d. \u0431\u0435\u0437 \u0440\u0435\u043a\u043b\u0430\u043c\u044b; "
                f"\u0434\u0430\u043d\u043d\u044b\u0435 \u0432\u043e \u0432\u0440\u0435\u043c\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b: {int(row.get('observed_stat_days') or 0)}/{int(row.get('observed_days') or 0)} \u0434\u043d.\n"
                f"\u041f\u0440\u043e\u0441\u043c\u043e\u0442\u0440\u044b/\u0434\u0435\u043d\u044c: {_fmt_money(baseline.get('views'))} \u2192 {_fmt_money(during.get('views'))} \u2192 {_fmt_money(post.get('views'))}\n"
                f"\u0417\u0430\u043a\u043b\u0430\u0434\u043a\u0438/\u0434\u0435\u043d\u044c: {_fmt_money(baseline.get('bookmarks'))} \u2192 {_fmt_money(during.get('bookmarks'))} \u2192 {_fmt_money(post.get('bookmarks'))}\n"
                f"\u041f\u043e\u043a\u0443\u043f\u043a\u0438/\u0434\u0435\u043d\u044c: {_fmt_money(baseline.get('purchases'))} \u2192 {_fmt_money(during.get('purchases'))} \u2192 {_fmt_money(post.get('purchases'))}\n"
                f"\u041f\u043e\u0434\u043f\u0438\u0441\u043a\u0438/\u0434\u0435\u043d\u044c: {_fmt_money(baseline.get('subscriptions'))} \u2192 {_fmt_money(during.get('subscriptions'))} \u2192 {_fmt_money(post.get('subscriptions'))}\n"
                f"\u0414\u043e\u0445\u043e\u0434/\u0434\u0435\u043d\u044c: {_fmt_money(baseline.get('income'))} \u2192 {_fmt_money(during.get('income'))} \u2192 {_fmt_money(post.get('income'))}"
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(tooltip)
                if col > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.ad_campaign_effect_table.setItem(row_idx, col, item)
        self._ad_analytics_dirty = False
        self._log(
            f"[PERF] advertising.analytics: {(perf_counter() - started) * 1000:.1f} ms | "
            f"campaigns={len(campaigns)} projects={len(projects)}"
        )

    def _set_busy(self, busy: bool) -> None:
        self.account_combo.setEnabled(not busy)
        self.refresh_button.setEnabled(not busy)
        self.sync_button.setEnabled(not busy)
        self.full_sync_button.setEnabled(not busy)
        self.ad_button.setEnabled(not busy)
        self.ad_history_button.setEnabled(not busy)
        self.stop_sync_button.setEnabled(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setValue(0)

    def _stop_sync(self) -> None:
        worker = self._worker
        if worker is None:
            return
        try:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
        except Exception as exc:
            self._log(f"[STATS] stop warning: {exc}")
            return
        self.stop_sync_button.setEnabled(False)
        self.status_label.setText("Останавливаю операцию…")

    def _start_sync(self, *, force_full: bool) -> None:
        if self._thread is not None:
            QMessageBox.information(self, "Статистика", "Синхронизация статистики уже выполняется")
            return
        account_id = int(self.account_combo.currentData() or 0)
        project_ids = self._checked_project_ids()
        if account_id <= 0:
            QMessageBox.warning(self, "Статистика", "Выберите Rulate-аккаунт")
            return
        if not project_ids:
            QMessageBox.warning(self, "Статистика", "Отметьте хотя бы один проект")
            return
        self._set_busy(True)
        self._active_operation = "stats"
        self.status_label.setText("Собираю статистику и состав книг Rulate…")
        self._thread = QThread(self)
        self._worker = RulateStatsSyncWorker(
            project_store=self.project_store,
            account_id=account_id,
            project_ids=project_ids,
            force_full_history=force_full,
            headless=False,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log.connect(self._log)
        self._worker.progress.connect(self.progress.setValue)
        self._worker.finished.connect(self._on_sync_finished)
        self._worker.failed.connect(self._on_sync_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup_worker)
        self._thread.start()

    def _on_sync_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        self._set_busy(False)
        if data.get("stopped"):
            self.status_label.setText("Синхронизация статистики остановлена")
        else:
            self.status_label.setText(
                f"Статистика: проектов {int(data.get('updated') or 0)}, ошибок {int(data.get('errors') or 0)} · "
                f"состав книг: {int(data.get('members_updated') or 0)}, ошибок {int(data.get('member_errors') or 0)}"
            )
        self.reload_summaries()

    def _on_sync_failed(self, message: str) -> None:
        self._set_busy(False)
        text = str(message or "Ошибка синхронизации статистики")
        self.status_label.setText("Ошибка синхронизации статистики")
        self._log(text)
        QMessageBox.warning(self, "Статистика", text.splitlines()[-1] if text else "Ошибка")

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            try:
                self._worker.deleteLater()
            except Exception:
                pass
        if self._thread is not None:
            try:
                self._thread.deleteLater()
            except Exception:
                pass
        self._worker = None
        self._thread = None
        self._active_operation = ""

    def shutdown(self) -> None:
        worker = self._worker
        thread = self._thread
        if worker is not None:
            try:
                worker.stop()
            except Exception:
                pass
        if thread is not None:
            try:
                thread.quit()
                thread.wait(5000)
            except Exception:
                pass

