from __future__ import annotations
from .view_helpers import (
    _format_number_ranges,
    _status_brush_for,
)
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtGui import QBrush
from PyQt6.QtWidgets import QMessageBox, QTableWidgetItem
from full_cycle_app.rulate.toc_numbering import analyze_rulate_toc_numbering
from full_cycle_app.sources.parsers.toc_quality import analyze_source_toc_titles
class RulateTocProjectCardActions:
    def _on_rulate_local_text_clicked(self, index) -> None:
        # Open the locally collected chapter, never its remote URL.
        if not index.isValid() or index.column() != self._rulate_toc_model.LOCAL_TEXT_COLUMN:
            return
        entry = self._rulate_toc_model.entry_at(index.row())
        if not entry:
            return
        rid = int(entry.get("rulate_chapter_id") or 0)
        if rid <= 0:
            return
        if int(entry.get("text_len") or 0) <= 0:
            QMessageBox.information(self, "Собранная глава", "Текст этой главы ещё не собран. Запустите «Собрать тексты».")
            return
        if self._project_store is None:
            QMessageBox.warning(self, "Собранная глава", "Хранилище проекта недоступно")
            return
        try:
            chapter = self._project_store.get_rulate_chapter_local_text(self._project_id, rid)
        except Exception as exc:
            QMessageBox.warning(self, "Собранная глава", f"Не удалось прочитать главу из базы данных:\n{exc}")
            return
        html = str((chapter or {}).get("chapter_html") or "")
        if not html.strip():
            QMessageBox.information(self, "Собранная глава", "Сохранённый текст не найден. Повторите сбор этой главы.")
            return
        from .rulate_local_viewer import RulateLocalChapterViewer
        title = str((chapter or {}).get("chapter_title") or entry.get("chapter_title") or f"Rulate ID {rid}")
        viewer = RulateLocalChapterViewer(
            chapter_title=title,
            chapter_html=html,
            fetched_at=str((chapter or {}).get("fetched_at") or ""),
            previous_error=str((chapter or {}).get("sync_status") or "") == "error",
            parent=self,
        )
        viewer.exec()

    def _on_main_tab_changed(self, index: int) -> None:
        # Тяжёлые book-level вкладки грузятся лениво, чтобы карточка оставалась быстрой.
        if self.project_statistics is not None and int(index) == int(self._statistics_tab_index):
            self.project_statistics.ensure_loaded()
        if self.project_term_consistency is not None and int(index) == int(self._term_consistency_tab_index):
            self.project_term_consistency.ensure_loaded()
        if getattr(self, "project_post_review", None) is not None and int(index) == int(self._post_review_tab_index):
            self.project_post_review.ensure_loaded()
    def refresh(self, *, project: dict, sources: list[dict]) -> None:
        # Обновляет карточку immutable account owner и сохраняет текущий выбранный источник, если он ещё существует.
        selected_source_id = self.selected_source_book_id
        self._project_id = int(project.get("id") or 0)
        self._rulate_url = str(project.get("rulate_url") or "")
        title = str(project.get("title_ru") or "")
        self._project_title = title
        self.setWindowTitle(f"Проект #{self._project_id} — {title}")
        self.local_id_label.setText(str(self._project_id))
        self.rulate_url_label.setText(self._rulate_url or "—")
        self.rulate_chapters_label.setText(str(int(project.get("rulate_chapter_count") or 0)))
        cover_url = str(project.get("cover_url") or "").strip()
        if cover_url:
            self.cover_status_label.setText("✅ Собрана")
            self.cover_status_label.setToolTip(cover_url)
        else:
            self.cover_status_label.setText("⚠ НЕ СОБРАНА — книга не участвует в рекламе")
            self.cover_status_label.setStyleSheet("color:#b45309; font-weight:600;")
            self.cover_status_label.setToolTip(
                "Обложка будет собрана при следующем удобном обращении к странице книги: Rulate TOC, публикация, реклама или обслуживание главы."
            )
        if cover_url:
            self.cover_status_label.setStyleSheet("")
        self._account_id = int(project.get("account_id") or 0)
        account_login = str(project.get("account_login") or "").strip()
        account_site_user_id = int(project.get("account_site_user_id") or 0)
        if account_login:
            self.account_label.setText(f"{account_login} (Rulate ID {account_site_user_id})" if account_site_user_id else account_login)
        else:
            self.account_label.setText("⚠ Непривязанный legacy-проект")
        can_rulate_sync = self._account_id > 0 and not self._rulate_sync_busy
        self.source_properties_button.setEnabled(self._account_id > 0)
        self.rulate_toc_sync_button.setEnabled(can_rulate_sync)
        self.rulate_text_sync_button.setEnabled(can_rulate_sync and int(project.get("rulate_chapter_count") or 0) > 0)
        lifecycle = str(project.get("lifecycle_status") or "active").strip().lower()
        combo_index = self.lifecycle_combo.findData(lifecycle)
        self.lifecycle_combo.blockSignals(True)
        self.lifecycle_combo.setCurrentIndex(combo_index if combo_index >= 0 else 0)
        self.lifecycle_combo.blockSignals(False)
        self._sources = [dict(source) for source in sources]
        self.sources_table.blockSignals(True)
        self.sources_table.setRowCount(0)
        selected_row = -1
        for source in self._sources:
            row = self.sources_table.rowCount()
            self.sources_table.insertRow(row)
            source_book_id = int(source.get("source_book_id") or 0)
            self.sources_table.setItem(row, 0, QTableWidgetItem(str(source.get("source_url") or "")))
            discovered_only = bool(source.get("discovered_only"))
            toc_count = int(source.get("toc_count") or 0)
            pending_new = max(0, int(source.get("last_new_chapters") or 0))
            toc_text = "—" if discovered_only else (f"{toc_count} (+{pending_new})" if pending_new else str(toc_count))
            toc_item = QTableWidgetItem(toc_text)
            if not discovered_only:
                checked_at = str(source.get("last_checked_at") or "").strip()
                check_error = str(source.get("last_check_error") or "").strip()
                details = []
                if pending_new:
                    details.append(f"Новых несобранных глав: {pending_new}")
                if checked_at:
                    details.append(f"Последняя автопроверка: {checked_at}")
                if check_error:
                    details.append(f"Ошибка автопроверки: {check_error}")
                if details:
                    toc_item.setToolTip("\n".join(details))
            self.sources_table.setItem(row, 1, toc_item)
            auto_item = QTableWidgetItem("—" if discovered_only else "")
            if not discovered_only:
                auto_item.setFlags(auto_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                auto_item.setCheckState(
                    Qt.CheckState.Checked if int(source.get("auto_check", 1) or 0) else Qt.CheckState.Unchecked
                )
                auto_item.setData(Qt.ItemDataRole.UserRole, int(source.get("id") or 0))
                auto_item.setToolTip("Автоматически проверять оглавление этого источника на новые главы")
            self.sources_table.setItem(row, 2, auto_item)
            self.sources_table.setItem(row, 3, QTableWidgetItem("—" if discovered_only else str(source_book_id)))
            self.sources_table.setItem(row, 4, QTableWidgetItem(str(source.get("external_book_id") or "")))
            if discovered_only:
                for column in range(5):
                    item = self.sources_table.item(row, column)
                    if item is not None:
                        item.setToolTip("Источник найден на Rulate. Оглавление ещё не собрано; запустите 📖 или обычный сбор TOC.")
            if source_book_id == selected_source_id:
                selected_row = row
        self.sources_table.blockSignals(False)
        if selected_row < 0 and self.sources_table.rowCount() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.sources_table.selectRow(selected_row)
        else:
            self.set_toc_entries([])
        self._update_action_state()
    def _on_source_monitor_item_changed(self, item: QTableWidgetItem) -> None:
        # Переключает background TOC monitoring только для сохранённого project_source.
        if item is None or int(item.column()) != 2:
            return
        source_id = int(item.data(Qt.ItemDataRole.UserRole) or 0)
        if source_id <= 0:
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        for source in self._sources:
            if int(source.get("id") or 0) == source_id:
                source["auto_check"] = 1 if enabled else 0
                break
        self.source_auto_check_changed.emit(source_id, enabled)
    def _on_lifecycle_changed(self, _index: int) -> None:
        value = str(self.lifecycle_combo.currentData() or "active")
        self.lifecycle_status_changed.emit(self._project_id, value)
    def set_toc_entries(self, entries: list[dict]) -> None:
        # Model reset is O(rows) data ownership only; Qt requests display roles lazily for visible cells.
        title_quality = analyze_source_toc_titles(entries)
        self._toc_entries = list(title_quality.get("entries") or [])
        self._source_toc_model.set_entries(self._toc_entries, self._chapter_links)
        self._update_source_toc_quality_label(title_quality)
        self._update_selection_label()
        self._update_action_state()
        self._update_link_action_state()
    def _update_source_toc_quality_label(self, quality: dict) -> None:
        # Показывает неблокирующую сводку по одинаковым названиям глав исходного TOC.
        issue_count = int(quality.get("issue_count") or 0)
        checked_count = int(quality.get("checked_count") or 0)
        if issue_count:
            affected = int(quality.get("affected_rows") or 0)
            self.source_toc_quality_label.setText(
                f"⚠ Одинаковые названия глав: {issue_count} групп · затронуто {affected} глав"
            )
            self.source_toc_quality_label.setStyleSheet("color:#b36b00; font-weight:600;")
            self.source_toc_quality_label.setToolTip(
                "\n".join(str(issue.get("message") or "") for issue in quality.get("issues") or [])
            )
            return
        self.source_toc_quality_label.setText(
            f"✅ Названия глав уникальны · проверено: {checked_count}" if checked_count else "Проверка TOC: —"
        )
        self.source_toc_quality_label.setStyleSheet("color:#218c4f;" if checked_count else "")
        self.source_toc_quality_label.setToolTip("")
    def update_toc_entries(self, updates: list[dict]) -> None:
        # Checkpoint hot-path: merge lightweight chapter metadata without full TOC reset/selection loss.
        if not updates:
            return
        by_index = {int(row.get("chapter_index") or 0): dict(row) for row in updates if int(row.get("chapter_index") or 0) > 0}
        for entry in self._toc_entries:
            patch = by_index.get(int(entry.get("chapter_index") or 0))
            if patch:
                entry.update(patch)
        if any("chapter_title" in row for row in updates if isinstance(row, dict)):
            title_quality = analyze_source_toc_titles(self._toc_entries)
            self._toc_entries = list(title_quality.get("entries") or [])
            self._source_toc_model.set_entries(self._toc_entries, self._chapter_links)
            self._update_source_toc_quality_label(title_quality)
        else:
            self._source_toc_model.update_entries(updates)
        self._update_action_state()
    def set_rulate_entries(self, entries: list[dict]) -> None:
        # Автоматически проверяет нумерацию каждого нового Rulate TOC snapshot перед показом таблицы.
        selected_ids = set(self._selected_rulate_chapter_ids())
        numbering = analyze_rulate_toc_numbering([dict(entry) for entry in entries])
        self._rulate_entries = list(numbering.get("entries") or [])
        issue_count = int(numbering.get("issue_count") or 0)
        counts = dict(numbering.get("counts") or {})
        if issue_count:
            parts = []
            if int(counts.get("gap") or 0):
                parts.append(f"пропуски: {int(counts.get('gap') or 0)}")
            if int(counts.get("duplicate") or 0):
                parts.append(f"дубли: {int(counts.get('duplicate') or 0)}")
            if int(counts.get("backwards") or 0):
                parts.append(f"назад: {int(counts.get('backwards') or 0)}")
            if int(counts.get("malformed") or 0):
                parts.append(f"без номера: {int(counts.get('malformed') or 0)}")
            detail = " · ".join(parts)
            self.rulate_numbering_label.setText(
                f"⚠ Нумерация Rulate: нарушений {issue_count}" + (f" · {detail}" if detail else "")
            )
            self.rulate_numbering_label.setStyleSheet("color:#c23b3b; font-weight:600;")
            self.rulate_numbering_label.setToolTip("\n".join(str(item.get("message") or "") for item in numbering.get("issues") or []))
        else:
            numbered_count = int(numbering.get("numbered_count") or 0)
            self.rulate_numbering_label.setText(
                f"✅ Нумерация Rulate без нарушений · проверено номерных глав: {numbered_count}"
                if self._rulate_entries else "Нумерация Rulate: —"
            )
            self.rulate_numbering_label.setStyleSheet("color:#218c4f;" if self._rulate_entries else "")
            self.rulate_numbering_label.setToolTip("")
        self._rulate_toc_model.set_entries(self._rulate_entries, self._chapter_links)
        if selected_ids:
            selection_model = self.rulate_table.selectionModel()
            selection_model.clearSelection()
            for row, entry in enumerate(self._rulate_entries):
                if int(entry.get("rulate_chapter_id") or 0) in selected_ids:
                    selection_model.select(
                        self._rulate_toc_model.index(row, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                    )
        self._update_link_action_state()
    def set_chapter_links(self, links: list[dict]) -> None:
        # Обновляет только model roles затронутых колонок; таблицы не пересоздаются.
        self._chapter_links = [dict(link) for link in links]
        self._rulate_toc_model.set_links(self._chapter_links)
        self._source_toc_model.set_links(self._chapter_links)
        self._update_link_action_state()
    @staticmethod
    def _status_brush(kind: str) -> QBrush:
        # Compatibility helper for code outside the model/view TOC path.
        return _status_brush_for(kind) or QBrush()
    @staticmethod
    def _format_ranges(values: list[int]) -> str:
        return _format_number_ranges(values)
    def _render_rulate_table(self) -> None:
        # Compatibility wrapper: model reset replaces imperative QTableWidget rendering.
        self._rulate_toc_model.set_entries(self._rulate_entries, self._chapter_links)
    def _apply_source_link_markers(self) -> None:
        # Compatibility wrapper: source link colors/tooltips are model roles.
        self._source_toc_model.set_links(self._chapter_links)
    def _selected_rulate_chapter_ids(self) -> list[int]:
        # Возвращает только явно выбранные Rulate-строки; пустой выбор никогда не означает «все» для ручной связи.
        selection = self.rulate_table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        result = []
        for model_index in sorted(rows, key=lambda index: index.row()):
            row = int(model_index.row())
            if 0 <= row < len(self._rulate_entries):
                rid = int(self._rulate_entries[row].get("rulate_chapter_id") or 0)
                if rid > 0:
                    result.append(rid)
        return list(dict.fromkeys(result))
    def _request_rulate_file_reupload(self) -> None:
        # Передаёт ID в видимом порядке Rulate; filename numbering никогда не определяет пары.
        ids = self._selected_rulate_chapter_ids()
        if not ids:
            QMessageBox.information(self, "Перевыкладка", "Выделите главы в таблице Rulate (Ctrl/Shift + клик)")
            return
        if self._account_id <= 0:
            QMessageBox.warning(self, "Перевыкладка", "У проекта нет привязанного Rulate-аккаунта")
            return
        self.file_reupload_requested.emit({
            "project_id": self._project_id,
            "account_id": self._account_id,
            "rulate_chapter_ids": ids,
        })

    def _selected_source_chapter_indexes_explicit(self) -> list[int]:
        # Возвращает только явный source selection для ручного mapping, без translator fallback «вся книга».
        selection = self.toc_table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        indexes: list[int] = []
        for model_index in rows:
            row = int(model_index.row())
            if 0 <= row < len(self._toc_entries):
                value = int(self._toc_entries[row].get("chapter_index") or 0)
                if value > 0:
                    indexes.append(value)
        return sorted(set(indexes))
    def _request_chapter_link(self) -> None:
        # Фиксирует выбранный N:M anchor между двумя независимыми вкладками.
        source = self._selected_source()
        source_indexes = self._selected_source_chapter_indexes_explicit()
        rulate_ids = self._selected_rulate_chapter_ids()
        if not source:
            QMessageBox.information(self, "Связь глав", "Сначала выберите источник")
            return
        if not source_indexes:
            QMessageBox.information(self, "Связь глав", "На вкладке «Источник» выделите одну или несколько глав")
            return
        if not rulate_ids:
            QMessageBox.information(self, "Связь глав", "На вкладке «Rulate» выделите одну или несколько глав")
            return
        self.chapter_link_requested.emit({
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "source_chapter_indexes": source_indexes,
            "rulate_chapter_ids": rulate_ids,
        })
    def _request_chapter_unlink(self) -> None:
        # Удаляет все связи выбранных Rulate-глав с текущим source; другие источники проекта не затрагиваются.
        source = self._selected_source()
        rulate_ids = self._selected_rulate_chapter_ids()
        if not source or not rulate_ids:
            QMessageBox.information(self, "Связь глав", "Выберите источник и главы Rulate, связи которых нужно удалить")
            return
        self.chapter_unlink_requested.emit({
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "rulate_chapter_ids": rulate_ids,
        })
    def _update_link_action_state(self) -> None:
        # Включает ручной mapping только когда обе стороны явно выбраны.
        if not hasattr(self, "link_chapters_button"):
            return
        has_source = self._selected_source() is not None
        has_source_rows = bool(self._selected_source_chapter_indexes_explicit())
        has_rulate_rows = bool(self._selected_rulate_chapter_ids())
        self.link_chapters_button.setEnabled(has_source and has_source_rows and has_rulate_rows)
        self.unlink_chapters_button.setEnabled(has_source and has_rulate_rows)
        self.file_reupload_button.setEnabled(
            has_rulate_rows and self._account_id > 0
            and not self._chapter_maintenance_busy and not self._chapter_ads_busy
            and not self._rulate_sync_busy and not self._source_toc_busy
        )
        selected_rulate_count = len(self._selected_rulate_chapter_ids())
        single = (
            selected_rulate_count == 1
            and self._account_id > 0
            and not self._chapter_maintenance_busy
            and not self._chapter_ads_busy
            and not self._rulate_sync_busy
        )
        if hasattr(self, "reupload_rulate_chapter_button"):
            self.reupload_rulate_chapter_button.setEnabled(single)
        if hasattr(self, "delete_rulate_chapter_button"):
            self.delete_rulate_chapter_button.setEnabled(single)
