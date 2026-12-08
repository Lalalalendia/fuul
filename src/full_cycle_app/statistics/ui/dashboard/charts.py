from __future__ import annotations

from PyQt6.QtCore import QThread, Qt
from PyQt6.QtWidgets import QDialog, QMessageBox, QTableWidgetItem

from full_cycle_app.advertising.ui.window import AdsPurchaseDialog
from full_cycle_app.rulate.advertising import RulateAdHistorySyncWorker, RulateAdPurchaseWorker

class ChartsStatisticsWidgetMixin:
    def _checked_project_rows(self) -> list[dict]:
        rows: list[dict] = []
        for pid in self._checked_project_ids():
            project = self.project_store.get_project(pid)
            if project:
                rows.append(project)
        return rows

    def _start_ad_history_sync(self) -> None:
        if self._thread is not None:
            QMessageBox.information(self, "\u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b", "\u0421\u043d\u0430\u0447\u0430\u043b\u0430 \u0434\u043e\u0436\u0434\u0438\u0442\u0435\u0441\u044c \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u0442\u0435\u043a\u0443\u0449\u0435\u0439 \u043e\u043f\u0435\u0440\u0430\u0446\u0438\u0438")
            return
        account_id = int(self.account_combo.currentData() or 0)
        if account_id <= 0:
            QMessageBox.warning(self, "\u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b", "\u0412\u044b\u0431\u0435\u0440\u0438\u0442\u0435 Rulate-\u0430\u043a\u043a\u0430\u0443\u043d\u0442")
            return
        self._set_busy(True)
        self._active_operation = "ad_history"
        self.status_label.setText("\u0417\u0430\u0433\u0440\u0443\u0436\u0430\u044e \u0438\u0441\u0442\u043e\u0440\u0438\u044e \u0440\u0435\u043a\u043b\u0430\u043c\u044b Rulate\u2026")
        self._thread = QThread(self)
        self._worker = RulateAdHistorySyncWorker(
            project_store=self.project_store,
            account_id=account_id,
            headless=False,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log.connect(self._log)
        self._worker.progress.connect(self.progress.setValue)
        self._worker.finished.connect(self._on_ad_history_finished)
        self._worker.failed.connect(self._on_ad_history_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup_worker)
        self._thread.start()

    def _on_ad_history_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        self._set_busy(False)
        if data.get("stopped"):
            self.status_label.setText("\u0417\u0430\u0433\u0440\u0443\u0437\u043a\u0430 \u0438\u0441\u0442\u043e\u0440\u0438\u0438 \u0440\u0435\u043a\u043b\u0430\u043c\u044b \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d\u0430")
        else:
            self.status_label.setText(
                f"\u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b: \u043d\u0430\u0439\u0434\u0435\u043d\u043e {int(data.get('found') or 0)}, "
                f"\u043f\u0440\u0438\u0432\u044f\u0437\u0430\u043d\u043e {int(data.get('matched') or 0)}, "
                f"\u043d\u043e\u0432\u044b\u0445 {int(data.get('inserted') or 0)}, \u043e\u0431\u043d\u043e\u0432\u043b\u0435\u043d\u043e {int(data.get('updated') or 0)}, "
                f"\u0431\u0435\u0437 \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u043e\u0439 \u043a\u043d\u0438\u0433\u0438 {int(data.get('unmatched') or 0)}"
            )
        self._ad_history_dirty = True
        self._ad_analytics_dirty = True
        self._load_current_lazy_tab()

    def _on_ad_history_failed(self, message: str) -> None:
        self._set_busy(False)
        text = str(message or "Rulate advert history error")
        self.status_label.setText("\u041e\u0448\u0438\u0431\u043a\u0430 \u0437\u0430\u0433\u0440\u0443\u0437\u043a\u0438 \u0438\u0441\u0442\u043e\u0440\u0438\u0438 \u0440\u0435\u043a\u043b\u0430\u043c\u044b")
        self._log(text)
        QMessageBox.warning(self, "\u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b", text.splitlines()[-1] if text else "\u041e\u0448\u0438\u0431\u043a\u0430")

    def _start_ad_purchase(self) -> None:
        if self._thread is not None:
            QMessageBox.information(self, "Реклама", "Сначала дождитесь завершения текущей операции")
            return
        account_id = int(self.account_combo.currentData() or 0)
        rows = self._checked_project_rows()
        if account_id <= 0:
            QMessageBox.warning(self, "Реклама", "Выберите Rulate-аккаунт")
            return
        if not rows:
            QMessageBox.warning(self, "Реклама", "Отметьте хотя бы одну книгу")
            return
        dialog = AdsPurchaseDialog(project_store=self.project_store, rows=rows, parent=self)
        if dialog.exec() != int(QDialog.DialogCode.Accepted):
            return
        payload = dialog.get_payload()
        start_date = str(payload.get("start_date") or "")
        end_date = str(payload.get("end_date") or "")
        if not start_date or not end_date:
            return
        self._set_busy(True)
        self._active_operation = "ads"
        self.status_label.setText("Покупаю рекламу Rulate…")
        self._thread = QThread(self)
        self._worker = RulateAdPurchaseWorker(
            project_store=self.project_store,
            account_id=account_id,
            project_ids=[int(row.get("id") or 0) for row in rows],
            start_date=start_date,
            end_date=end_date,
            headless=False,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log.connect(self._log)
        self._worker.progress.connect(self.progress.setValue)
        self._worker.finished.connect(self._on_ads_finished)
        self._worker.failed.connect(self._on_ads_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._cleanup_worker)
        self._thread.start()

    def _on_ads_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        self._set_busy(False)
        if data.get("stopped"):
            self.status_label.setText("Покупка рекламы остановлена")
        else:
            self.status_label.setText(
                f"Реклама: куплено {int(data.get('ok_count') or 0)}, "
                f"пропущено {int(data.get('skipped_count') or 0)}, ошибок {int(data.get('failed_count') or 0)}, "
                f"~{float(data.get('total_spent') or 0):.0f} руб."
            )
        self._ad_history_dirty = True
        self._ad_analytics_dirty = True
        self._load_current_lazy_tab()

    def _on_ads_failed(self, message: str) -> None:
        self._set_busy(False)
        text = str(message or "Ошибка покупки рекламы")
        self.status_label.setText("Ошибка покупки рекламы")
        self._log(text)
        QMessageBox.warning(self, "Реклама", text.splitlines()[-1] if text else "Ошибка")

    def _reload_ad_history(self) -> None:
        account_id = int(self.account_combo.currentData() or 0) if self.account_combo.count() else 0
        rows = self.project_store.list_rulate_ad_campaigns(account_id=account_id, limit=10000) if account_id > 0 else []
        self.ads_table.setRowCount(len(rows))
        history_count = sum(1 for row in rows if "history" in str(row.get("record_source") or ""))
        local_count = sum(1 for row in rows if str(row.get("record_source") or "local") in {"local", "local+history"})
        self.ads_summary.setText(
            f"\u0420\u0435\u043a\u043b\u0430\u043c\u0430: \u043a\u0430\u043c\u043f\u0430\u043d\u0438\u0439 {len(rows)} \u00b7 \u0438\u0437 \u0438\u0441\u0442\u043e\u0440\u0438\u0438 Rulate {history_count} \u00b7 \u0441\u043e\u0437\u0434\u0430\u043d\u043e \u043f\u0440\u043e\u0433\u0440\u0430\u043c\u043c\u043e\u0439 {local_count}"
        )
        status_labels = {
            "completed": "\u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0430",
            "active": "\u0410\u043a\u0442\u0438\u0432\u043d\u0430\u044f",
            "scheduled": "\u0417\u0430\u043f\u043b\u0430\u043d\u0438\u0440\u043e\u0432\u0430\u043d\u0430",
            "cancelled": "\u041e\u0442\u043c\u0435\u043d\u0435\u043d\u0430",
        }
        source_labels = {
            "local": "\u041f\u0440\u043e\u0433\u0440\u0430\u043c\u043c\u0430",
            "history": "Rulate",
            "local+history": "Rulate + \u043f\u0440\u043e\u0433\u0440\u0430\u043c\u043c\u0430",
        }
        for row_idx, row in enumerate(rows):
            raw_status = str(row.get("status") or "")
            raw_source = str(row.get("record_source") or "local")
            ad_label = str(row.get("ad_label") or "").strip() or str(row.get("ad_type") or "")
            values = [
                str(row.get("title_ru") or ""),
                ad_label,
                str(row.get("start_date") or ""),
                str(row.get("end_date") or ""),
                int(row.get("days_count") or 0),
                status_labels.get(raw_status, raw_status),
                source_labels.get(raw_source, raw_source),
            ]
            remote_id = int(row.get("remote_advert_id") or 0)
            tooltip = f"Rulate advert #{remote_id}" if remote_id > 0 else ""
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if tooltip:
                    item.setToolTip(tooltip)
                if col > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.ads_table.setItem(row_idx, col, item)
        self._ad_history_dirty = False

