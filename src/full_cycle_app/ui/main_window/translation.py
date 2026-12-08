from __future__ import annotations

import re
import sqlite3
from PyQt6 import QtCore
from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.common.activity import activity_registry

class TranslationRuntimeMainWindowActions:
    @staticmethod
    def _adaptive_capacity_remaining(capacity: dict) -> int | None:
        # RPD=0 means the provider/model has no known request ceiling, so wave growth cannot be capacity-capped.
        return int(capacity.get("remaining_requests") or 0) if int(capacity.get("effective_rpd") or 0) > 0 else None

    def _adaptive_key_capacity(self, options: dict) -> dict:
        from full_cycle_app.translation.usage import estimate_key_capacity
        if self._gemini_runtime is None or self._gemini_runtime.settings_manager is None:
            return {"selected_keys": 0, "active_keys": 0, "effective_rpd": 0, "remaining_requests": 0}
        return estimate_key_capacity(
            self._gemini_runtime.settings_manager,
            keys=list(options.get("api_keys") or []),
            model_name=str(options.get("model") or ""),
            rpd_limit=int(options.get("rpd_limit") or 0),
        )

    def _prepare_adaptive_key_spend(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        options: dict,
    ) -> list[int]:
        # Starts a manual multi-session campaign: 10 -> ~15 -> ~23 ... while real RPD capacity remains.
        from full_cycle_app.translation.adaptive_spend import AdaptiveKeySpendPlanner
        from full_cycle_app.translation.usage import estimate_translation_usage

        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if not indexes:
            self._adaptive_key_spend_state = None
            return []
        estimate = estimate_translation_usage(
            self._project_store,
            int(project_source_id),
            indexes,
            options=options,
            project_id=int(project_id),
        )
        chapters = max(1, int(estimate.get("chapter_count") or len(indexes)))
        request_cost = max(0.25, float(estimate.get("planned_requests") or estimate.get("base_requests") or chapters) / chapters)
        planner = AdaptiveKeySpendPlanner(
            indexes,
            initial_wave_size=int(options.get("adaptive_initial_wave_size") or 10),
            max_wave_size=int(options.get("adaptive_max_wave_size") or 60),
            estimated_requests_per_chapter=request_cost,
        )
        capacity = self._adaptive_key_capacity(options)
        if int(capacity.get("active_keys") or 0) <= 0:
            self._adaptive_key_spend_state = None
            return []
        first_wave = planner.next_wave(self._adaptive_capacity_remaining(capacity))
        if not first_wave:
            self._adaptive_key_spend_state = None
            return []
        self._adaptive_key_spend_state = {
            "project_id": int(project_id),
            "project_source_id": int(project_source_id),
            "options": dict(options),
            "planner": planner,
            "current_indexes": list(first_wave),
            "before_capacity": dict(capacity),
            "selected_total": len(indexes),
        }
        remaining = self._adaptive_capacity_remaining(capacity)
        capacity_text = "неизвестен" if remaining is None else str(remaining)
        self._append_log(
            f"[KEY-SPEND] Адаптивный режим: глав={len(indexes)} | ключей={int(capacity.get('active_keys') or 0)} "
            f"| остаток RPD={capacity_text} | волна 1={len(first_wave)} | оценка={request_cost:.2f} req/гл."
        )
        return first_wave

    def _launch_adaptive_key_spend_wave(self, state: dict) -> None:
        # Launches the next wave with the exact same session settings; no dialog and no rebuild-selection prompt.
        if self._adaptive_key_spend_state is not state:
            return
        controller = self._translation_controller
        if controller is None or controller.is_running():
            return
        indexes = [int(value) for value in state.get("current_indexes", []) if int(value or 0) > 0]
        if not indexes:
            return
        project_id = int(state.get("project_id") or 0)
        project_source_id = int(state.get("project_source_id") or 0)
        planner = state.get("planner")
        wave_no = int(getattr(planner, "wave_number", 0) or 0)
        self._active_translation_project_id = project_id
        self._project_store.set_state(project_id, stage="translator", status="translation_running")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(True)
            card.set_operation_status(f"Gemini: расход ключей · волна {wave_no} · {len(indexes)} глав")
            card.append_log(f"[KEY-SPEND] ▶ Волна {wave_no}: глав={len(indexes)} | {indexes[0]}…{indexes[-1]}")
        try:
            controller.start(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=indexes,
                options=dict(state.get("options") or {}),
                glossary_only=False,
                restore_recovery=False,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self._adaptive_key_spend_state = None
            self._active_translation_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_translation_busy(False)
                card.set_operation_status(f"Gemini: адаптивная волна не запущена — {exc}")
            QMessageBox.warning(self._project_card or self, "Потратить все ключи", str(exc))

    def _handle_adaptive_key_spend_finished(self, data: dict, missing: list[int]) -> bool:
        # Consumes one terminal wave, learns its actual request cost and either schedules another or finalizes the campaign.
        state = self._adaptive_key_spend_state
        if not isinstance(state, dict) or data.get("glossary_only"):
            return False
        project_id = int(self._active_translation_project_id or data.get("project_id") or 0)
        if int(state.get("project_id") or 0) != project_id:
            return False
        if data.get("stopped"):
            self._adaptive_key_spend_state = None
            return False

        planner = state.get("planner")
        if planner is None:
            self._adaptive_key_spend_state = None
            return False
        current = [int(value) for value in state.get("current_indexes", []) if int(value or 0) > 0]
        before = dict(state.get("before_capacity") or {})
        after = self._adaptive_key_capacity(dict(state.get("options") or {}))
        stats = planner.record_wave(
            current,
            missing,
            before_remaining_requests=self._adaptive_capacity_remaining(before),
            after_remaining_requests=self._adaptive_capacity_remaining(after),
        )
        self._terminalize_translation_task_snapshot(
            project_id,
            phase="translation",
            project_source_id=int(state.get("project_source_id") or 0),
            failed_indexes=missing,
        )
        consumed = stats.get("consumed_requests")
        consumed_text = "?" if consumed is None else str(consumed)
        remaining = self._adaptive_capacity_remaining(after)
        remaining_text = "?" if remaining is None else str(remaining)
        self._append_log(
            f"[KEY-SPEND] ✓ Волна {int(getattr(planner, 'wave_number', 0) or 0)}: "
            f"успех={stats['succeeded']}/{stats['attempted']} | расход≈{consumed_text} req | "
            f"остаток≈{remaining_text} | факт≈{stats['requests_per_chapter']:.2f} req/гл. | "
            f"следующая цель={stats['next_wave_size']}"
        )
        card = self._project_card
        if card is not None and card.project_id == project_id and card.selected_source_book_id > 0:
            self._load_source_toc_in_card(card.selected_source_book_id)

        active_keys = int(after.get("active_keys") or 0)
        known_capacity_empty = int(after.get("effective_rpd") or 0) > 0 and int(after.get("remaining_requests") or 0) <= 0
        next_wave = [] if active_keys <= 0 or known_capacity_empty else planner.next_wave(remaining)
        if next_wave:
            state["current_indexes"] = list(next_wave)
            state["before_capacity"] = dict(after)
            wave_no = int(getattr(planner, "wave_number", 0) or 0)
            if card is not None and card.project_id == project_id:
                card.set_translation_busy(True)
                card.set_operation_status(f"Gemini: расход ключей · подготовка волны {wave_no} · {len(next_wave)} глав")
            self._project_store.set_state(project_id, stage="translator", status="translation_running")
            QtCore.QTimer.singleShot(0, lambda current=state: self._launch_adaptive_key_spend_wave(current))
            return True

        left = int(getattr(planner, "remaining_count", 0) or 0)
        completed = int(getattr(planner, "completed_count", 0) or 0)
        selected_total = int(state.get("selected_total") or completed + left)
        exhausted = active_keys <= 0 or known_capacity_empty
        self._adaptive_key_spend_state = None
        self._active_translation_project_id = None
        final_status = "translation_ready" if left <= 0 else "translation_partial"
        self._project_store.set_state(project_id, stage="translator", status=final_status)
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(False)
            if left <= 0:
                card.set_operation_status(f"Пул израсходован адаптивно: переведено {completed}/{selected_total} глав")
            else:
                reason = "ключи/RPD закончились" if exhausted else "остались проблемные главы"
                card.set_operation_status(f"Адаптивный перевод: {completed}/{selected_total}; осталось {left} ({reason})")
        self.status.setText(
            f"Проект {project_id}: адаптивный перевод — готово {completed}/{selected_total}, осталось {left}"
        )
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self._append_log(
            f"[KEY-SPEND] ■ Завершено: переведено={completed}/{selected_total} | осталось={left} "
            f"| активных ключей={active_keys} | остаток RPD={remaining_text}"
        )
        return True

    def _translate_project_chapters(self, payload: object) -> None:
        # Ручной перевод может идти либо через Gemini API, либо напрямую через AI Studio Web.
        if not self._manual_translation_preflight(payload):
            return
        data = dict(payload) if isinstance(payload, dict) else {}
        if str(data.get("translation_mode") or "gemini_api") == "ai_studio_web":
            self._start_ai_studio_project_session(data)
            return
        self._start_gemini_project_session(payload, glossary_only=False)

    def _generate_project_glossary(self, payload: object) -> None:
        # Запускает existing discovery→canonization для явно выбранных глав независимо от generation map.
        self._start_gemini_project_session(payload, glossary_only=True)

    def _start_ai_studio_project_session(self, payload: object) -> None:
        # Запускает AI Studio Web для выбранного проекта после проверки конфликтующих операций.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        if project_id <= 0 or project_source_id <= 0:
            QMessageBox.warning(self._project_card or self, "AI Studio Web", "Не выбран проект или источник")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, "AI Studio Web", "Сначала завершите текущую source-операцию")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "AI Studio Web", "Сначала завершите текущую выкладку Rulate")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "AI Studio Web", "Сначала завершите Gemini Translator")
            return
        controller = self._ensure_ai_studio_translation_controller()
        if controller.is_running():
            QMessageBox.information(self._project_card or self, "AI Studio Web", "AI Studio Web уже выполняет другую сессию")
            return

        resolved = self._resolve_translation_rebuild_selection(data)
        if resolved is None:
            return
        data = resolved
        from full_cycle_app.translation.ui.settings import AiStudioTranslationSettingsDialog
        dialog = AiStudioTranslationSettingsDialog(parent=self._project_card or self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = dialog.get_options()
        indexes = [int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0]
        if not indexes:
            return

        self._active_translation_backend = "ai_studio_web"
        self._active_translation_project_id = project_id
        self._translation_task_snapshots[project_id] = []
        self._translation_task_stages[project_id] = "AI Studio Web: запуск"
        self._translation_task_progress[project_id] = 0
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.clear_operation_log()
            card.clear_translation_tasks()
            card.show_translation_tasks_tab()
            card.set_translation_mode("ai_studio_web")
            card.set_translation_busy(True)
        self._project_store.set_state(project_id, stage="translator", status="translation_running")
        try:
            controller.start(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=indexes,
                options=options,
            )
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        except (OSError, ValueError, RuntimeError) as exc:
            self._active_translation_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_translation_busy(False)
            QMessageBox.warning(self._project_card or self, "AI Studio Web", str(exc))

    def _on_ai_studio_translation_finished(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or self._active_translation_project_id or 0)
        saved = int(data.get("saved") or 0)
        failed = int(data.get("failed") or 0)
        stopped = bool(data.get("stopped"))
        if project_id > 0:
            if stopped:
                status = "translation_stopped"
            elif failed > 0:
                status = "translation_partial"
            else:
                status = "translation_ready"
            self._project_store.set_state(project_id, stage="translator", status=status)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(False)
            card.set_translation_progress(100 if not stopped else self._translation_task_progress.get(project_id, 0))
            card.set_operation_status(
                f"AI Studio Web: сохранено {saved}, ошибок {failed}" + (" · остановлено" if stopped else "")
            )
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
        self.status.setText(
            f"Проект {project_id}: AI Studio Web — сохранено {saved}, ошибок {failed}" + (" · остановлено" if stopped else "")
        )
        self._active_translation_project_id = None
        if project_id > 0:
            self._refresh_project_row(project_id)

    def _on_ai_studio_translation_failed(self, message: str) -> None:
        project_id = int(self._active_translation_project_id or 0)
        text = str(message or "Ошибка AI Studio Web")
        if project_id > 0:
            self._project_store.set_state(project_id, stage="translator", status="failed")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(False)
            card.set_operation_status(f"AI Studio Web: ошибка — {text}")
            card.append_log(f"[AI STUDIO ERROR] {text}")
        self.status.setText(f"Проект {project_id}: AI Studio Web — ошибка")
        self._active_translation_project_id = None
        if project_id > 0:
            self._refresh_project_row(project_id)
        QMessageBox.warning(self._project_card or self, "AI Studio Web", text.splitlines()[-1] if text else "Ошибка")

    def _pending_glossary_chapter_indexes(
        self,
        project_id: int,
        chapter_indexes: list[int],
        *,
        project_source_id: int = 0,
    ) -> list[int]:
        # Durable coverage живёт в ProjectStore; existing generation map остаётся fallback/migration source для старых проектов.
        from full_cycle_app.translation.gemini.utils.chapter_context import (
            CHAPTER_CONTEXT_PROMPT_VERSION,
            CHAPTER_CONTEXT_SCHEMA_VERSION,
        )
        from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        if source_id <= 0 and pid > 0:
            sources = self._project_store.list_sources(pid)
            source_id = int((sources[0] if sources else {}).get("id") or 0)
        covered = self._project_store.list_glossary_processed_chapter_indexes(pid, source_id)
        manager = TranslationProjectManager(str(self._gemini_project_folder(project_id)))
        generated = {str(path or "").replace("\\", "/") for path in manager.load_glossary_generation_map()}
        migrated: set[int] = set()
        for path in generated:
            match = re.search(r"chapter_(\d+)\.xhtml$", path)
            if match:
                migrated.add(int(match.group(1)))
        if migrated - covered and pid > 0 and source_id > 0:
            self._project_store.mark_glossary_chapters_processed(pid, source_id, migrated)
            covered.update(migrated)
        pending = []
        for raw_index in sorted({int(value) for value in chapter_indexes if int(value or 0) > 0}):
            internal_path = f"OEBPS/chapters/chapter_{raw_index:06d}.xhtml"
            snapshot = manager.load_chapter_context(internal_path)
            semantic_snapshot_ready = bool(
                isinstance(snapshot, dict)
                and int(snapshot.get("schema_version") or 0) == CHAPTER_CONTEXT_SCHEMA_VERSION
                and int(snapshot.get("prompt_version") or 0) == CHAPTER_CONTEXT_PROMPT_VERSION
            )
            durable_glossary_ready = raw_index in covered or internal_path in generated
            if not (durable_glossary_ready and semantic_snapshot_ready):
                pending.append(raw_index)
        return pending

    def _generate_project_glossary_new(self, payload: object) -> None:
        # Запускает glossary-only session только для собранных глав, которых ещё нет в existing generation map.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        indexes = [int(value) for value in data.get("chapter_indexes", []) if int(value or 0) > 0]
        pending = (
            self._pending_glossary_chapter_indexes(
                project_id,
                indexes,
                project_source_id=project_source_id,
            )
            if project_id > 0 else []
        )
        if not pending:
            QMessageBox.information(
                self._project_card or self,
                "Глоссарий",
                "Для всех уже собранных глав глоссарий ранее создавался. Новых глав нет.",
            )
            return
        data["chapter_indexes"] = pending
        data["glossary_new_count"] = len(pending)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_operation_status(f"Глоссарий: новых глав {len(pending)}")
        self._start_gemini_project_session(data, glossary_only=True)

    def _on_translation_key_replenishment_requested(self, payload: object) -> None:
        # Когда все session keys исчерпаны, предлагает подключить ещё свежие keys из persistent пула и продолжить ту же очередь.
        controller = self._translation_controller
        if controller is None or not controller.is_running():
            return
        data = dict(payload) if isinstance(payload, dict) else {}
        keys = list(dict.fromkeys(str(key or "").strip() for key in (data.get("api_keys") or []) if str(key or "").strip()))
        available = int(data.get("available_count") or len(keys))
        pending = int(data.get("pending_tasks") or 0)
        tails = [str(value or "") for value in (data.get("key_tails") or []) if str(value or "")]
        phase = str(data.get("phase") or "translation")
        phase_label = "глоссария" if phase == "glossary" else "перевода"
        if not keys:
            controller.decline_key_replenishment()
            return

        adaptive = self._adaptive_key_spend_state
        if isinstance(adaptive, dict) and int(adaptive.get("project_id") or 0) == int(self._active_translation_project_id or 0):
            # "Потратить весь пул" never stops for a modal: newly-added/free keys join the current wave automatically.
            try:
                result = controller.add_live_api_keys(keys)
            except RuntimeError:
                controller.decline_key_replenishment()
                return
            added = int(result.get("added") or 0)
            if added > 0:
                adaptive_options = dict(adaptive.get("options") or {})
                existing = list(dict.fromkeys(str(key or "").strip() for key in adaptive_options.get("api_keys", []) if str(key or "").strip()))
                known = set(existing)
                existing.extend(key for key in keys if key not in known)
                adaptive_options["api_keys"] = existing
                adaptive["options"] = adaptive_options
                self._append_log(f"[KEY-SPEND] Автоматически подключено новых свободных ключей: {added}")
                return
            controller.decline_key_replenishment()
            return

        msg = QMessageBox(self._project_card or self)
        msg.setWindowTitle("Gemini: ключи исчерпаны")
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setText("Все API-ключи текущей сессии исчерпаны.")
        details = f"В свободном пуле доступно ещё {available} ключей. Подключить их и продолжить эту же очередь {phase_label}?"
        if pending > 0:
            details += f"\nНезавершённых задач: {pending}."
        if tails:
            preview = ", ".join(tails[:8])
            if len(tails) > 8:
                preview += f" и ещё {len(tails) - 8}"
            details += f"\n\nСвободные: {preview}"
        msg.setInformativeText(details)
        use_btn = msg.addButton("Подключить и продолжить", QMessageBox.ButtonRole.AcceptRole)
        finish_btn = msg.addButton("Завершить сейчас", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(use_btn)
        msg.exec()

        if msg.clickedButton() == use_btn:
            try:
                result = controller.add_live_api_keys(keys)
            except RuntimeError as exc:
                QMessageBox.warning(self._project_card or self, "API ключи", str(exc))
                controller.decline_key_replenishment()
                return
            added = int(result.get("added") or 0)
            if added > 0:
                self.status.setText(f"Gemini: подключено свободных ключей {added}, продолжаю работу")
                card = self._project_card
                project_id = int(self._active_translation_project_id or 0)
                if card is not None and card.project_id == project_id:
                    card.append_log(f"[KEY-POOL] Подключено свободных ключей: {added}. Очередь продолжена без перезапуска.")
                return
            QMessageBox.information(self._project_card or self, "API ключи", "Свободные ключи уже были подключены или стали недоступны. Сессия будет завершена.")
        controller.decline_key_replenishment()

    def _add_live_translation_keys(self, project_id: int) -> None:
        # Добавляет keys в уже идущую TranslationEngine session; очередь и готовые главы не перезапускаются.
        controller = self._translation_controller
        if controller is None or not controller.is_running():
            QMessageBox.information(self._project_card or self, "API ключи", "Сейчас нет активной Gemini-сессии")
            return
        if int(project_id or 0) != int(self._active_translation_project_id or 0):
            QMessageBox.information(self._project_card or self, "API ключи", "Активный перевод относится к другому проекту")
            return
        from full_cycle_app.translation.ui.settings import KeyInputDialog
        dialog = KeyInputDialog(self._project_card or self)
        dialog.setWindowTitle("Догрузить ключи в активный перевод")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        keys = dialog.keys()
        if not keys:
            return
        try:
            result = controller.add_live_api_keys(keys)
        except RuntimeError as exc:
            QMessageBox.information(self._project_card or self, "API ключи", str(exc))
            return
        added = int(result.get("added") or 0)
        total = int(result.get("total") or 0)
        if added <= 0:
            QMessageBox.information(self._project_card or self, "API ключи", "Все введённые ключи уже подключены к этой сессии")
        else:
            QMessageBox.information(self._project_card or self, "API ключи", f"Добавлено: {added}. Всего ключей в сессии: {total}.")

    def _stop_translation(self) -> None:
        # Останавливает активный Gemini API или AI Studio Web перевод.
        if self._translation_controller is not None and self._translation_controller.is_running():
            self._translation_controller.stop()
        if self._ai_studio_translation_controller is not None and self._ai_studio_translation_controller.is_running():
            self._ai_studio_translation_controller.stop()

    def _on_translation_log(self, message: str) -> None:
        # Пишет Gemini diagnostics в консоль и открытую карточку соответствующего проекта.
        text = str(message or "")
        print(text, flush=True)
        card = self._project_card
        project_id = int(self._active_translation_project_id or 0)
        if card is not None and card.project_id == project_id:
            card.append_log(text)

    def _on_translation_progress(self, value: int) -> None:
        # Направляет полный Gemini progress в обе вкладки карточки и сохраняет последний UI snapshot проекта.
        card = self._project_card
        project_id = int(self._active_translation_project_id or 0)
        if project_id > 0:
            self._translation_task_progress[project_id] = max(0, min(100, int(value or 0)))
        if card is not None and card.project_id == project_id:
            card.set_translation_progress(value)

    def _on_translation_busy(self, busy: bool) -> None:
        # Синхронизирует translation busy-state с карточкой и общим idle registry.
        activity_registry.set_active("translation", bool(busy))
        card = self._project_card
        project_id = int(self._active_translation_project_id or 0)
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(bool(busy))

    def _on_translation_stage(self, stage: str) -> None:
        # Показывает текущую Gemini phase внутри карточки, вкладки задач и нижнего статуса приложения.
        project_id = int(self._active_translation_project_id or 0)
        prefix = "AI Studio Web" if self._active_translation_backend == "ai_studio_web" else "Gemini"
        clean_stage = str(stage or "")
        text = clean_stage if clean_stage.startswith(prefix) else f"{prefix}: {clean_stage}"
        if project_id > 0:
            self._translation_task_stages[project_id] = text
        self.status.setText(f"Проект {project_id}: {text}")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_operation_status(text)
            card.set_translation_task_stage(text)
            card.set_live_translation_keys_enabled(
                self._active_translation_backend == "gemini_api" and str(stage or "").startswith("Перевод")
            )

    def _on_translation_network_state(self, state: object) -> None:
        # Передаёт session-wide состояние Gemini transport в карточку без всплывающих окон на transient failures.
        if not isinstance(state, dict):
            return
        project_id = int(self._active_translation_project_id or 0)
        if project_id <= 0:
            return
        snapshot = dict(state)
        self._translation_network_states[project_id] = snapshot
        card = self._project_card
        if card is not None and card.project_id == project_id:
            setter = getattr(card, "set_translation_network_state", None)
            if callable(setter):
                setter(snapshot)
            elif hasattr(card, "translation_tasks"):
                card.translation_tasks.set_network_state(snapshot)

    def _on_translation_tasks_changed(self, tasks: object) -> None:
        # Хранит materialized snapshot только для повторного открытия карточки; live UI получает compact diff напрямую.
        project_id = int(self._active_translation_project_id or 0)
        if project_id <= 0:
            return
        if isinstance(tasks, list):
            snapshot = [dict(item) for item in tasks if isinstance(item, dict)]
            self._translation_task_snapshots[project_id] = snapshot
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.set_translation_tasks(snapshot)
            return
        if not isinstance(tasks, dict):
            return

        event = dict(tasks)
        full_snapshot = event.get("snapshot")
        if isinstance(full_snapshot, list):
            snapshot = [dict(item) for item in full_snapshot if isinstance(item, dict)]
        else:
            previous = self._translation_task_snapshots.get(project_id, [])
            by_id = {str(item.get("task_id") or ""): dict(item) for item in previous if isinstance(item, dict) and item.get("task_id")}
            for task_id in event.get("removed_task_ids") or []:
                by_id.pop(str(task_id), None)
            for item in event.get("changed_tasks") or []:
                if not isinstance(item, dict) or not item.get("task_id"):
                    continue
                by_id[str(item.get("task_id"))] = dict(item)
            order = [str(task_id) for task_id in (event.get("task_order") or []) if str(task_id)]
            if order:
                snapshot = [by_id[task_id] for task_id in order if task_id in by_id]
            else:
                snapshot = [item for item in previous if str(item.get("task_id") or "") in by_id]
                known = {str(item.get("task_id") or "") for item in snapshot}
                snapshot.extend(item for task_id, item in by_id.items() if task_id not in known)
        self._translation_task_snapshots[project_id] = snapshot
        card = self._project_card
        if card is not None and card.project_id == project_id:
            if isinstance(full_snapshot, list):
                card.set_translation_tasks(snapshot)
            else:
                card.apply_translation_task_delta(event)

    @staticmethod
    def _translation_task_chapter_indexes(task: dict) -> list[int]:
        # Извлекает source chapter indexes только из compact task projection; никакой зависимости от sequence/position.
        result: list[int] = []
        for raw_path in task.get("chapter_paths") or []:
            match = re.search(r"chapter_(\d+)\.xhtml$", str(raw_path or "").replace("\\", "/"))
            if match:
                result.append(int(match.group(1)))
        return sorted(set(result))

    def _terminalize_translation_task_snapshot(
        self,
        project_id: int,
        *,
        phase: str,
        project_source_id: int = 0,
        failed_indexes: list[int] | tuple[int, ...] | set[int] | None = None,
    ) -> None:
        # Terminal UI snapshot сверяется с БД/финальным missing scope. Нельзя превращать stale in_progress
        # в success вслепую: task_state_changed может не успеть принести последний failed delta до session_finished.
        project_id = int(project_id or 0)
        if project_id <= 0:
            return
        active_statuses = {"pending", "held", "in_progress", "completion"}
        snapshot = [dict(item) for item in self._translation_task_snapshots.get(project_id, []) if isinstance(item, dict)]
        if not snapshot:
            return

        failed = {int(value) for value in (failed_indexes or []) if int(value or 0) > 0}
        all_indexes = sorted({
            index
            for task in snapshot
            if str(task.get("task_type") or "") != "glossary_batch_task"
            for index in self._translation_task_chapter_indexes(task)
        })
        durable: set[int] = set()
        db_authoritative = False
        source_id = int(project_source_id or 0)
        if source_id > 0 and all_indexes:
            try:
                rows = self._project_store.list_source_chapters_by_indexes(
                    source_id, all_indexes, require_saved=False,
                )
                db_authoritative = True
            except (AttributeError, sqlite3.Error, TypeError, ValueError):
                rows = []
            for row in rows:
                index = int(row.get("chapter_index") or 0)
                status = str(row.get("translation_status") or "")
                text_len = int(row.get("translated_text_len") or 0)
                if index > 0 and status in {"translated", "edited"} and text_len > 0:
                    durable.add(index)

        normalized: list[dict] = []
        changed = False
        for task in snapshot:
            status = str(task.get("status") or "")
            task_type = str(task.get("task_type") or "")
            new_status = status
            if task_type == "glossary_batch_task":
                if status in active_statuses and phase in {"glossary", "all"}:
                    new_status = "glossary_success"
            elif phase in {"translation", "all"}:
                indexes = self._translation_task_chapter_indexes(task)
                if indexes:
                    if any(index in failed for index in indexes):
                        new_status = "error"
                    elif db_authoritative:
                        # После terminal import SQLite является единственным источником истины:
                        # даже runtime-success не зелёный, если durable translation реально отсутствует.
                        new_status = "success" if all(index in durable for index in indexes) else "error"
                # Служебные repair/glossary-less задачи без chapter_paths не переписываем.
            if new_status != status:
                task["status"] = new_status
                changed = True
            normalized.append(task)
        if not changed:
            return
        self._translation_task_snapshots[project_id] = normalized
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_tasks(normalized)

    def _revalidate_translation_retry_indexes(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int] | tuple[int, ...] | set[int],
    ) -> list[int]:
        # Единый source of truth для final UI/retry: сначала подбираем уже записанные terminal outputs,
        # затем спрашиваем SQLite, какие главы действительно остались failed и пустыми.
        retry_indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        if pid <= 0 or source_id <= 0 or not retry_indexes:
            return []
        controller = self._translation_controller
        if controller is not None:
            try:
                controller.reconcile_completed_outputs(pid, source_id)
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                pass
        try:
            return self._project_store.list_retryable_failed_translation_indexes(source_id, retry_indexes)
        except (AttributeError, sqlite3.Error, TypeError, ValueError):
            return retry_indexes

    def _on_glossary_updated(self, count: int) -> None:
        # Перечитывает third-tab glossary сразу после existing durable save и показывает terminal/transition статус.
        project_id = int(self._active_translation_project_id or 0)
        self._terminalize_translation_task_snapshot(project_id, phase="glossary")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            self._load_project_glossary_in_card(project_id)
            card.set_operation_status(f"Глоссарий сохранён: {int(count or 0)} терминов")

    def _on_translation_checkpointed(self, payload: object) -> None:
        # Показывает durable per-chapter checkpoints в Source TOC ещё до завершения всей Gemini session.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        card = self._project_card
        if card is None or card.project_id != project_id:
            return
        if card.selected_source_book_id > 0:
            self._load_source_toc_in_card(card.selected_source_book_id)

    def _on_translation_finished(self, result: object) -> None:
        # Обновляет project/TOC после terminal Gemini flow и останавливает дальнейший pipeline, если остались missing chapters.
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(self._active_translation_project_id or data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        missing = sorted({int(value) for value in data.get("missing", []) if int(value or 0) > 0})
        if missing and not data.get("stopped") and not data.get("glossary_only"):
            # Final importer может финишировать в ту же миллисекунду, что и последний queue/cache update.
            # Подбираем durable outputs ещё раз и уменьшаем missing до фактического DB failed-only scope.
            missing = self._revalidate_translation_retry_indexes(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=missing,
            )
        if self._handle_adaptive_key_spend_finished(data, missing):
            return
        if not data.get("stopped"):
            self._terminalize_translation_task_snapshot(
                project_id,
                phase="glossary" if data.get("glossary_only") else "translation",
                project_source_id=project_source_id,
                failed_indexes=missing,
            )
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(False)
            if data.get("stopped"):
                card.set_operation_status("Gemini-сессия остановлена")
            elif data.get("glossary_only"):
                card.set_operation_status(f"Глоссарий готов: {int(data.get('glossary_count') or 0)} терминов")
                self._load_project_glossary_in_card(project_id)
            elif missing:
                card.set_operation_status(
                    f"Перевод частичный: сохранено {int(data.get('saved') or 0)}; не завершено {len(missing)}"
                )
            else:
                card.set_operation_status(
                    f"Перевод сохранён в БД: {int(data.get('saved') or 0)} глав; глоссарий: {int(data.get('glossary_count') or 0)} терминов"
                )
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self._active_translation_project_id = None
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            if data.get("stopped"):
                self._auto_pause("Gemini-сессия остановлена")
            elif data.get("glossary_only"):
                self._auto_log(
                    f"Глоссарий обновлён; терминов: {int(data.get('glossary_count') or 0)}",
                    project_id=project_id,
                    stage="glossary",
                )
                self._auto_set_stage("translation")
                self._auto_schedule_continue()
            elif missing:
                self._auto_pause(
                    "Gemini завершил перевод не полностью; не завершены главы: " + self._format_auto_ranges(missing)
                )
            else:
                self._auto_log(
                    f"Перевод завершён; сохранено глав: {int(data.get('saved') or 0)}",
                    project_id=project_id,
                    stage="translation",
                )
                self._auto_set_stage("publish")
                self._auto_schedule_continue()
            return
        if missing:
            self._offer_translation_retry(
                project_id=project_id,
                project_source_id=project_source_id,
                chapter_indexes=missing,
                message="Gemini завершил сессию, но не создал terminal translation file для части глав.",
            )

    def _offer_translation_retry(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        message: str,
    ) -> bool:
        # Предлагает свежий Gemini run только для незавершённых глав и не восстанавливает старую recovery queue.
        retry_indexes = self._revalidate_translation_retry_indexes(
            project_id=int(project_id or 0),
            project_source_id=int(project_source_id or 0),
            chapter_indexes=chapter_indexes,
        )
        if not retry_indexes:
            return False
        msg = QMessageBox(self._project_card or self)
        msg.setWindowTitle("Gemini Translator — повтор проблемных глав")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(f"Не завершено глав: {len(retry_indexes)}.")
        msg.setInformativeText(
            "Проблемные главы: " + self._format_auto_ranges(retry_indexes)
            + "\n\nПовторить только их? Уже сохранённые переводы в повтор не попадут."
        )
        retry_btn = msg.addButton("Повторить проблемные главы", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Закрыть", QMessageBox.ButtonRole.RejectRole)
        if str(message or "").strip():
            msg.setDetailedText(str(message))
        msg.setDefaultButton(retry_btn)
        msg.exec()
        if msg.clickedButton() != retry_btn:
            return False
        self._translate_project_chapters({
            "project_id": int(project_id),
            "project_source_id": int(project_source_id),
            "chapter_indexes": retry_indexes,
            "translation_mode": "gemini_api",
            "retry_failed_only": True,
        })
        return True

    def _on_translation_failed(self, message: str) -> None:
        # После terminal Gemini failure обновляет DB/UI и предлагает manual retry только реально незавершённых глав.
        project_id = int(self._active_translation_project_id or 0)
        if isinstance(self._adaptive_key_spend_state, dict) and int(self._adaptive_key_spend_state.get("project_id") or 0) == project_id:
            self._append_log(f"[KEY-SPEND] Адаптивная кампания остановлена из-за terminal error: {message}")
            self._adaptive_key_spend_state = None
        controller = self._translation_controller
        retry_context = controller.last_failed_retry_context() if controller is not None else {}
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_translation_busy(False)
            card.set_operation_status("Gemini Translator завершился с ошибкой")
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self._active_translation_project_id = None
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            self._auto_pause(str(message or "Unknown translator error"))
            return
        retry_indexes = [int(value) for value in retry_context.get("chapter_indexes", []) if int(value or 0) > 0]
        source_id = int(retry_context.get("project_source_id") or 0)
        if int(retry_context.get("project_id") or 0) == project_id and self._offer_translation_retry(
            project_id=project_id,
            project_source_id=source_id,
            chapter_indexes=retry_indexes,
            message=str(message or "Unknown translator error"),
        ):
            return
        if retry_indexes:
            return
        QMessageBox.warning(self._project_card or self, "Gemini Translator", str(message or "Unknown translator error"))

