from __future__ import annotations
from PyQt6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    Qt,
)
from PyQt6.QtWidgets import QMessageBox, QTableWidgetItem
class GlossaryProjectCardActions:
    def _select_from_current_to_end(self) -> None:
        # Выбирает диапазон одним QItemSelection, без тысячи setRangeSelected/item operations.
        row_count = len(self._toc_entries)
        if row_count <= 0:
            return
        current = self.toc_table.currentIndex().row()
        if current < 0:
            selection = self.toc_table.selectionModel()
            selected = selection.selectedRows() if selection is not None else []
            current = min((int(index.row()) for index in selected), default=0)
        current = max(0, min(current, row_count - 1))
        model = self._source_toc_model
        selection_model = self.toc_table.selectionModel()
        selection_model.clearSelection()
        selection = QItemSelection(
            model.index(current, 0),
            model.index(row_count - 1, model.columnCount() - 1),
        )
        selection_model.select(
            selection,
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.toc_table.setCurrentIndex(model.index(current, 0))
        self._update_selection_label()
    def _on_rulate_double_clicked(self, item: QModelIndex) -> None:
        # Preserve opening site chapters, except for the offline preview link column.
        if not item.isValid() or item.column() == self._rulate_toc_model.LOCAL_TEXT_COLUMN:
            return
        row = int(item.row())
        if 0 <= row < len(self._rulate_entries):
            url = str(self._rulate_entries[row].get("chapter_url") or "").strip()
            if url:
                self.open_project_url_requested.emit(self._project_id, url)
    def _selected_single_rulate_entry(self) -> dict | None:
        ids = self._selected_rulate_chapter_ids()
        if len(ids) != 1:
            return None
        rid = int(ids[0] or 0)
        for row in self._rulate_entries:
            if int(row.get("rulate_chapter_id") or 0) == rid:
                return dict(row)
        return None
    def _request_rulate_chapter_reupload(self) -> None:
        entry = self._selected_single_rulate_entry()
        if entry is None:
            QMessageBox.information(self, "Перевыкладка", "Выберите ровно одну главу Rulate")
            return
        title = str(entry.get("chapter_title") or f"ID {entry.get('rulate_chapter_id')}")
        answer = QMessageBox.question(
            self,
            "Перевыложить главу",
            f"Перезаписать на Rulate одну главу:\n\n{title}\n\n"
            "Будет использован локальный перевод из БД; платность и отложка сохранят текущие значения Rulate.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.chapter_reupload_requested.emit({
            "project_id": self._project_id,
            "account_id": self._account_id,
            "rulate_chapter_id": int(entry.get("rulate_chapter_id") or 0),
        })
    def _request_rulate_chapter_delete(self) -> None:
        entry = self._selected_single_rulate_entry()
        if entry is None:
            QMessageBox.information(self, "Удаление главы", "Выберите ровно одну главу Rulate")
            return
        rid = int(entry.get("rulate_chapter_id") or 0)
        title = str(entry.get("chapter_title") or f"ID {rid}")
        answer = QMessageBox.warning(
            self,
            "Удалить главу с Rulate",
            f"Удалить с Rulate ТОЛЬКО эту главу?\n\n{title}\nID: {rid}\n\n"
            "Локальный исходник и перевод останутся в БД, поэтому главу можно будет выложить заново.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.chapter_delete_requested.emit({
            "project_id": self._project_id,
            "account_id": self._account_id,
            "rulate_chapter_id": rid,
        })
    def set_chapter_maintenance_busy(self, busy: bool) -> None:
        # Карточка больше не содержит one-chapter controls: она только отражает общий busy-state.
        self._chapter_maintenance_busy = bool(busy)
        self._update_link_action_state()
        if self._chapter_maintenance_busy:
            self.operation_status.setText("Rulate: обслуживаю главу из редактора…")
    def set_chapter_ad_summary(self, summary: object) -> None:
        # Обновляет отдельную рекламную вкладку: пул, собственные mappings и реальные внешние использования книги.
        data = dict(summary) if isinstance(summary, dict) else {}
        self._ad_summary = data
        self.ad_book_settings.set_summary(data)
        self._ads_excluded = bool(data.get("ads_excluded"))
        has_cover = bool(data.get("has_cover"))
        usage = int(data.get("usage_count") or 0)
        mapped = int(data.get("mapped_chapters") or 0)
        pending = int(data.get("pending_regen") or 0)
        self._ad_usage_projects = [dict(item) for item in list(data.get("usage_projects") or []) if isinstance(item, dict)]
        if data.get("pool_reason"):
            pool_text = str(data["pool_reason"])
        elif self._ads_excluded:
            pool_text = "исключена из пула"
        elif not has_cover:
            pool_text = "нет обложки · вне рекламного пула"
        else:
            pool_text = "в пуле аккаунта"
        self.chapter_ads_label.setText(f"{pool_text} · используется в {usage} главах")
        self.toggle_ads_pool_button.setText("✅ Вернуть в рекламу" if self._ads_excluded else "🚫 Исключить из рекламы")
        self.toggle_ads_pool_button.setToolTip(
            "Реклама никогда не смешивается между Rulate-аккаунтами. "
            + ("После возврата книга начнёт участвовать только когда будет собрана обложка." if not has_cover else "Исключение пометит только реальные использования этой книги на обновление.")
        )
        self.chapter_ads_state_label.setText(f"Собственные рекламные блоки: mapping {mapped} | к обновлению {pending}")
        self._fill_ad_usage_projects(usage)
    def _reload_ad_settings(self) -> None:
        if self._project_store is not None:
            self.set_chapter_ad_summary(self._project_store.get_project_ad_summary(self._project_id))
            self.chapter_ads_operation_label.setText("Настройки сохранены. Старые вставки обновляются кнопкой «Добавить/обновить».")
    def _fill_ad_usage_projects(self, usage_count: int = 0) -> None:
        rows = list(self._ad_usage_projects)
        project_count = len(rows)
        pending_total = sum(int(row.get("pending_regen") or 0) for row in rows)
        self.ad_usage_summary_label.setText(
            f"Рекламируется в проектах: {project_count} · глав: {int(usage_count or 0)} · из них ждут обновления: {pending_total}"
        )
        self.ad_usage_projects_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            title = str(row.get("owner_title") or f"Проект #{int(row.get('owner_project_id') or 0)}")
            rulate_book_id = int(row.get("owner_rulate_book_id") or 0)
            chapter_count = int(row.get("chapter_count") or 0)
            pending = int(row.get("pending_regen") or 0)
            updated = str(row.get("last_updated") or "").strip()
            values = [title, str(rulate_book_id or "—"), str(chapter_count), str(pending), updated or "—"]
            chapter_ids = [int(value) for value in list(row.get("chapter_ids") or []) if int(value or 0) > 0]
            tooltip = f"Локальный проект #{int(row.get('owner_project_id') or 0)}"
            if chapter_ids:
                shown = ", ".join(str(value) for value in chapter_ids[:40])
                if len(chapter_ids) > 40:
                    shown += f", … ещё {len(chapter_ids) - 40}"
                tooltip += f"\nRulate chapter IDs: {shown}"
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(tooltip)
                item.setData(Qt.ItemDataRole.UserRole, int(row.get("owner_project_id") or 0))
                self.ad_usage_projects_table.setItem(row_index, column, item)
    def _on_ad_usage_project_double_clicked(self, index: QModelIndex) -> None:
        row = int(index.row())
        if not 0 <= row < len(self._ad_usage_projects):
            return
        item = self._ad_usage_projects[row]
        owner_project_id = int(item.get("owner_project_id") or 0)
        url = str(item.get("owner_rulate_url") or "").strip()
        if owner_project_id > 0 and url:
            self.open_rulate_requested.emit(owner_project_id, url)
    def _toggle_ads_pool(self) -> None:
        self.ads_excluded_changed.emit(self._project_id, not self._ads_excluded)
    def _request_chapter_ads_refresh(self) -> None:
        mode = str(self.chapter_ads_mode_combo.currentData() or "regen")
        chapter_ids: list[int] = []
        if mode == "selected":
            chapter_ids = self._selected_rulate_chapter_ids()
            if not chapter_ids:
                QMessageBox.information(self, "Реклама в главах", "Выберите одну или несколько глав на вкладке Rulate")
                return
        self.chapter_ads_refresh_requested.emit({
            "project_id": self._project_id,
            "account_id": self._account_id,
            "mode": mode,
            "rulate_chapter_ids": chapter_ids,
            "delay_sec": float(self.publish_delay_spin.value()) if hasattr(self, "publish_delay_spin") else 0.5,
        })
    def set_chapter_ads_busy(self, busy: bool) -> None:
        self._chapter_ads_busy = bool(busy)
        self.ad_book_settings.setEnabled(
            not busy and not self._publish_busy and self._project_store is not None and self._account_id > 0
        )
        self.chapter_ads_mode_combo.setEnabled(not self._chapter_ads_busy)
        self.chapter_ads_refresh_button.setEnabled((not self._chapter_ads_busy) and self._account_id > 0)
        self.toggle_ads_pool_button.setEnabled(not self._chapter_ads_busy)
        self.stop_chapter_ads_button.setEnabled(self._chapter_ads_busy)
        if self._chapter_ads_busy:
            self.operation_status.setText("Rulate: обновляю рекламу в главах…")
            self.chapter_ads_operation_label.setText("Обновляю рекламу в главах…")
            self.chapter_ads_progress.setValue(0)
        self._update_link_action_state()
    def set_source_busy(self, busy: bool) -> None:
        # Одна кнопка TOC меняется на «Стоп» во время активного сбора и обратно после завершения.
        is_busy = bool(busy)
        self._source_toc_busy = is_busy
        if getattr(self, "project_post_review", None) is not None:
            self.project_post_review.set_external_busy(is_busy, reason="source_toc")
            if not is_busy:
                self.project_post_review.mark_dirty()
        self.add_source_button.setEnabled(not is_busy)
        self.import_source_file_button.setEnabled(not is_busy)
        self.delete_button.setEnabled(not is_busy)
        if is_busy:
            self.collect_source_toc_button.setText("⏹ Стоп TOC")
            self.collect_source_toc_button.setToolTip("Остановить текущий сбор оглавления источника")
            self.collect_source_toc_button.setEnabled(True)
        else:
            self.collect_source_toc_button.setText("Собрать оглавление")
            self.collect_source_toc_button.setToolTip("Собрать TOC именно для выделенного источника")
            self.collect_source_toc_button.setEnabled(self._selected_source() is not None)
        self.parse_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.manual_source_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translate_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translation_mode_combo.setEnabled(not is_busy)
        self.publish_button.setEnabled((not is_busy) and bool(self._toc_entries))
        if is_busy:
            self.operation_status.setText("Собираю полный TOC источника…")
    def set_parse_busy(self, busy: bool) -> None:
        # Переключает кнопки карточки на время ChinaBookTextParseWorker.
        is_busy = bool(busy)
        if getattr(self, "project_post_review", None) is not None:
            self.project_post_review.set_external_busy(is_busy, reason="source_text")
            if not is_busy:
                self.project_post_review.mark_dirty()
        self.add_source_button.setEnabled(not is_busy)
        self.delete_button.setEnabled(not is_busy)
        self.sources_table.setEnabled(not is_busy)
        self.collect_source_toc_button.setEnabled((not is_busy) and (not self._source_toc_busy) and self._selected_source() is not None)
        self.parse_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.manual_source_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translate_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translation_mode_combo.setEnabled(not is_busy)
        self.publish_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.stop_text_button.setEnabled(is_busy)
        if is_busy:
            self.operation_status.setText("Собираю текст выбранных глав…")
    def set_translation_busy(self, busy: bool) -> None:
        # Блокирует source/text/glossary edits на время активной Gemini session.
        is_busy = bool(busy)
        self.add_source_button.setEnabled(not is_busy)
        self.delete_button.setEnabled(not is_busy)
        self.sources_table.setEnabled(not is_busy)
        self.collect_source_toc_button.setEnabled((not is_busy) and (not self._source_toc_busy) and self._selected_source() is not None)
        self.parse_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.manual_source_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.stop_text_button.setEnabled(False)
        self.translate_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translation_mode_combo.setEnabled(not is_busy)
        self.publish_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.stop_translation_button.setEnabled(is_busy)
        self.add_translation_keys_button.setEnabled(False)
        self.project_glossary.set_busy(is_busy)
        if getattr(self, "project_post_review", None) is not None:
            self.project_post_review.set_external_busy(is_busy, reason="translation")
        if not is_busy and self.project_term_consistency is not None:
            self.project_term_consistency.mark_dirty()
        if not is_busy and getattr(self, "project_post_review", None) is not None:
            self.project_post_review.mark_dirty()
        if is_busy:
            backend = "AI Studio Web" if str(self.translation_mode_combo.currentData() or "") == "ai_studio_web" else "Gemini Translator"
            self.operation_status.setText(f"{backend}: подготовка перевода…")
