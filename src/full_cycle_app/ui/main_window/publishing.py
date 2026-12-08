from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox
from full_cycle_app.common.activity import activity_registry

class PublishingMainWindowActions:
    def _publish_project_chapters(self, payload: object) -> None:
        # Подтверждает explicit selection/whole-book publish и запускает existing VisualChapterUploadWorker.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        account_id = int(data.get("account_id") or 0)
        indexes = sorted({int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0})
        if project_id <= 0 or project_source_id <= 0 or account_id <= 0 or not indexes:
            QMessageBox.warning(self._project_card or self, "Выкладка", "Не выбран проект, аккаунт или главы")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, "Выкладка", "Сначала завершите source-операцию")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Выкладка", "Сначала завершите Gemini Translator")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Выкладка", "Другая выкладка уже выполняется")
            return
        if self._chapter_ads_controller.is_running():
            QMessageBox.information(self._project_card or self, "Выкладка", "Сначала завершите обновление рекламы в главах")
            return
        if self._chapter_maintenance_controller.is_running():
            QMessageBox.information(self._project_card or self, "Выкладка", "Сначала завершите перевыкладку/удаление выбранной Rulate-главы")
            return
        account = self._project_store.get_account(account_id)
        publishability = self._project_store.summarize_publishability(project_source_id, indexes)
        ready = int(publishability.get("ready") or 0)
        already = int(publishability.get("published") or 0)
        unready = int(publishability.get("unready") or 0)
        if ready <= 0:
            QMessageBox.information(self._project_card or self, "Выкладка", "Нет новых готовых переводов для выкладки")
            return
        mode_text = "всю книгу" if str(data.get("mode") or "selected") == "book" else "выбранные главы"
        ads_free = bool(data.get("ads_free", True))
        ads_paid = bool(data.get("ads_paid", False))
        default_subscription = bool(data.get("subscription", True))
        default_delayed = bool(data.get("delayed", True))
        selected_set = set(indexes)
        option_by_index: dict[int, tuple[bool, bool]] = {}
        for raw in data.get("chapter_options", []) or []:
            if not isinstance(raw, dict):
                continue
            chapter_index = int(raw.get("chapter_index") or 0)
            if chapter_index not in selected_set:
                continue
            option_by_index[chapter_index] = (
                bool(raw.get("subscription", default_subscription)),
                bool(raw.get("delayed", default_delayed)),
            )
        chapter_options = tuple(
            (
                chapter_index,
                option_by_index.get(chapter_index, (default_subscription, default_delayed))[0],
                option_by_index.get(chapter_index, (default_subscription, default_delayed))[1],
            )
            for chapter_index in indexes
        )
        paid_count = sum(1 for _idx, paid, _delayed in chapter_options if paid)
        delayed_count = sum(1 for _idx, _paid, delayed in chapter_options if delayed)
        ad_mode = f"бесплатные={'да' if ads_free else 'нет'}, платные={'да' if ads_paid else 'нет'}"
        schedule_mode = str(data.get("schedule_mode") or "fixed")
        spread_duration_sec = float(data.get("spread_duration_sec") or 0.0)
        if schedule_mode == "spread":
            schedule_text = f"равномерно за {spread_duration_sec / 3600.0:g} ч (Chrome не закрывается)"
            if ready == 1:
                schedule_text += "; единственная глава — сразу"
        else:
            schedule_text = f"пауза {float(data.get('delay_sec') or 0.0):g} с"
        answer = QMessageBox.question(
            self._project_card or self,
            "Выложить на Rulate",
            f"Аккаунт: {str((account or {}).get('login') or '—')}\n"
            f"Режим: {mode_text}\nГотово к выкладке: {ready}\n"
            f"Уже выложено: {already}\nНе готово: {unready}\n"
            f"Платно: {paid_count}/{len(indexes)}\nОтложка: {delayed_count}/{len(indexes)}\n"
            f"Реклама: {ad_mode}\nРитм: {schedule_text}\n\nНачать выкладку?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._active_publisher_project_id = project_id
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.clear_operation_log()
            card.set_publish_busy(True)
            card.append_log(
                f"[PUBLISH] requested | mode={data.get('mode')} | ready={ready} | already={already} | unready={unready}"
            )
        try:
            from full_cycle_app.publishing.controller import PublishRequest

            self._publisher_controller.start(PublishRequest(
                project_id=project_id,
                project_source_id=project_source_id,
                account_id=account_id,
                chapter_indexes=tuple(indexes),
                chapter_options=chapter_options,
                delayed=default_delayed,
                subscription=default_subscription,
                delay_sec=max(0.0, float(data.get("delay_sec") or 0.0)),
                schedule_mode=schedule_mode,
                spread_duration_sec=spread_duration_sec,
                ads_free=ads_free,
                ads_paid=ads_paid,
            ))
        except (ValueError, RuntimeError) as exc:
            self._active_publisher_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_publish_busy(False)
            QMessageBox.warning(self._project_card or self, "Выкладка", str(exc))
            return
        self._refresh_project_row(project_id)
        self._select_project_by_id(project_id)
        self._refresh_project_card(project_id)

    def _stop_publish(self) -> None:
        # Передаёт cooperative stop активному existing uploader.
        self._publisher_controller.stop()

    def _on_publisher_log(self, message: str) -> None:
        # Пишет publisher diagnostics в консоль и отдельную вкладку логов активной карточки.
        self._append_log(str(message or ""))

    def _on_publisher_progress(self, value: int) -> None:
        # Синхронизирует прогресс визуального uploader с карточкой и нижней полосой главного окна.
        normalized = max(0, min(100, int(value or 0)))
        project_id = int(self._active_publisher_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_progress(normalized)
        self.progress.setRange(0, 100)
        self.progress.setValue(normalized)
        self.progress.setVisible(True)

    def _on_publisher_busy(self, busy: bool) -> None:
        # Включает publish controls и отражает browser-heavy операцию в общем idle registry.
        is_busy = bool(busy)
        activity_registry.set_active("publish", is_busy)
        project_id = int(self._active_publisher_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_publish_busy(is_busy)
        if is_busy:
            self.status.setText(f"Проект {project_id}: выкладка на Rulate")
            self.progress.setVisible(True)
        else:
            self.progress.setVisible(False)

    def _on_publisher_chapter_published(self, result: object) -> None:
        # Обновляет обе TOC-вкладки сразу после каждой успешной главы: publisher уже знает ID, доступ и сохранённый HTML.
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or 0)
        if project_id <= 0:
            return
        card = self._project_card
        if card is not None and card.project_id == project_id:
            self._load_rulate_toc_in_card(project_id)
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
            card.set_rulate_sync_counts(self._project_store.rulate_sync_counts(project_id))
        self._refresh_project_row(project_id)
        self._select_project_by_id(project_id)
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            self._invalidate_auto_existing_cache(project_id)
            chapter_index = int(data.get("chapter_index") or 0)
            self._auto_log(
                f"Глава опубликована; Rulate ID={int(data.get('rulate_chapter_id') or 0)}",
                project_id=project_id,
                stage="publish",
                chapter=chapter_index,
            )
            self._auto_advance_cursor_from_db()

    def _on_publisher_finished(self, result: object) -> None:
        # Обновляет проект/TOC после terminal existing upload и показывает краткий итог без изменения опубликованного текста.
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or self._active_publisher_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_publish_busy(False)
            card.set_progress(100 if not data.get("stopped") else card.progress.value())
            card.set_operation_status(
                f"Выкладка: готово {int(data.get('published') or 0)}, ошибок {int(data.get('failed') or 0)}"
                + ("; остановлено" if data.get("stopped") else "")
            )
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
        if project_id > 0:
            self._refresh_project_row(project_id)
        self._reload_accounts()
        if project_id > 0:
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self.status.setText("Выкладка остановлена" if data.get("stopped") else "Выкладка завершена")
        mixed = getattr(self, "_mixed_file_publish_started", None)
        if mixed is not None and int(mixed.get("project_id") or 0) == project_id:
            summary = (
                f"Замена: {int(mixed['replaced'])}; новых опубликовано: "
                f"{int(data.get('published') or 0)}/{int(mixed['new_total'])}; "
                f"ошибок: {int(data.get('failed') or 0)}"
            )
            if card is not None and card.project_id == project_id:
                card.set_operation_status(summary)
            self._append_log(f"[MIXED REUPLOAD] {summary}")
            self.status.setText(summary)
            self._mixed_file_publish_started = None
        self.progress.setVisible(False)
        self._active_publisher_project_id = None
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            if data.get("stopped") or int(data.get("failed") or 0) > 0:
                self._auto_pause(
                    f"Выкладка завершена не полностью: опубликовано={int(data.get('published') or 0)}, ошибок={int(data.get('failed') or 0)}"
                )
            else:
                self._auto_log(
                    f"Выкладка завершена; опубликовано: {int(data.get('published') or 0)}",
                    project_id=project_id,
                    stage="publish",
                )
                self._auto_complete_current_project()

    def _on_publisher_failed(self, message: str) -> None:
        # Показывает controller-level publisher failure и возвращает карточку в доступное состояние.
        self._mixed_file_publish_started = None
        project_id = int(self._active_publisher_project_id or 0)
        text = str(message or "Ошибка выкладки Rulate")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_publish_busy(False)
            card.set_operation_status(text)
        self._append_log(f"[PUBLISH ERROR] {text}")
        if project_id > 0:
            self._refresh_project_row(project_id)
        self.progress.setVisible(False)
        self._active_publisher_project_id = None
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            self._auto_pause(text)
            return
        QMessageBox.warning(self._project_card or self, "Выкладка", text)

