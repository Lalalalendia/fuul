from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.common.performance import profiled_operation
from pathlib import Path

class TranslationSetupMainWindowActions:
    def _is_translation_running(self) -> bool:
        return bool(
            (self._translation_controller is not None and self._translation_controller.is_running())
            or (self._ai_studio_translation_controller is not None and self._ai_studio_translation_controller.is_running())
        )

    def _active_translation_controller_for_ui(self):
        if self._active_translation_backend == "ai_studio_web":
            return self._ai_studio_translation_controller
        return self._translation_controller

    def _ensure_ai_studio_translation_controller(self):
        if self._ai_studio_translation_controller is not None:
            return self._ai_studio_translation_controller
        from full_cycle_app.translation.ai_studio_web import AiStudioTranslationController
        controller = AiStudioTranslationController(project_store=self._project_store, parent=self)
        controller.log.connect(self._on_translation_log)
        controller.progress.connect(self._on_translation_progress)
        controller.busy.connect(self._on_translation_busy)
        controller.stage_changed.connect(self._on_translation_stage)
        controller.translations_checkpointed.connect(self._on_translation_checkpointed)
        controller.tasks_changed.connect(self._on_translation_tasks_changed)
        controller.finished.connect(self._on_ai_studio_translation_finished)
        controller.failed.connect(self._on_ai_studio_translation_failed)
        self._ai_studio_translation_controller = controller
        return controller

    def _ensure_translation_controller(self):
        # Лениво поднимает existing Gemini runtime только при первом запросе перевода.
        if self._translation_controller is not None:
            return self._translation_controller
        from full_cycle_app.translation.controller import GeminiTranslationController
        from full_cycle_app.translation.runtime import GeminiRuntime
        data_dir = Path.cwd() / "data" / "gemini"
        self._gemini_runtime = GeminiRuntime(data_dir=data_dir, parent=self)
        controller = GeminiTranslationController(
            project_store=self._project_store,
            diagnostics=self._diagnostics,
            runtime=self._gemini_runtime,
            parent=self,
        )
        controller.log.connect(self._on_translation_log)
        controller.progress.connect(self._on_translation_progress)
        controller.busy.connect(self._on_translation_busy)
        controller.stage_changed.connect(self._on_translation_stage)
        controller.glossary_updated.connect(self._on_glossary_updated)
        controller.translations_checkpointed.connect(self._on_translation_checkpointed)
        controller.tasks_changed.connect(self._on_translation_tasks_changed)
        controller.network_state_changed.connect(self._on_translation_network_state)
        controller.key_replenishment_requested.connect(self._on_translation_key_replenishment_requested)
        controller.finished.connect(self._on_translation_finished)
        controller.failed.connect(self._on_translation_failed)
        self._translation_controller = controller
        return controller

    def _post_review_api_context(self) -> dict:
        # Даёт вкладке «Перепроверка» settings-only Gemini context без запуска TranslationEngine/QThread.
        self._ensure_translation_controller()
        if self._gemini_runtime is None:
            raise RuntimeError("Gemini runtime не инициализирован")
        self._gemini_runtime.ensure_settings_started()
        self._report_legacy_gemini_key_import()
        settings_manager = self._gemini_runtime.settings_manager
        if settings_manager is None:
            raise RuntimeError("Gemini settings недоступны")
        from full_cycle_app.translation.gemini.api import config as api_config

        models = api_config.all_models()
        last = settings_manager.get_last_settings()
        model = str(last.get("model") or "").strip()
        if model not in models or str(models.get(model, {}).get("provider") or "") != "gemini":
            preferred = ("Gemini 3.8 Flash", "Gemini 3.7 Flash", "Gemini 3.6 Flash", "Gemini 3.5 Flash-Lite", "Gemini 2.5 Flash")
            model = next((name for name in preferred if name in models and models[name].get("provider") == "gemini"), "")
            if not model:
                model = next((name for name, cfg in models.items() if cfg.get("provider") == "gemini"), "")
        if not model:
            raise RuntimeError("В конфигурации не найдена Gemini model для перепроверки")
        provider = str(models[model].get("provider") or "gemini")
        api_keys = self._gemini_runtime.list_api_keys(provider)
        return {
            "settings_manager": settings_manager,
            "api_keys": api_keys,
            "provider": provider,
            "model": model,
            "proxy_settings": settings_manager.load_proxy_settings(),
            "temperature": 0.1,
            "thinking_enabled": bool(last.get("thinking_enabled", False)),
            "thinking_budget": int(last.get("thinking_budget", 0) or 0),
            "thinking_level": str(last.get("thinking_level") or "").strip() or None,
        }

    def _report_legacy_gemini_key_import(self) -> None:
        # Пишет один безопасный лог об автоимпорте старых Gemini keys, не раскрывая сами ключи.
        if self._gemini_runtime is None:
            return
        result = self._gemini_runtime.consume_legacy_key_import_result()
        if not result:
            return
        added = int(result.get("added") or 0)
        found = int(result.get("found") or 0)
        if added > 0:
            self._append_log(f"[GEMINI-KEYS] Из старой Gemini автоматически импортировано {added} из {found} ключей")

    def _start_gemini_project_session(self, payload: object, *, glossary_only: bool) -> None:
        # Открывает application-style Gemini settings и запускает translation-only либо glossary-only session для exact выбранных глав.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        action_title = "Глоссарий" if glossary_only else "Перевод"
        if project_id <= 0 or project_source_id <= 0:
            QMessageBox.warning(self._project_card or self, action_title, "Не выбран проект или источник")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, action_title, "Сначала завершите текущую source-операцию")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, action_title, "Сначала завершите текущую выкладку Rulate")
            return
        if self._ai_studio_translation_controller is not None and self._ai_studio_translation_controller.is_running():
            QMessageBox.information(self._project_card or self, action_title, "Сначала завершите AI Studio Web")
            return
        controller = self._ensure_translation_controller()
        if controller.is_running():
            QMessageBox.information(self._project_card or self, action_title, "Gemini Translator уже выполняет другую сессию")
            return
        self._active_translation_backend = "gemini_api"
        restore_recovery = False
        retry_failed_only = bool(data.get("retry_failed_only"))
        if not glossary_only and not retry_failed_only:
            recovery = controller.inspect_recovery(project_id)
            if recovery and recovery.get("invalid"):
                quarantine = str(recovery.get("quarantine_path") or "")
                suffix = f"\n\nCheckpoint изолирован: {Path(quarantine).name}" if quarantine else ""
                QMessageBox.warning(
                    self._project_card or self,
                    "Recovery checkpoint",
                    f"Старый checkpoint нельзя восстановить: {recovery.get('error') or 'несовместимая очередь'}.{suffix}",
                )
            elif recovery:
                msg = QMessageBox(self._project_card or self)
                msg.setWindowTitle("Восстановление перевода")
                msg.setIcon(QMessageBox.Icon.Question)
                msg.setText(f"Найдена незавершённая очередь: {int(recovery.get('recoverable_count') or 0)} задач.")
                msg.setInformativeText(
                    f"Ожидают: {int(recovery.get('pending') or 0)}, были в работе: {int(recovery.get('in_progress') or 0)}, "
                    f"заморожены: {int(recovery.get('held') or 0)}.\n\nВосстановить её или начать выбранные главы заново?"
                )
                restore_btn = msg.addButton("Восстановить", QMessageBox.ButtonRole.AcceptRole)
                fresh_btn = msg.addButton("Начать заново", QMessageBox.ButtonRole.DestructiveRole)
                msg.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
                msg.setDefaultButton(restore_btn)
                msg.exec()
                if msg.clickedButton() == restore_btn:
                    restore_recovery = True
                elif msg.clickedButton() != fresh_btn:
                    return
        if not glossary_only and not restore_recovery:
            resolved = self._resolve_translation_rebuild_selection(data)
            if resolved is None:
                return
            data = resolved
        assert self._gemini_runtime is not None
        self._gemini_runtime.ensure_started()
        self._report_legacy_gemini_key_import()
        from full_cycle_app.translation.gemini.api import config as api_config
        from full_cycle_app.translation.ui.settings import GeminiTranslationSettingsDialog
        models = [name for name, cfg in api_config.all_models().items() if cfg.get("provider") == "gemini"]
        assert self._gemini_runtime.settings_manager is not None
        usage_estimate = None
        if not glossary_only:
            from full_cycle_app.translation.usage import estimate_translation_usage
            usage_estimate = estimate_translation_usage(
                self._project_store,
                project_source_id,
                [int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0],
                project_id=project_id,
            )
        project_prompt = None if glossary_only else self._project_store.get_project_translation_prompt(project_id)
        dialog_default_model = api_config.default_model_name()
        if retry_failed_only:
            rescue_model = next(
                (name for name, cfg in api_config.all_models().items() if cfg.get("provider") == "gemini" and cfg.get("rescue_model")),
                "",
            )
            if rescue_model in models:
                dialog_default_model = rescue_model
        dialog = GeminiTranslationSettingsDialog(
            models=models,
            settings_manager=self._gemini_runtime.settings_manager,
            default_model=dialog_default_model,
            prefer_default_model=retry_failed_only,
            usage_estimate=usage_estimate,
            project_prompt=project_prompt,
            parent=self._project_card or self,
        )
        if glossary_only:
            dialog.setWindowTitle("Gemini: анализ книги + глоссарий")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = dialog.get_options()
        if not options.get("api_keys"):
            QMessageBox.warning(self._project_card or self, action_title, "Добавьте хотя бы один Gemini API key")
            return
        if not glossary_only:
            prompt_choice = dialog.project_prompt_choice()
            self._project_store.save_project_translation_prompt(
                project_id,
                name=prompt_choice["name"],
                text=prompt_choice["text"],
            )
        selected_indexes = [int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0]
        if bool(options.get("adaptive_spend_all_keys")) and not glossary_only and not restore_recovery and not retry_failed_only:
            selected_indexes = self._prepare_adaptive_key_spend(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=selected_indexes,
                options=options,
            )
            if not selected_indexes:
                QMessageBox.information(
                    self._project_card or self,
                    "Потратить все ключи",
                    "У доступного пула не осталось RPD для запуска первой волны.",
                )
                return
        else:
            self._adaptive_key_spend_state = None
        self._active_translation_project_id = project_id
        self._translation_task_snapshots[project_id] = []
        self._translation_task_stages[project_id] = "Подготовка EPUB"
        self._translation_task_progress[project_id] = 0
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.clear_operation_log()
            card.clear_translation_tasks()
            card.show_translation_tasks_tab()
            card.set_translation_busy(True)
            new_count = int(data.get("glossary_new_count") or 0)
            if glossary_only and new_count > 0:
                card.append_log(f"[GLOSSARY] Новые главы для генерации: {new_count}")
        try:
            controller.start(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=selected_indexes,
                options=options,
                glossary_only=glossary_only,
                restore_recovery=restore_recovery,
            )
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
        except (OSError, ValueError, RuntimeError) as exc:
            self._adaptive_key_spend_state = None
            self._active_translation_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_translation_busy(False)
            QMessageBox.warning(self._project_card or self, action_title, str(exc))

    @profiled_operation("translation.launch", "resolve_rebuild_selection")
    def _resolve_translation_rebuild_selection(self, payload: object) -> dict | None:
        # Выполняет выбор по lightweight metadata и всегда защищает подтверждённые ручные edits.
        data = dict(payload) if isinstance(payload, dict) else {}
        source_id = int(data.get("project_source_id") or 0)
        indexes = sorted({int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0})
        rows = self._project_store.list_source_chapter_metadata_for_indexes(source_id, indexes) if source_id > 0 else []
        by_index = {int(row.get("chapter_index") or 0): row for row in rows}
        protected = []
        ready = []
        translated = []
        untranslated = []
        for index in indexes:
            row = by_index.get(index) or {}
            if str(row.get("translation_edited_at") or "").strip():
                protected.append(index)
                continue
            has_translation = int(row.get("translated_text_len") or 0) > 0
            quality_status = str(row.get("translation_quality_status") or "")
            translation_status = str(row.get("translation_status") or "")
            if has_translation and quality_status == "accepted" and translation_status != "stale":
                ready.append(index)
            elif has_translation:
                translated.append(index)
            else:
                untranslated.append(index)
        if not ready and not translated:
            selected = untranslated
        else:
            msg = QMessageBox(self._project_card or self)
            msg.setWindowTitle("Уже переведённые главы")
            msg.setIcon(QMessageBox.Icon.Question)
            msg.setText(
                f"В выборе: готовых {len(ready)}, непроверенных/устаревших {len(translated)}, "
                f"непереведённых {len(untranslated)}."
            )
            protected_text = f"\nРучных редакций защищено от перезаписи: {len(protected)}." if protected else ""
            msg.setInformativeText("Выберите поведение повторного перевода." + protected_text)
            skip_all = msg.addButton("Пропустить всё переведённое", QMessageBox.ButtonRole.AcceptRole)
            retry_unvalidated = msg.addButton("Перевести непроверенные", QMessageBox.ButtonRole.ActionRole)
            retry_all = msg.addButton("Перевести всё заново", QMessageBox.ButtonRole.DestructiveRole)
            msg.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(skip_all)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == skip_all:
                selected = untranslated
            elif clicked == retry_unvalidated:
                selected = untranslated + translated
            elif clicked == retry_all:
                selected = untranslated + translated + ready
            else:
                return None
        selected = sorted(set(selected))
        if not selected:
            QMessageBox.information(
                self._project_card or self,
                "Перевод",
                "После применения правил повторного перевода не осталось глав для запуска.",
            )
            return None
        data["chapter_indexes"] = selected
        return data

    @profiled_operation("translation.launch", "manual_preflight")
    def _manual_translation_preflight(self, payload: object) -> bool:
        # Ручной старт проверяет выбранные главы по lightweight metadata; отсутствие глоссария только предупреждает.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        source_id = int(data.get("project_source_id") or 0)
        indexes = sorted({int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0})
        if project_id <= 0 or source_id <= 0 or not indexes:
            return False
        rows = self._project_store.list_source_chapter_metadata_for_indexes(source_id, indexes)
        by_index = {int(row.get("chapter_index") or 0): row for row in rows}
        missing: list[int] = []
        for index in indexes:
            row = by_index.get(index) or {}
            working_len = int(row.get("edited_text_len") or 0) if str(row.get("edited_at") or "").strip() else int(row.get("normalized_text_len") or row.get("working_text_len") or row.get("text_len") or 0)
            if str(row.get("parse_status") or "") != "saved" or working_len <= 0:
                missing.append(index)
        if missing:
            QMessageBox.warning(
                self._project_card or self,
                "Перевод — не собраны главы",
                "Сначала соберите текст выбранных глав.\n\nНе готовы: " + self._format_auto_ranges(missing),
            )
            return False
        if not self._project_glossary_snapshot(project_id):
            answer = QMessageBox.question(
                self._project_card or self,
                "Перевод без глоссария",
                "У проекта пока нет глоссария. Перевод можно запустить, но единообразие терминов будет хуже.\n\nПродолжить без глоссария?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        return True

