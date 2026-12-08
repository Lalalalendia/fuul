from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.sources.parsers.site_profiles import SiteParserProfileStore

class NavigationEditorActions:
    def _reload_rulate_context(self) -> None:
        # Кэширует лёгкий Rulate TOC и source↔Rulate links для быстрых переключений внутри редактора.
        self._rulate_by_id = {
            int(row.get("rulate_chapter_id") or 0): dict(row)
            for row in self._store.list_rulate_chapter_metadata(self._project_id)
            if int(row.get("rulate_chapter_id") or 0) > 0
        }
        links: dict[int, list[int]] = {}
        for row in self._store.list_source_rulate_links(self._project_id, self._project_source_id):
            source_index = int(row.get("source_chapter_index") or 0)
            rid = int(row.get("rulate_chapter_id") or 0)
            if source_index <= 0 or rid <= 0:
                continue
            links.setdefault(source_index, []).append(rid)
        self._rulate_links_by_source_index = {
            source_index: sorted(set(values)) for source_index, values in links.items()
        }

    def _current_rulate_target(self) -> tuple[int, dict | None, int]:
        # Для one-chapter maintenance допускается только одна однозначная Rulate-глава.
        if self._current_chapter_index <= 0 or not isinstance(self._current_chapter, dict):
            return 0, None, 0
        direct = int(self._current_chapter.get("rulate_chapter_id") or 0)
        linked = list(self._rulate_links_by_source_index.get(self._current_chapter_index) or [])
        ids = sorted(set(([direct] if direct > 0 else []) + [value for value in linked if value > 0]))
        if len(ids) != 1:
            return 0, None, len(ids)
        rid = int(ids[0])
        return rid, self._rulate_by_id.get(rid), 1

    def _selected_chapter_indexes(self) -> list[int]:
        # Возвращает source chapter indexes выделенных строк; current row остаётся fallback для одиночного действия.
        rows = self.chapters_table.selectionModel().selectedRows(0)
        indexes = sorted({self._chapters_model.chapter_index_at(index.row()) for index in rows})
        indexes = [value for value in indexes if value > 0]
        if not indexes and self._current_chapter_index > 0:
            indexes = [self._current_chapter_index]
        return indexes

    def _selected_rulate_targets(self) -> tuple[list[int], list[int]]:
        # Сопоставляет каждую выделенную source-главу ровно одной существующей Rulate-главе и возвращает ambiguous indexes отдельно.
        rulate_ids: list[int] = []
        invalid_indexes: list[int] = []
        for chapter_index in self._selected_chapter_indexes():
            row = self._chapters_model.row_for_chapter(chapter_index)
            chapter = self._chapters[row] if 0 <= row < len(self._chapters) else {}
            direct = int(chapter.get("rulate_chapter_id") or 0)
            linked = list(self._rulate_links_by_source_index.get(chapter_index) or [])
            ids = sorted(set(([direct] if direct > 0 else []) + [value for value in linked if value > 0]))
            if len(ids) != 1 or ids[0] not in self._rulate_by_id:
                invalid_indexes.append(chapter_index)
                continue
            rulate_ids.append(ids[0])
        return list(dict.fromkeys(rulate_ids)), invalid_indexes

    def _selected_missing_translation_indexes(self) -> list[int]:
        # После показа полного source TOC не даёт случайно отправить на Rulate красную строку без русского текста.
        missing: list[int] = []
        for chapter_index in self._selected_chapter_indexes():
            row = self._chapters_model.row_for_chapter(chapter_index)
            chapter = self._chapters[row] if 0 <= row < len(self._chapters) else {}
            if int(chapter.get("translated_text_len") or 0) <= 0:
                missing.append(chapter_index)
        return missing

    def _refresh_rulate_chapter_actions(self) -> None:
        # Показывает текущий remote-state, а mass reupload включает только когда все выделенные строки имеют однозначную Rulate-связь.
        if not hasattr(self, "rulate_chapter_state_label"):
            return
        rid, entry, count = self._current_rulate_target()
        selected_indexes = self._selected_chapter_indexes()
        selected_ids, invalid_indexes = self._selected_rulate_targets()
        missing_translation_indexes = self._selected_missing_translation_indexes()
        if len(selected_indexes) > 1:
            text = f"Rulate: выбрано {len(selected_indexes)} · целей {len(selected_ids)}"
            if invalid_indexes:
                text += f" · без однозначной связи {len(invalid_indexes)}"
        elif self._current_chapter_index <= 0:
            text = "Rulate: выберите главу"
        elif count > 1:
            text = f"Rulate: связано несколько глав ({count}) — выберите связь в карточке книги"
        elif rid <= 0:
            text = "Rulate: не опубликована / не связана"
        elif entry is None:
            text = f"Rulate: ID {rid} отсутствует в текущем TOC snapshot"
        else:
            order = int(entry.get("toc_order") or 0)
            paid = "платная" if bool(int(entry.get("is_paid") or 0)) else "бесплатная"
            delayed = " · отложка" if bool(int(entry.get("is_delayed") or 0)) else ""
            text = f"Rulate: #{order or '—'} · ID {rid} · {paid}{delayed}"
        self.rulate_chapter_state_label.setText(text)
        reupload_available = bool(
            selected_ids
            and not invalid_indexes
            and not missing_translation_indexes
            and self._account_id > 0
            and not self._chapter_maintenance_busy
        )
        current_available = bool(rid > 0 and entry is not None and self._account_id > 0 and not self._chapter_maintenance_busy)
        self.reupload_rulate_chapter_button.setEnabled(reupload_available)
        self.delete_rulate_chapter_button.setEnabled(current_available)
        self.stop_chapter_maintenance_button.setEnabled(bool(self._chapter_maintenance_busy))

    def _request_rulate_chapter_reupload(self) -> None:
        # Подтверждает массовую перевыкладку выделенных строк и сохраняет dirty current chapter перед сборкой DB payload.
        chapter_indexes = self._selected_chapter_indexes()
        missing_translation_indexes = self._selected_missing_translation_indexes()
        if missing_translation_indexes:
            QMessageBox.information(
                self,
                "Перевыкладка",
                "Сначала заполните русский текст у выбранных глав: " + ", ".join(str(value) for value in missing_translation_indexes),
            )
            return
        rulate_ids, invalid_indexes = self._selected_rulate_targets()
        if invalid_indexes:
            QMessageBox.information(
                self,
                "Перевыкладка",
                "У части выбранных глав нет одной однозначно связанной главы Rulate: " + ", ".join(str(value) for value in invalid_indexes),
            )
            return
        if not rulate_ids:
            QMessageBox.information(self, "Перевыкладка", "У выбранных глав нет связанных глав Rulate")
            return
        if self._dirty and self._current_chapter_index in chapter_indexes:
            answer = QMessageBox.question(
                self,
                "Несохранённые изменения",
                "В редакторе есть несохранённые изменения. Сохранить их в БД перед перевыкладкой?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if answer != QMessageBox.StandardButton.Save or not self._save_current_to_db(show_status=False):
                return
            rulate_ids, invalid_indexes = self._selected_rulate_targets()
            if invalid_indexes or not rulate_ids:
                return
        count = len(rulate_ids)
        answer = QMessageBox.question(
            self,
            "Перевыложить выбранные главы",
            f"Перезаписать на Rulate выбранные главы: {count}?\n\n"
            "Текст И название каждой главы будут взяты из локального перевода, как в старом reimport. "
            "Платность и отложка сохранят текущие значения Rulate.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.chapter_reupload_requested.emit({
                "project_id": self._project_id,
                "account_id": self._account_id,
                "rulate_chapter_id": rulate_ids[0] if len(rulate_ids) == 1 else 0,
                "rulate_chapter_ids": rulate_ids,
                "project_source_id": self._project_source_id,
                "chapter_index": self._current_chapter_index,
                "chapter_indexes": chapter_indexes,
            })

    def _request_rulate_chapter_delete(self) -> None:
        rid, entry, count = self._current_rulate_target()
        if rid <= 0 or entry is None or count != 1:
            QMessageBox.information(self, "Удаление главы", "У текущей главы нет одной однозначно связанной главы Rulate")
            return
        title = str(entry.get("chapter_title") or self.title_edit.text() or f"ID {rid}")
        answer = QMessageBox.warning(
            self,
            "Удалить главу с Rulate",
            f"Удалить с Rulate ТОЛЬКО текущую главу?\n\n{title}\nID: {rid}\n\n"
            "Локальный исходник, перевод и несохранённые правки редактора не удаляются.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.chapter_delete_requested.emit({
                "project_id": self._project_id,
                "account_id": self._account_id,
                "rulate_chapter_id": rid,
                "project_source_id": self._project_source_id,
                "chapter_index": self._current_chapter_index,
            })

    def set_chapter_maintenance_busy(self, busy: bool) -> None:
        # Блокирует Rulate-actions на время одиночной или массовой maintenance операции.
        self._chapter_maintenance_busy = bool(busy)
        self._refresh_rulate_chapter_actions()
        if self._chapter_maintenance_busy:
            self.status_label.setText("Rulate: операция с выбранными главами…")

    def apply_chapter_maintenance_result(self, result: object) -> None:
        # Обновляет editor snapshot после delete либо одиночной/массовой перевыкладки и показывает partial batch результат.
        data = dict(result) if isinstance(result, dict) else {}
        if int(data.get("project_id") or 0) != self._project_id:
            return
        action = str(data.get("action") or "")
        current = self._current_chapter_index
        self._reload_rulate_context()
        self._load_chapters()
        if current > 0:
            self._select_chapter(current)
        if action == "delete":
            self.status_label.setText("Rulate: текущая глава удалена; локальный перевод сохранён")
            return
        succeeded = len([value for value in (data.get("rulate_chapter_ids") or []) if int(value or 0) > 0])
        failed = len([item for item in (data.get("failed_chapters") or []) if isinstance(item, dict)])
        total = max(succeeded + failed, int(data.get("total") or 0))
        self.status_label.setText(f"Rulate: перевыложено {succeeded}/{total or succeeded}; ошибок {failed}")

    def set_chapter_maintenance_error(self, message: str) -> None:
        self._chapter_maintenance_busy = False
        self._refresh_rulate_chapter_actions()
        self.status_label.setText(f"Rulate: {str(message or 'ошибка операции')}")

    def _request_reorder_chapters(self, ordered_chapter_ids: list[int]) -> None:
        # Сохраняет drag/drop как canonical source order и инвалидирует path-sensitive translator caches.
        if self._dirty:
            QMessageBox.warning(self, "Порядок глав", "Сначала сохраните или отмените изменения текущей главы, затем перетащите её снова.")
            return
        if self._chapter_maintenance_busy or activity_registry.is_busy(
            "translation", "source", "publish", "qc", "backup", "project_delete", "chrome"
        ):
            QMessageBox.warning(self, "Порядок глав", "Нельзя менять порядок во время перевода, QC, обновления источника или публикации.")
            return
        current_id = int((self._current_chapter or {}).get("id") or 0)
        try:
            # Кэши удаляются до DB commit: если commit не удастся, будет только безопасный cache miss.
            invalidated = self._translation_project_manager.invalidate_chapter_order_artifacts()
            review_cache = self._quality_store.clear_post_review_cache(project_source_id=self._project_source_id)
            result = self._store.reorder_source_chapters(
                project_source_id=self._project_source_id,
                ordered_chapter_ids=list(ordered_chapter_ids or []),
            )
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Порядок глав", str(exc))
            return
        if int(result.get("changed") or 0) <= 0:
            return
        index_by_id = {int(key): int(value) for key, value in dict(result.get("chapter_index_by_id") or {}).items()}
        target_index = index_by_id.get(current_id, 0) if current_id > 0 else 0
        self._reload_rulate_context()
        self._initial_chapter_index = target_index or self._initial_chapter_index
        self._load_chapters()
        if target_index > 0:
            self._select_chapter(target_index)
        changed_indexes = list(result.get("changed_chapter_indexes") or [])
        self.status_label.setText(
            f"↕ Порядок сохранён: перемещено {int(result.get('changed') or 0)} строк; "
            f"индексы {min(changed_indexes) if changed_indexes else '—'}–{max(changed_indexes) if changed_indexes else '—'}; "
            f"ChapterContext/cache invalidated={int(invalidated.get('files_removed') or 0)}, review={int(review_cache or 0)}"
        )

    def _load_chapters(self) -> None:
        # Показывает canonical source TOC целиком: отсутствующий перевод остаётся видимой красной строкой
        # и может быть заполнен вручную прямо в редакторе. Большой body/HTML по-прежнему читается lazy.
        self._chapters = self._store.list_source_chapter_summaries(
            self._project_source_id,
        )
        self._chapters_model.set_title_rules(SiteParserProfileStore().load_title_rules())
        self._chapters_model.set_chapters(self._chapters)
        self._refresh_global_qc_panel(self._chapters)
        if self._chapters:
            initial_row = self._chapters_model.row_for_chapter(self._initial_chapter_index)
            self.chapters_table.selectRow(initial_row if initial_row >= 0 else 0)
        else:
            self._clear_editor()
            self.status_label.setText("В БД нет глав источника")

