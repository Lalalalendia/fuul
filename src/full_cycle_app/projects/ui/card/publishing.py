from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.translation.selection import missing_translation_indexes, selectable_translation_entries
from full_cycle_app.ui.preferences import ui_preferences
from .glossary_selection import GlossaryChapterSelectionDialog
from .chapter_selection import ChapterActionSelectionDialog

class PublishingProjectCardActions:
    def _translation_request_payload(self) -> dict | None:
        # Открывает picker только для собранных source-глав и отдельно показывает пропуски исходника.
        if getattr(self, "project_post_review", None) is not None and self.project_post_review.is_running():
            QMessageBox.information(self, "Перевод", "Сначала завершите текущую перепроверку")
            return None
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Источник", "Сначала выберите источник")
            return None
        if not self._toc_entries:
            QMessageBox.information(self, "Оглавление", "У выбранного источника нет TOC")
            return None
        available_entries = selectable_translation_entries(self._toc_entries)
        if not available_entries:
            QMessageBox.information(self, "Перевод", "Нет собранных source-глав для перевода")
            return None
        dialog = ChapterActionSelectionDialog(
            available_entries,
            action="translate",
            initial_indexes=self._selected_translation_chapter_indexes(),
            missing_indexes=missing_translation_indexes(self._toc_entries),
            parent=self,
        )
        dialog.url_activated.connect(lambda url: self.open_project_url_requested.emit(self._project_id, str(url)))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        chapter_indexes = dialog.selected_chapter_indexes()
        if not chapter_indexes:
            return None
        return {
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "chapter_indexes": chapter_indexes,
            "translation_mode": str(self.translation_mode_combo.currentData() or "gemini_api"),
        }

    def _on_translation_mode_changed(self, *_args) -> None:
        mode = str(self.translation_mode_combo.currentData() or "gemini_api")
        ui_preferences.set("project_card.translation.mode", mode)
        self.add_translation_keys_button.setVisible(mode == "gemini_api")
        if mode == "ai_studio_web":
            self.translate_button.setToolTip("Перевести выбранные source-главы через веб-панель Google AI Studio")
        else:
            self.translate_button.setToolTip("Перевести выбранные source-главы через Gemini API")

    def _request_translation(self) -> None:
        # Ручной перевод всегда получает явный выбор глав перед Gemini settings/preflight.
        payload = self._translation_request_payload()
        if payload is not None:
            self.translate_requested.emit(payload)

    def _available_glossary_entries(self) -> list[dict]:
        # Глоссарий можно строить только по реально собранному working source; несобранный TOC в выбор не попадает.
        result = []
        for entry in self._toc_entries:
            if str(entry.get("parse_status") or "") != "saved":
                continue
            working_len = int(entry.get("edited_text_len") or 0) if str(entry.get("edited_at") or "").strip() else int(entry.get("normalized_text_len") or entry.get("working_text_len") or entry.get("text_len") or 0)
            if int(entry.get("chapter_index") or 0) <= 0 or working_len <= 0:
                continue
            result.append(dict(entry))
        return result

    def _current_glossary_initial_indexes(self, available: list[dict]) -> list[int]:
        # Текущий source selection используется только как удобный preselect, но больше не определяет glossary scope неявно.
        allowed = {int(entry.get("chapter_index") or 0) for entry in available}
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        return sorted({
            int(self._toc_entries[int(index.row())].get("chapter_index") or 0)
            for index in selected_rows
            if 0 <= int(index.row()) < len(self._toc_entries)
            and int(self._toc_entries[int(index.row())].get("chapter_index") or 0) in allowed
        })

    def _choose_glossary_payload(self, *, new_only: bool) -> dict | None:
        # Открывает независимый выбор exact собранных глав для glossary-only session.
        if getattr(self, "project_post_review", None) is not None and self.project_post_review.is_running():
            QMessageBox.information(self, "Глоссарий", "Сначала завершите текущую перепроверку")
            return None
        source = self._selected_source()
        if not source:
            QMessageBox.information(self, "Глоссарий", "Сначала выберите источник")
            return None
        available = self._available_glossary_entries()
        if not available:
            QMessageBox.information(self, "Глоссарий", "Сначала соберите source-текст хотя бы одной главы")
            return None
        dialog = GlossaryChapterSelectionDialog(
            available,
            initial_indexes=self._current_glossary_initial_indexes(available),
            new_only=new_only,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        chapter_indexes = dialog.selected_chapter_indexes()
        if not chapter_indexes:
            return None
        return {
            "project_id": self._project_id,
            "project_source_id": int(source.get("id") or 0),
            "chapter_indexes": chapter_indexes,
        }

    def _request_glossary_generation(self) -> None:
        # Глоссарий имеет собственный explicit chapter picker и не наследует диапазон перевода/сбора текста.
        payload = self._choose_glossary_payload(new_only=False)
        if payload is not None:
            self.glossary_generate_requested.emit(payload)

    def _request_new_glossary_generation(self) -> None:
        # Пользователь сначала выбирает собранные главы; владелец затем вычитает уже обработанные generation-map главы.
        payload = self._choose_glossary_payload(new_only=True)
        if payload is not None:
            self.glossary_generate_new_requested.emit(payload)

    def _update_selection_label(self) -> None:
        # Показывает фактический диапазон, который уйдёт в старый text parser.
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        if not selected_rows:
            self.selection_label.setText(f"Без выбора: сбор и перевод всех {len(self._toc_entries)} глав")
            return
        start_idx, end_idx = self._get_selected_toc_range()
        translation_count = len(self._selected_translation_chapter_indexes())
        if end_idx is None:
            self.selection_label.setText(f"Сбор текста: с #{start_idx} до конца | Перевод: выбранных глав {translation_count}")
        else:
            self.selection_label.setText(f"Сбор текста: диапазон #{start_idx}–#{end_idx} | Перевод: выбранных глав {translation_count}")

    def _update_action_state(self) -> None:
        # Синхронизирует доступность кнопок с наличием source и загруженного TOC.
        selected_source = self._selected_source()
        has_source = selected_source is not None
        self.collect_source_toc_button.setEnabled(self._source_toc_busy or has_source)
        exchange_ready = bool(selected_source and int(selected_source.get("id") or 0) > 0) and not self._chapter_exchange_is_busy()
        # Keep state refresh tolerant to partial/older UI layouts. This also makes
        # initialization robust if a selectionChanged signal fires before all
        # optional action widgets have been attached.
        for button_name in (
            "export_source_chapters_button",
            "export_translation_chapters_button",
            "reimport_chapters_button",
        ):
            button = getattr(self, button_name, None)
            if button is not None:
                button.setEnabled(exchange_ready)
        can_work = has_source and bool(self._toc_entries)
        self.parse_text_button.setEnabled(can_work and not self.stop_text_button.isEnabled() and not self.stop_translation_button.isEnabled())
        self.manual_source_text_button.setEnabled(can_work and not self.stop_text_button.isEnabled() and not self.stop_translation_button.isEnabled())
        self.translate_button.setEnabled(can_work and not self.stop_text_button.isEnabled() and not self.stop_translation_button.isEnabled() and not self.stop_publish_button.isEnabled())
        self.publish_button.setEnabled(can_work and not self.stop_text_button.isEnabled() and not self.stop_translation_button.isEnabled() and not self.stop_publish_button.isEnabled())

    def _selected_publish_chapter_indexes(self) -> list[int]:
        # Возвращает current table preselect; при «Вся книга» preselect-ит все реально готовые к выкладке главы.
        available = {
            int(entry.get("chapter_index") or 0)
            for entry in self._publishable_entries()
            if int(entry.get("chapter_index") or 0) > 0
        }
        if str(self.publish_mode_combo.currentData() or "selected") == "book":
            return sorted(available)
        selection = self.toc_table.selectionModel()
        selected_rows = selection.selectedRows() if selection is not None else []
        indexes = {
            int(self._toc_entries[int(model_index.row())].get("chapter_index") or 0)
            for model_index in selected_rows
            if 0 <= int(model_index.row()) < len(self._toc_entries)
        }
        return sorted(indexes & available)

    def _publishable_entries(self) -> list[dict]:
        # Добавляет publish picker-у только свежий русский title/status редактора, не меняя остальные TOC-поля.
        source = self._selected_source()
        editor_by_index: dict[int, dict] = {}
        if source and self._project_store is not None:
            summaries = self._project_store.list_source_chapter_summaries(
                int(source.get("id") or 0),
                translated_only=True,
            )
            editor_by_index = {
                int(row.get("chapter_index") or 0): row
                for row in summaries
                if int(row.get("chapter_index") or 0) > 0
            }

        result: list[dict] = []
        for entry in self._toc_entries:
            row = dict(entry)
            editor_state = editor_by_index.get(int(row.get("chapter_index") or 0))
            if editor_state:
                for key in ("translated_html_head", "translation_status", "translation_error", "translated_text_len"):
                    row[key] = editor_state.get(key)
            if int(row.get("chapter_index") or 0) <= 0:
                continue
            if str(row.get("publish_status") or "").strip() == "published":
                continue
            if str(row.get("translation_status") or "").strip() not in {"translated", "edited"}:
                continue
            if int(row.get("translated_text_len") or 0) <= 0:
                continue
            result.append(row)
        return result

