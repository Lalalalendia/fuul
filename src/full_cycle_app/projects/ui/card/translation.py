from __future__ import annotations

from PyQt6.QtCore import QModelIndex
from PyQt6.QtWidgets import QMessageBox

class TranslationProjectCardActions:
    def set_translation_mode(self, mode: str) -> None:
        clean = str(mode or "gemini_api")
        index = self.translation_mode_combo.findData(clean)
        if index >= 0:
            self.translation_mode_combo.setCurrentIndex(index)

    def set_live_translation_keys_enabled(self, enabled: bool) -> None:
        # Кнопка активна только после фактического старта TranslationEngine phase, не во время glossary/preparing.
        self.add_translation_keys_button.setEnabled(
            bool(enabled) and str(self.translation_mode_combo.currentData() or "gemini_api") == "gemini_api"
        )

    def set_publish_busy(self, busy: bool) -> None:
        # Блокирует операции карточки на время existing Rulate uploader и включает cooperative stop.
        is_busy = bool(busy)
        self._publish_busy = is_busy
        self.ad_book_settings.setEnabled(
            not is_busy and not self._chapter_ads_busy and self._project_store is not None and self._account_id > 0
        )
        self.add_source_button.setEnabled(not is_busy)
        self.delete_button.setEnabled(not is_busy)
        self.sources_table.setEnabled(not is_busy)
        self.collect_source_toc_button.setEnabled((not is_busy) and (not self._source_toc_busy) and self._selected_source() is not None)
        self.parse_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.manual_source_text_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.translate_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.publish_button.setEnabled((not is_busy) and bool(self._toc_entries))
        self.stop_publish_button.setEnabled(is_busy)
        self.project_glossary.set_busy(is_busy)
        if is_busy:
            self.operation_status.setText("Rulate: выкладываю переведённые главы…")

    def set_rulate_sync_counts(self, counts: dict) -> None:
        # Показывает durable Rulate TOC/text counters без чтения содержимого глав в UI.
        data = dict(counts) if isinstance(counts, dict) else {}
        total = int(data.get("total") or 0)
        synced = int(data.get("synced") or 0)
        failed = int(data.get("failed") or 0)
        suffix = f" | ошибок: {failed}" if failed else ""
        self.rulate_sync_label.setText(f"TOC: {total} | тексты: {synced}/{total}{suffix}")
        self.rulate_text_sync_button.setEnabled((not self._rulate_sync_busy) and total > 0 and self._account_id > 0)

    def set_rulate_sync_busy(self, busy: bool, *, mode: str = "") -> None:
        # Блокирует Rulate sync controls на время одного browser run и включает cooperative stop.
        self._rulate_sync_busy = bool(busy)
        can_start = (not self._rulate_sync_busy) and self._account_id > 0
        self.rulate_toc_sync_button.setEnabled(can_start)
        self.rulate_text_sync_button.setEnabled(can_start and int(self.rulate_chapters_label.text() or 0) > 0)
        self.stop_rulate_sync_button.setEnabled(self._rulate_sync_busy)
        if self._rulate_sync_busy:
            self.operation_status.setText("Rulate: собираю оглавление…" if str(mode) == "toc" else "Rulate: собираю тексты глав…")
        self._update_link_action_state()

    def set_project_glossary(self, glossary: object) -> None:
        # Загружает project-local glossary snapshot и инвалидирует book-wide consistency audit.
        self.project_glossary.set_glossary(glossary)
        if self.project_term_consistency is not None:
            self.project_term_consistency.mark_dirty()
        if getattr(self, "project_post_review", None) is not None:
            self.project_post_review.mark_dirty()

    def mark_project_glossary_saved(self) -> None:
        # Сбрасывает marker несохранённых glossary-правок после durable project save.
        self.project_glossary.mark_saved()

    def set_operation_status(self, text: str) -> None:
        # Показывает текущий результат операции внутри карточки проекта; рекламные сообщения дублируются на рекламной вкладке.
        value = str(text or "")
        self.operation_status.setText(value)
        if hasattr(self, "chapter_ads_operation_label") and (self._chapter_ads_busy or "реклам" in value.lower()):
            self.chapter_ads_operation_label.setText(value)

    def set_progress(self, value: int) -> None:
        # Обновляет общий progress и отдельный progress рекламной вкладки, когда активна реклама.
        normalized = max(0, min(100, int(value or 0)))
        self.progress.setValue(normalized)
        if self._chapter_ads_busy and hasattr(self, "chapter_ads_progress"):
            self.chapter_ads_progress.setValue(normalized)

    def show_translation_tasks_tab(self) -> None:
        # Любой ручной запуск glossary/translation переводит карточку на live-очередь задач.
        index = int(getattr(self, "_translation_tasks_tab_index", -1))
        if index >= 0:
            self.tabs.setCurrentIndex(index)

    def set_translation_progress(self, value: int) -> None:
        # Синхронно обновляет общий project progress и progress на вкладке Gemini-задач.
        normalized = max(0, min(100, int(value or 0)))
        self.progress.setValue(normalized)
        self.translation_tasks.set_progress(normalized)

    def set_translation_task_stage(self, text: str) -> None:
        # Показывает текущую glossary/translation фазу непосредственно на вкладке задач.
        self.translation_tasks.set_phase(str(text or "Gemini Translator"))

    def set_translation_network_state(self, state: dict | None) -> None:
        # Передаёт transport health на вкладку Gemini-задач карточки проекта.
        self.translation_tasks.set_network_state(state)

    def set_translation_tasks(self, tasks: list[dict] | None) -> None:
        # Передаёт полный compact existing queue snapshot при открытии карточки/новой сессии.
        self.translation_tasks.set_tasks(tasks)

    def apply_translation_task_delta(self, event: dict | None) -> None:
        # Применяет live task diff без полного reset model/view таблицы.
        self.translation_tasks.apply_delta(event)

    def clear_translation_tasks(self) -> None:
        # Очищает предыдущий task snapshot непосредственно перед новым запуском Gemini.
        self.translation_tasks.clear()
        self.translation_tasks.set_phase("Gemini Translator: подготовка")

    def append_log(self, message: str) -> None:
        # Дублирует raw diagnostics в технический лог и строит компактную операторскую ленту событий.
        if hasattr(self, "project_logs"):
            self.project_logs.append_message(str(message or ""))
        else:
            self.log.appendPlainText(str(message or ""))

    def clear_operation_log(self) -> None:
        # Очищает обе проекции журнала и progress перед новой операцией проекта.
        if hasattr(self, "project_logs"):
            self.project_logs.clear()
        else:
            self.log.clear()
        self.progress.setValue(0)
        if hasattr(self, "chapter_ads_progress"):
            self.chapter_ads_progress.setValue(0)

    def _selected_source(self) -> dict | None:
        # Возвращает словарь выбранного source из ProjectStore projection.
        row = self.sources_table.currentRow()
        if row < 0 or row >= len(self._sources):
            return None
        return self._sources[row]

    def _on_source_toc_action_clicked(self) -> None:
        # Одна кнопка запускает сбор TOC либо останавливает уже запущенный процесс.
        if self._source_toc_busy:
            self.stop_source_requested.emit()
            return
        self._request_selected_source_toc()

    def _request_selected_source_toc(self) -> None:
        # Запускает catalog scan по URL именно выделенной строки, в том числе discovery-only source без Source ID.
        if getattr(self, "project_post_review", None) is not None and self.project_post_review.is_running():
            QMessageBox.information(self, "Источник", "Сначала завершите текущую перепроверку")
            return
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Источник", "Сначала выберите источник")
            return
        source_url = str(source.get("source_url") or "").strip()
        if not source_url:
            QMessageBox.warning(self, "Источник", "У выбранного источника нет URL")
            return
        payload = dict(source)
        payload["project_id"] = self._project_id
        payload["source_url"] = source_url
        self.source_toc_requested.emit(payload)

    def _on_source_double_clicked(self, index: QModelIndex) -> None:
        # URL источника открывается двойным кликом по любой ячейке его строки.
        _ = index
        self._open_selected_source()

    def _on_source_selection_changed(self) -> None:
        # Запрашивает TOC выбранного source у владельца карточки.
        source = self._selected_source()
        source_book_id = int(source.get("source_book_id") or 0) if source else 0
        if source_book_id > 0:
            self.source_selected.emit(source_book_id)
        else:
            self.set_toc_entries([])
        self._update_action_state()

    def _on_toc_double_clicked(self, item: QModelIndex) -> None:
        # Открывает редактор только по двойному клику на название уже собранной source-главы.
        if item.column() != 1:
            return
        row = int(item.row())
        if row < 0 or row >= len(self._toc_entries):
            return
        source = self._selected_source()
        entry = self._toc_entries[row]
        if not source or str(entry.get("parse_status") or "") != "saved":
            QMessageBox.information(self, "Source-глава", "Сначала соберите текст этой главы")
            return
        self.source_chapter_open_requested.emit(
            {
                "project_source_id": int(source.get("id") or 0),
                "chapter_index": int(entry.get("chapter_index") or 0),
            }
        )

    def _on_toc_clicked(self, item: QModelIndex) -> None:
        # Открывает reimport-style редактор при клике на состояние готового русского перевода.
        if item.column() != 4:
            return
        row = int(item.row())
        if row < 0 or row >= len(self._toc_entries):
            return
        source = self._selected_source()
        entry = self._toc_entries[row]
        status = str(entry.get("translation_status") or "")
        if not source or status not in {"translated", "edited", "stale"} or int(entry.get("translated_text_len") or 0) <= 0:
            return
        self.translated_chapter_open_requested.emit({
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "chapter_index": int(entry.get("chapter_index") or 0),
        })

    def _selected_translation_chapter_indexes(self) -> list[int]:
        # Возвращает exact выбранные строки для translator; без выбора переводятся все TOC-главы.
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        rows = [int(index.row()) for index in selected_rows] if selected_rows else list(range(len(self._toc_entries)))
        indexes = [
            int(self._toc_entries[row].get("chapter_index") or 0)
            for row in rows
            if 0 <= row < len(self._toc_entries)
        ]
        return sorted({value for value in indexes if value > 0})

    def _get_selected_toc_range(self) -> tuple[int, int | None]:
        # Повторяет source-parser семантику: нет выбора = все, одна строка = с неё до конца, несколько = min..max.
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        if not selected_rows:
            return 1, None

        chapter_indexes = sorted({
            int(self._toc_entries[int(model_index.row())].get("chapter_index") or 0)
            for model_index in selected_rows
            if 0 <= int(model_index.row()) < len(self._toc_entries)
            and int(self._toc_entries[int(model_index.row())].get("chapter_index") or 0) > 0
        })
        if not chapter_indexes:
            return 1, None
        if len(chapter_indexes) == 1:
            return chapter_indexes[0], None
        return chapter_indexes[0], chapter_indexes[-1]

    def _request_manual_source_text(self) -> None:
        # Открывает ручной paste-редактор ровно для одной выбранной TOC-главы.
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Источник", "Сначала выберите источник")
            return
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        if len(selected_rows) != 1:
            QMessageBox.information(self, "Ручной текст", "Выберите ровно одну главу в таблице источника")
            return
        row = int(selected_rows[0].row())
        if row < 0 or row >= len(self._toc_entries):
            return
        entry = dict(self._toc_entries[row])
        self.manual_source_text_requested.emit(
            {
                "project_id": self._project_id,
                "project_source_id": int(source.get("id") or 0),
                "chapter_index": int(entry.get("chapter_index") or 0),
                "chapter_title": str(entry.get("chapter_title") or ""),
                "chapter_url": str(entry.get("chapter_url") or ""),
            }
        )

    def _request_parse_text(self) -> None:
        # Формирует запрос на сбор текста из текущего source и выбранного диапазона TOC.
        if getattr(self, "project_post_review", None) is not None and self.project_post_review.is_running():
            QMessageBox.information(self, "Источник", "Сначала завершите текущую перепроверку")
            return
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Источник", "Сначала выберите источник")
            return
        if not self._toc_entries:
            QMessageBox.information(self, "Оглавление", "У выбранного источника нет TOC")
            return
        start_idx, end_idx = self._get_selected_toc_range()
        self.parse_text_requested.emit(
            {
                "project_id": self._project_id,
                "source": dict(source),
                "start_chapter_index": start_idx,
                "end_chapter_index": end_idx,
            }
        )

