from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from full_cycle_app.ui.preferences import ui_preferences
from .chapter_selection import ChapterActionSelectionDialog

class MiscProjectCardActions:
    def _update_publish_timing_controls(self) -> None:
        is_spread = str(self.publish_timing_mode_combo.currentData() or "fixed") == "spread"
        self.publish_delay_label.setVisible(not is_spread)
        self.publish_delay_spin.setVisible(not is_spread)
        self.publish_duration_label.setVisible(is_spread)
        self.publish_duration_hours_spin.setVisible(is_spread)

    def _on_publish_timing_changed(self, *_args) -> None:
        self._update_publish_timing_controls()
        self._save_publish_preferences()

    def _save_publish_preferences(self, *_args) -> None:
        if not hasattr(self, "publish_mode_combo"):
            return
        ui_preferences.update({
            "project_card.publish.mode": str(self.publish_mode_combo.currentData() or "selected"),
            "project_card.publish.delayed": self.publish_delayed_check.isChecked(),
            "project_card.publish.subscription": self.publish_subscription_check.isChecked(),
            "project_card.publish.ads_free": self.publish_ads_free_check.isChecked(),
            "project_card.publish.ads_paid": self.publish_ads_paid_check.isChecked(),
            "project_card.publish.delay_sec": float(self.publish_delay_spin.value()),
            "project_card.publish.timing_mode": str(self.publish_timing_mode_combo.currentData() or "fixed"),
            "project_card.publish.duration_hours": float(self.publish_duration_hours_spin.value()),
        })

    def _request_publish(self) -> None:
        # Перед Rulate confirmation открывает тот же checkbox/range UX, что glossary/translation picker.
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Выкладка", "Сначала выберите источник")
            return
        account_id = int(self._account_id or 0)
        if account_id <= 0:
            QMessageBox.information(self, "Выкладка", "Сначала привяжите проект к Rulate-аккаунту")
            return
        available = self._publishable_entries()
        if not available:
            QMessageBox.information(self, "Выкладка", "Нет новых готовых переводов для выкладки")
            return
        dialog = ChapterActionSelectionDialog(
            available,
            action="publish",
            initial_indexes=self._selected_publish_chapter_indexes(),
            default_subscription=self.publish_subscription_check.isChecked(),
            default_delayed=self.publish_delayed_check.isChecked(),
            continuity_entries=self._toc_entries,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chapter_indexes = dialog.selected_chapter_indexes()
        if not chapter_indexes:
            return
        chapter_options = dialog.selected_publish_options()
        self.publish_requested.emit({
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "account_id": account_id,
            "chapter_indexes": chapter_indexes,
            "chapter_options": chapter_options,
            "mode": "selected",
            "delayed": self.publish_delayed_check.isChecked(),
            "subscription": self.publish_subscription_check.isChecked(),
            "ads_free": self.publish_ads_free_check.isChecked(),
            "ads_paid": self.publish_ads_paid_check.isChecked(),
            "delay_sec": float(self.publish_delay_spin.value()),
            "schedule_mode": str(self.publish_timing_mode_combo.currentData() or "fixed"),
            "spread_duration_sec": float(self.publish_duration_hours_spin.value()) * 3600.0,
        })

    def _copy_rulate_url(self) -> None:
        url = str(self._rulate_url or "").strip()
        if not url:
            return
        QApplication.clipboard().setText(url)
        self.copy_rulate_url_button.setText("✓")
        QTimer.singleShot(900, lambda: self.copy_rulate_url_button.setText("📋"))

    def _open_rulate(self) -> None:
        # Делегирует открытие владельцу окна, чтобы использовать Chrome-профиль аккаунта проекта.
        if self._rulate_url:
            self.open_rulate_requested.emit(self._project_id, self._rulate_url)

    def _open_selected_source(self) -> None:
        # Внешние URL карточки по возможности открываются тем же Chrome-профилем аккаунта проекта.
        source = self._selected_source()
        url = str(source.get("source_url") or "").strip() if source else ""
        if url:
            self.open_project_url_requested.emit(self._project_id, url)

    def _request_delete(self) -> None:
        # Запрашивает подтверждение и делегирует удаление владельцу ProjectStore.
        answer = QMessageBox.question(
            self,
            "Удалить проект",
            f"Удалить локальный проект «{self._project_title}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_project_requested.emit(self._project_id)

