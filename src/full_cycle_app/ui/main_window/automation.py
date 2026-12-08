from __future__ import annotations

import re
import sqlite3
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.automation.ui.window import AutoProjectSelectionDialog, AutoRunLogDialog, AutoRunReviewDialog
from full_cycle_app.common.pipeline import PipelineContext
from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.projects.ui.status import _LIFECYCLE_LABELS
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.parsers.request import SourceParseRequest
from pathlib import Path

class AutomationMainWindowActions:
    @staticmethod
    def _format_auto_ranges(values: list[int] | set[int]) -> str:
        numbers = sorted({int(value) for value in values if int(value or 0) > 0})
        if not numbers:
            return "—"
        parts: list[str] = []
        start = prev = numbers[0]
        for value in numbers[1:]:
            if value == prev + 1:
                prev = value
                continue
            parts.append(str(start) if start == prev else f"{start}–{prev}")
            start = prev = value
        parts.append(str(start) if start == prev else f"{start}–{prev}")
        return ", ".join(parts)

    @staticmethod
    def _auto_contiguous_ranges(values: list[int] | set[int]) -> list[tuple[int, int]]:
        numbers = sorted({int(value) for value in values if int(value or 0) > 0})
        if not numbers:
            return []
        result: list[tuple[int, int]] = []
        start = prev = numbers[0]
        for value in numbers[1:]:
            if value == prev + 1:
                prev = value
                continue
            result.append((start, prev))
            start = prev = value
        result.append((start, prev))
        return result

    @staticmethod
    def _auto_title_key(value: str) -> str:
        text = re.sub(r"\s+", " ", str(value or "").strip().lower())
        text = re.sub(r"[\s:：\-–—_.]+", " ", text).strip()
        return text

    def _auto_log(
        self,
        message: str,
        *,
        level: str = "info",
        project_id: int | None = None,
        stage: str | None = None,
        chapter: int = 0,
    ) -> None:
        # Один вход для visible + durable autorun diagnostics: после crash журнал остаётся в projects.sqlite3.
        text = str(message or "").strip()
        if not text:
            return
        plan = self._auto_current_plan()
        pid = int(project_id if project_id is not None else (plan or {}).get("project_id") or 0)
        clean_stage = str(stage if stage is not None else (plan or {}).get("stage") or "").strip()
        current_chapter = max(0, int(chapter or 0))
        if self._auto_run_id > 0:
            try:
                self._project_store.append_automation_event(
                    self._auto_run_id,
                    project_id=pid,
                    stage=clean_stage,
                    chapter_index=current_chapter,
                    level=level,
                    message=text,
                )
            except sqlite3.Error as exc:
                self._append_log(f"[AUTO LOG ERROR] {exc}")
        prefix = "AUTO ERROR" if str(level or "").lower() in {"error", "critical"} else "AUTO"
        context = []
        if pid > 0:
            context.append(f"project={pid}")
        if clean_stage:
            context.append(f"stage={clean_stage}")
        if current_chapter > 0:
            context.append(f"chapter={current_chapter}")
        context_text = (" | ".join(context) + " | ") if context else ""
        self._append_log(f"[{prefix}] {context_text}{text}")

    def _open_automation_logs(self) -> None:
        # Отдельный live-журнал не зависит от открытой карточки проекта и показывает прошлые runs после restart.
        preferred_run = int(self._auto_run_id or 0)
        dialog = self._automation_log_dialog
        if dialog is None:
            dialog = AutoRunLogDialog(self._project_store, run_id=preferred_run, parent=self)
            self._automation_log_dialog = dialog
            dialog.finished.connect(lambda _code: setattr(self, "_automation_log_dialog", None))
        else:
            dialog.refresh(force=True)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _automation_busy_elsewhere(self) -> bool:
        # Проверяет, занята ли программа операцией, конфликтующей с автоматизацией.
        return bool(
            self._source_is_running()
            or (self._is_translation_running())
            or self._publisher_is_running()
            or (self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning())
        )

    def _automation_project_rows(self) -> list[dict]:
        result: list[dict] = []
        for project in self._project_store.list_automation_project_overview():
            pid = int(project.get("id") or 0)
            source_id = int(project.get("project_source_id") or 0)
            source_book_id = int(project.get("source_book_id") or 0)
            source_toc_count = int(project.get("source_toc_count") or 0)
            cursor = int(project.get("last_auto_chapter_index") or 0)
            max_numbered = int(project.get("max_rulate_chapter_number") or 0)
            suggested = cursor + 1 if cursor > 0 else (max_numbered + 1 if max_numbered > 0 else max(1, int(project.get("rulate_chapter_count") or 0) + 1))
            reason = ""
            lifecycle = str(project.get("lifecycle_status") or "active").strip().lower()
            if lifecycle != "active":
                reason = f"Проект имеет состояние «{_LIFECYCLE_LABELS.get(lifecycle, lifecycle)}»"
            elif int(project.get("account_id") or 0) <= 0:
                reason = "Проект не привязан к Rulate-аккаунту"
            elif source_id <= 0:
                reason = "Нет источника"
            elif source_book_id <= 0 or source_toc_count <= 0:
                reason = "У источника нет оглавления"
            from full_cycle_app.translation.usage import estimate_translation_usage_from_average
            rough = estimate_translation_usage_from_average(
                int(project.get("avg_source_chars") or 6000),
                chapter_count=1,
            ) if source_id > 0 else {}
            result.append({
                "project_id": pid,
                "project_source_id": source_id,
                "source_book_id": source_book_id,
                "account_id": int(project.get("account_id") or 0),
                "account_login": str(project.get("account_login") or ""),
                "title": str(project.get("title_ru") or f"Проект {pid}"),
                "rulate_count": int(project.get("rulate_chapter_count") or 0),
                "source_toc_count": source_toc_count,
                "last_auto_chapter": cursor,
                "suggested_start": suggested,
                "default_count": 5,
                "rough_input_tokens_per_chapter": int(rough.get("input_tokens") or 0),
                "rough_output_tokens_per_chapter": int(rough.get("output_tokens") or 0),
                "rough_base_requests_per_chapter": max(1, int(rough.get("base_requests") or 1)),
                "rough_planned_requests_per_chapter": max(1, int(rough.get("planned_requests") or 2)),
                "eligible": not reason,
                "reason": reason,
            })
        return result

    def _choose_auto_translation_options(self, selected: list[dict] | None = None) -> dict | None:
        controller = self._ensure_translation_controller()
        if controller.is_running():
            return None
        assert self._gemini_runtime is not None
        self._gemini_runtime.ensure_started()
        self._report_legacy_gemini_key_import()
        if selected:
            missing_prompts = [
                str(item.get("title") or f"Проект {int(item.get('project_id') or 0)}")
                for item in selected
                if not self._project_store.get_project_translation_prompt(int(item.get("project_id") or 0)).get("text")
            ]
            if missing_prompts:
                preview = "\n".join(f"• {title}" for title in missing_prompts[:8])
                suffix = f"\n… ещё {len(missing_prompts) - 8}" if len(missing_prompts) > 8 else ""
                QMessageBox.warning(
                    self,
                    "Авторежим — промпты проектов",
                    "Для каждого проекта нужно один раз явно выбрать промпт в окне Gemini-перевода.\n\n" + preview + suffix,
                )
                return None
        from full_cycle_app.translation.gemini.api import config as api_config
        from full_cycle_app.translation.ui.settings import GeminiTranslationSettingsDialog
        models = [name for name, cfg in api_config.all_models().items() if cfg.get("provider") == "gemini"]
        assert self._gemini_runtime.settings_manager is not None
        usage_estimate = None
        if selected:
            from full_cycle_app.translation.usage import combine_usage_estimates, estimate_translation_usage
            estimates = []
            for item in selected:
                source_id = int(item.get("project_source_id") or 0)
                start = max(1, int(item.get("start_index") or 1))
                if int(item.get("end_index") or 0) >= start:
                    end = int(item.get("end_index") or start)
                else:
                    end = start + max(1, int(item.get("chapter_count") or 1)) - 1
                estimates.append(estimate_translation_usage(
                    self._project_store, source_id, list(range(start, end + 1)), project_id=int(item.get("project_id") or 0),
                ))
            usage_estimate = combine_usage_estimates(estimates)
        dialog = GeminiTranslationSettingsDialog(
            models=models,
            settings_manager=self._gemini_runtime.settings_manager,
            default_model=api_config.default_model_name(),
            usage_estimate=usage_estimate,
            parent=self,
        )
        dialog.setWindowTitle("Авторежим — Gemini ключи и настройки")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        options = dialog.get_options()
        if not options.get("api_keys"):
            QMessageBox.warning(self, "Авторежим", "Выберите хотя бы один Gemini API key")
            return None
        return options

    def _auto_existing_cache_key(self, plan: dict) -> tuple[int, int, int, int]:
        start = int(plan.get("start_index") or 1)
        end = int(plan.get("end_index") or start)
        return (
            int(plan.get("project_id") or 0),
            int(plan.get("project_source_id") or 0),
            start,
            end,
        )

    def _invalidate_auto_existing_cache(self, project_id: int = 0) -> None:
        pid = int(project_id or 0)
        if pid <= 0:
            self._auto_existing_map_cache.clear()
            return
        for key in [key for key in self._auto_existing_map_cache if key[0] == pid]:
            self._auto_existing_map_cache.pop(key, None)

    def _auto_existing_rulate_indexes(self, plan: dict, *, refresh: bool = False) -> dict[int, int]:
        # Duplicate guard is expensive (links + source rows + Rulate TOC + source DB). Cache it
        # within an autorun stage and invalidate whenever a stage/data mutation can change mapping.
        key = self._auto_existing_cache_key(plan)
        if not refresh:
            cached = self._auto_existing_map_cache.get(key)
            if cached is not None:
                return dict(cached)
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        source_book_id = int(plan.get("source_book_id") or 0)
        start = int(plan.get("start_index") or 1)
        end = int(plan.get("end_index") or start)
        targets = set(range(start, end + 1))
        mapping: dict[int, int] = {}

        for link in self._project_store.list_source_rulate_links(pid, source_id):
            index = int(link.get("source_chapter_index") or 0)
            rid = int(link.get("rulate_chapter_id") or 0)
            if index in targets and rid > 0:
                mapping[index] = rid

        source_rows = self._project_store.list_source_chapters_by_indexes(source_id, list(targets), require_saved=False)
        source_by_index = {int(row.get("chapter_index") or 0): row for row in source_rows}
        for row in source_rows:
            index = int(row.get("chapter_index") or 0)
            rid = int(row.get("rulate_chapter_id") or 0)
            if index in targets and str(row.get("publish_status") or "") == "published" and rid > 0:
                mapping[index] = rid

        rulate_rows = self._project_store.list_rulate_chapter_metadata(pid)
        rulate_titles: dict[str, list[int]] = {}
        for row in rulate_rows:
            key = self._auto_title_key(str(row.get("chapter_title") or ""))
            rid = int(row.get("rulate_chapter_id") or 0)
            if key and rid > 0:
                rulate_titles.setdefault(key, []).append(rid)

        source_titles: dict[int, set[str]] = {index: set() for index in targets}
        if source_book_id > 0:
            from full_cycle_app.books.source_bridge import source_toc_entries
            source_for_toc = self._project_store.get_project_source(source_id)
            toc = source_toc_entries(source_for_toc, self._source_db_path) if source_for_toc else []
            for row in toc:
                index = int(row.get("chapter_index") or 0)
                if index in targets:
                    key = self._auto_title_key(str(row.get("chapter_title") or ""))
                    if key:
                        source_titles.setdefault(index, set()).add(key)

        # Если локальный перевод уже есть, его итоговый publish title надёжнее source title для Rulate.
        try:
            from full_cycle_app.publishing.content import prepare_chapter_for_publish
            for index, row in source_by_index.items():
                if index not in targets or not str(row.get("translated_text") or "").strip():
                    continue
                try:
                    title = str(prepare_chapter_for_publish(row).get("title") or "")
                except Exception:
                    title = ""
                key = self._auto_title_key(title)
                if key:
                    source_titles.setdefault(index, set()).add(key)
        except Exception:
            pass

        used_rids = set(mapping.values())
        for index in targets - set(mapping):
            matches: set[int] = set()
            for key in source_titles.get(index, set()):
                ids = rulate_titles.get(key) or []
                if len(ids) == 1:
                    matches.add(ids[0])
            if len(matches) == 1:
                rid = next(iter(matches))
                if rid not in used_rids:
                    mapping[index] = rid
                    used_rids.add(rid)
        self._auto_existing_map_cache[key] = dict(mapping)
        return dict(mapping)

    def _auto_ambiguous_rulate_after_cursor(self, plan: dict) -> list[dict]:
        # После первого anchor-run запрещает молча публиковать поверх неизвестных глав, добавленных вне autorun.
        pid = int(plan.get("project_id") or 0)
        state = self._project_store.get_automation_project_state(pid)
        last_rid = int(state.get("last_auto_rulate_id") or 0)
        if last_rid <= 0:
            return []
        rulate_rows = self._project_store.list_rulate_chapter_metadata(pid)
        anchor = next((row for row in rulate_rows if int(row.get("rulate_chapter_id") or 0) == last_rid), None)
        if anchor is None:
            return []
        anchor_order = int(anchor.get("toc_order") or 0)
        known_rids = set(self._auto_existing_rulate_indexes(plan).values())
        for link in self._project_store.list_source_rulate_links(pid, int(plan.get("project_source_id") or 0)):
            rid = int(link.get("rulate_chapter_id") or 0)
            if rid > 0:
                known_rids.add(rid)
        return [
            dict(row) for row in rulate_rows
            if int(row.get("toc_order") or 0) > anchor_order
            and int(row.get("rulate_chapter_id") or 0) not in known_rids
        ]

    def _build_auto_plan_preview(self, selected: list[dict]) -> list[dict]:
        plans: list[dict] = []
        for raw in selected:
            plan = dict(raw)
            start = max(1, int(plan.get("start_index") or 1))
            count = max(1, int(plan.get("chapter_count") or 1))
            end = start + count - 1
            plan.update({"start_index": start, "end_index": end, "status": "pending", "stage": "rulate_sync"})
            targets = list(range(start, end + 1))
            existing = self._auto_existing_rulate_indexes(plan)
            rows = self._project_store.list_source_chapters_by_indexes(int(plan.get("project_source_id") or 0), targets, require_saved=False)
            by_index = {int(row.get("chapter_index") or 0): row for row in rows}
            collected = 0
            translated = 0
            for index in targets:
                row = by_index.get(index) or {}
                working_len = int(row.get("edited_text_len") or 0) if str(row.get("edited_at") or "").strip() else int(row.get("normalized_text_len") or row.get("working_text_len") or row.get("text_len") or 0)
                if str(row.get("parse_status") or "") == "saved" and working_len > 0:
                    collected += 1
                if str(row.get("translation_status") or "") in {"translated", "edited"} and str(row.get("translated_text") or "").strip():
                    translated += 1
            plan["collected"] = collected
            plan["missing_source"] = max(0, count - len(existing) - collected)
            plan["translated"] = translated
            plan["existing_rulate"] = len(existing)
            plans.append(plan)
        return plans

    def _open_auto_mode(self) -> None:
        if self._automation_busy_elsewhere():
            QMessageBox.information(self, "Авторежим", "Сначала завершите текущую Source/Gemini/Rulate операцию")
            return
        active = self._project_store.get_active_automation_run()
        if active:
            self._offer_automation_resume(active)
            return
        rows = self._automation_project_rows()
        if not any(bool(row.get("eligible")) for row in rows):
            QMessageBox.information(self, "Авторежим", "Нет проектов с Rulate-аккаунтом и настроенным Source TOC")
            return
        selector = AutoProjectSelectionDialog(rows, self)
        if selector.exec() != QDialog.DialogCode.Accepted:
            return
        selected = selector.selected_projects()
        options = self._choose_auto_translation_options(selected)
        if options is None:
            return
        plans = self._build_auto_plan_preview(selected)
        from full_cycle_app.translation.usage import estimate_translation_usage
        for plan in plans:
            start = int(plan.get("start_index") or 1)
            end = int(plan.get("end_index") or start)
            plan["usage_estimate"] = estimate_translation_usage(
                self._project_store, int(plan.get("project_source_id") or 0), list(range(start, end + 1)),
                options=options, project_id=int(plan.get("project_id") or 0),
            )
        review = AutoRunReviewDialog(plans, self)
        if review.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            run_id = self._project_store.create_automation_run(plans)
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Авторежим", str(exc))
            return
        self._auto_run_id = run_id
        self._auto_plan = plans
        self._auto_existing_map_cache.clear()
        self._auto_options = dict(options)
        self._auto_project_pos = 0
        self._auto_running = True
        self._auto_resume_translation = False
        self.auto_mode_button.setEnabled(False)
        self.status.setText("Авторежим: запуск")
        self._auto_log(f"Запуск #{run_id} создан; проектов: {len(plans)}", stage="created")
        self._auto_schedule_continue()

    def _offer_automation_resume(self, active: dict | None = None) -> None:
        if self._auto_running or self._automation_busy_elsewhere():
            return
        run = dict(active or self._project_store.get_active_automation_run() or {})
        if not run:
            return
        pid = int(run.get("current_project_id") or 0)
        stage = str(run.get("current_stage") or "")
        error = str(run.get("last_error") or "").strip()
        msg = QMessageBox(self)
        msg.setWindowTitle("Незавершённый авторежим")
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setText(f"Найден запуск #{int(run.get('id') or 0)}. Проект: {pid or '—'}, этап: {stage or '—'}.")
        if error:
            msg.setInformativeText(f"Последняя ошибка: {error}\n\nПродолжить с durable состояния?")
        else:
            msg.setInformativeText("Продолжить с durable состояния?")
        continue_btn = msg.addButton("Продолжить", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = msg.addButton("Отменить запуск", QMessageBox.ButtonRole.DestructiveRole)
        msg.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(continue_btn)
        msg.exec()
        if msg.clickedButton() == cancel_btn:
            self._project_store.finish_automation_run(int(run.get("id") or 0), cancelled=True)
            self.status.setText("Авторежим отменён")
            return
        if msg.clickedButton() != continue_btn:
            return
        self._resume_automation_run(run)

    def _resume_automation_run(self, run: dict) -> None:
        if self._automation_busy_elsewhere():
            QMessageBox.information(self, "Авторежим", "Сначала завершите текущую операцию")
            return
        plan = [dict(item) for item in (run.get("plan") or []) if isinstance(item, dict)]
        options = self._choose_auto_translation_options(plan)
        if options is None:
            return
        if not plan:
            self._project_store.finish_automation_run(int(run.get("id") or 0), cancelled=True)
            QMessageBox.warning(self, "Авторежим", "Сохранённый план пуст и был отменён")
            return
        pos = next((i for i, item in enumerate(plan) if str(item.get("status") or "pending") != "completed"), len(plan))
        if pos >= len(plan):
            self._project_store.finish_automation_run(int(run.get("id") or 0))
            return
        current_stage = str(run.get("current_stage") or "")
        base_stage = current_stage.replace("_running", "")
        valid = {"rulate_sync", "source_scan", "source_parse", "glossary", "translation", "publish"}
        if base_stage in valid:
            plan[pos]["stage"] = base_stage
        self._auto_resume_translation = current_stage == "translation_running"
        self._auto_run_id = int(run.get("id") or 0)
        self._auto_plan = plan
        self._auto_existing_map_cache.clear()
        self._auto_options = dict(options)
        self._auto_project_pos = pos
        self._auto_running = True
        self.auto_mode_button.setEnabled(False)
        self._project_store.update_automation_run(self._auto_run_id, status="running", plan=self._auto_plan, last_error="")
        self._auto_log(
            f"Запуск #{self._auto_run_id} продолжен; проект {pos + 1}/{len(plan)}",
            project_id=int(plan[pos].get("project_id") or 0),
            stage=str(plan[pos].get("stage") or ""),
        )
        self._auto_schedule_continue()

    def _auto_current_plan(self) -> dict | None:
        if not self._auto_running or self._auto_project_pos < 0 or self._auto_project_pos >= len(self._auto_plan):
            return None
        return self._auto_plan[self._auto_project_pos]

    def _auto_set_stage(self, stage: str, *, running: bool = False, chapter: int = 0) -> None:
        plan = self._auto_current_plan()
        if plan is None:
            return
        if str(plan.get("stage") or "") != str(stage):
            self._invalidate_auto_existing_cache(int(plan.get("project_id") or 0))
        plan["stage"] = str(stage)
        current_stage = f"{stage}_running" if running else str(stage)
        self._project_store.update_automation_run(
            self._auto_run_id,
            status="running",
            current_project_id=int(plan.get("project_id") or 0),
            current_stage=current_stage,
            current_chapter=max(0, int(chapter or 0)),
            plan=self._auto_plan,
            last_error="",
        )
        self.status.setText(f"Авторежим: {plan.get('title') or plan.get('project_id')} — {stage}")

    def _auto_schedule_continue(self, delay_ms: int = 80) -> None:
        if self._auto_running:
            QTimer.singleShot(max(0, int(delay_ms)), self._auto_continue)

    def _auto_continue(self) -> None:
        if not self._auto_running:
            return
        if self._automation_busy_elsewhere():
            self._auto_schedule_continue(250)
            return
        while self._auto_project_pos < len(self._auto_plan) and str(self._auto_plan[self._auto_project_pos].get("status") or "") == "completed":
            self._auto_project_pos += 1
        if self._auto_project_pos >= len(self._auto_plan):
            self._project_store.finish_automation_run(self._auto_run_id)
            self._auto_log(f"Запуск #{self._auto_run_id} полностью завершён", stage="completed")
            self._auto_running = False
            self.auto_mode_button.setEnabled(True)
            self.status.setText("Авторежим завершён")
            QMessageBox.information(self, "Авторежим", "Все выбранные проекты обработаны")
            return
        plan = self._auto_current_plan()
        if plan is None:
            return
        stage = str(plan.get("stage") or "rulate_sync")
        if stage == "rulate_sync":
            self._auto_start_rulate_sync(plan)
        elif stage == "source_scan":
            self._auto_start_source_scan(plan)
        elif stage == "source_parse":
            self._auto_start_source_parse(plan)
        elif stage == "glossary":
            self._auto_start_glossary(plan)
        elif stage == "translation":
            self._auto_start_translation(plan)
        elif stage == "publish":
            self._auto_start_publish(plan)
        else:
            self._auto_pause(f"Неизвестный этап авторежима: {stage}")

    def _auto_start_rulate_sync(self, plan: dict) -> None:
        pid = int(plan.get("project_id") or 0)
        self._auto_set_stage("rulate_sync", running=True)
        self._auto_log("Синхронизация оглавления Rulate", project_id=pid, stage="rulate_sync")
        self._start_rulate_sync(pid, mode="toc")
        if self._rulate_sync_worker is None:
            self._auto_pause("Не удалось запустить Rulate TOC sync")

    def _auto_start_source_scan(self, plan: dict) -> None:
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        source = self._project_store.get_project_source(source_id)
        if not source or int(source.get("project_id") or 0) != pid:
            self._auto_pause("Источник проекта не найден")
            return
        if source.get("catalog_kind"):
            try:
                from full_cycle_app.books.source_bridge import source_toc_entries
                source_toc_entries(source, self._source_db_path)
            except (ValueError, OSError, sqlite3.Error) as exc:
                self._auto_pause(f"Внешнее оглавление недоступно: {exc}")
                return
            self._auto_set_stage("source_parse")
            self._auto_schedule_continue()
            return
        if str(source.get("domain") or "").lower() == "file":
            self._auto_set_stage("source_parse")
            self._auto_schedule_continue()
            return
        chrome_exe = str(source.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
        profile_dir = str(source.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
        try:
            request = SourceParseRequest(
                source_url=str(source.get("source_url") or ""),
                chrome_exe=chrome_exe,
                profile_dir=profile_dir,
                start_chapter_index=1,
                end_chapter_index=1,
            ).validate()
            self._active_source_project_id = pid
            self._active_source_request = request
            self._active_source_mode = "auto_catalog"
            self._auto_set_stage("source_scan", running=True)
            self._project_store.set_state(pid, stage="source", status="source_running")
            self._source_controller.start(request, PipelineContext.create(str(pid)))
        except Exception as exc:
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            self._auto_pause(f"Source TOC: {exc}")

    def _auto_target_indexes(self, plan: dict) -> list[int]:
        start = max(1, int(plan.get("start_index") or 1))
        end = max(start, int(plan.get("end_index") or start))
        return list(range(start, end + 1))

    def _auto_work_indexes(self, plan: dict) -> list[int]:
        existing = self._auto_existing_rulate_indexes(plan)
        return [index for index in self._auto_target_indexes(plan) if index not in existing]

    def _auto_missing_source_indexes(self, plan: dict) -> list[int]:
        work = self._auto_work_indexes(plan)
        if not work:
            return []
        source_id = int(plan.get("project_source_id") or 0)
        rows = self._project_store.list_source_chapters_by_indexes(source_id, work, require_saved=False)
        by_index = {int(row.get("chapter_index") or 0): row for row in rows}
        missing: list[int] = []
        for index in work:
            row = by_index.get(index) or {}
            working_len = int(row.get("edited_text_len") or 0) if str(row.get("edited_at") or "").strip() else int(row.get("normalized_text_len") or row.get("working_text_len") or row.get("text_len") or 0)
            if str(row.get("parse_status") or "") != "saved" or working_len <= 0:
                missing.append(index)
        return missing

    def _auto_start_source_parse(self, plan: dict) -> None:
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        source = self._project_store.get_project_source(source_id)
        if not source:
            self._auto_pause("Источник проекта не найден")
            return
        work = self._auto_work_indexes(plan)
        if not work:
            self._auto_log("Все плановые главы уже подтверждены на Rulate; Source не требуется", project_id=pid, stage="source_parse")
            self._auto_set_stage("publish")
            self._auto_schedule_continue()
            return
        missing = self._auto_missing_source_indexes(plan)
        if not missing:
            self._auto_log(
                f"Source уже собран для {self._format_auto_ranges(work)}",
                project_id=pid,
                stage="source_parse",
            )
            self._auto_set_stage("glossary")
            self._auto_schedule_continue()
            return
        if str(source.get("domain") or "").lower() == "file":
            self._auto_pause(
                "В файловом источнике не загружен текст глав: " + self._format_auto_ranges(missing) +
                ". Откройте карточку и дозагрузите их из EPUB/TXT."
            )
            return
        source_book_id = int(source.get("source_book_id") or 0)
        from full_cycle_app.books.source_bridge import source_toc_entries
        try:
            toc_entries = source_toc_entries(source, self._source_db_path)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._auto_pause(f"Оглавление Source: {exc}")
            return
        max_toc = max([int(row.get("chapter_index") or 0) for row in toc_entries] or [0])
        if max(missing) > max_toc:
            self._auto_pause(
                f"В Source TOC только {max_toc} глав, а план требует до {max(missing)}. "
                "После обновления источника нужные главы не появились."
            )
            return
        start, end = self._auto_contiguous_ranges(missing)[0]
        chrome_exe = str(source.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
        profile_dir = str(source.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
        try:
            request = SourceParseRequest(
                source_url=str(source.get("source_url") or ""),
                chrome_exe=chrome_exe,
                profile_dir=profile_dir,
                start_chapter_index=start,
                end_chapter_index=end,
            ).validate()
            self._active_source_project_id = pid
            self._active_source_request = request
            self._active_source_mode = "text"
            self._active_project_source_id = source_id
            self._active_source_entries = [
                dict(entry) for entry in toc_entries
                if start <= int(entry.get("chapter_index") or 0) <= end
            ]
            self._reset_source_chunk_state()
            self._auto_set_stage("source_parse", running=True, chapter=start)
            self._project_store.set_state(pid, stage="source", status="text_running")
            self._auto_log(
                f"Собираю Source {start}–{end}; всего недостаёт: {self._format_auto_ranges(missing)}",
                project_id=pid,
                stage="source_parse",
                chapter=start,
            )
            self._source_controller.start_parse(
                request, PipelineContext.create(str(pid)), book_id=source_book_id,
                toc_entries=toc_entries if source.get("catalog_kind") else None,
            )
        except Exception as exc:
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            self._active_project_source_id = None
            self._active_source_entries = []
            self._auto_pause(f"Сбор Source: {exc}")

    def _auto_prepare_translation_ui_state(self, project_id: int) -> None:
        self._active_translation_project_id = int(project_id or 0)
        self._translation_task_snapshots[project_id] = []
        self._translation_task_stages[project_id] = "Подготовка EPUB"
        self._translation_task_progress[project_id] = 0

    def _auto_start_glossary(self, plan: dict) -> None:
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        work = self._auto_work_indexes(plan)
        if not work:
            self._auto_log("Глоссарий не нужен: все плановые главы уже на Rulate", project_id=pid, stage="glossary")
            self._auto_set_stage("publish")
            self._auto_schedule_continue()
            return
        pending = self._pending_glossary_chapter_indexes(pid, work, project_source_id=source_id)
        if not self._project_glossary_snapshot(pid) and not pending:
            pending = list(work)
        if not pending:
            self._auto_log(
                f"Глоссарий уже учитывает главы {self._format_auto_ranges(work)}; повторная генерация пропущена",
                project_id=pid,
                stage="glossary",
            )
            self._auto_set_stage("translation")
            self._auto_schedule_continue()
            return
        controller = self._ensure_translation_controller()
        if controller.is_running():
            self._auto_schedule_continue(250)
            return
        try:
            self._auto_prepare_translation_ui_state(pid)
            self._auto_set_stage("glossary", running=True, chapter=min(pending))
            self._auto_log(
                f"Создаю/обновляю глоссарий по новым главам: {self._format_auto_ranges(pending)}",
                project_id=pid,
                stage="glossary",
                chapter=min(pending),
            )
            controller.start(
                project_id=pid,
                project_source_id=source_id,
                chapter_indexes=pending,
                options=dict(self._auto_options),
                glossary_only=True,
                restore_recovery=False,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self._active_translation_project_id = None
            self._auto_pause(f"Глоссарий: {exc}")

    def _auto_untranslated_indexes(self, plan: dict) -> list[int]:
        work = self._auto_work_indexes(plan)
        if not work:
            return []
        source_id = int(plan.get("project_source_id") or 0)
        rows = self._project_store.list_source_chapters_by_indexes(source_id, work, require_saved=True)
        by_index = {int(row.get("chapter_index") or 0): row for row in rows}
        result: list[int] = []
        for index in work:
            row = by_index.get(index) or {}
            status = str(row.get("translation_status") or "")
            text = str(row.get("translated_text") or "").strip()
            if str(row.get("translation_edited_at") or "").strip() and text:
                continue
            if status in {"translated", "edited"} and text and status != "stale":
                continue
            result.append(index)
        return result

    def _translation_options_for_project(self, project_id: int, base_options: dict) -> dict:
        # Подставляет в autorun зафиксированный prompt конкретного проекта вместо общего session prompt.
        prompt = self._project_store.get_project_translation_prompt(project_id)
        text = str(prompt.get("text") or "").strip()
        if not text:
            raise RuntimeError("Для проекта не выбран translation prompt")
        options = dict(base_options or {})
        options["custom_prompt"] = text
        return options

    def _auto_start_translation(self, plan: dict) -> None:
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        pending = self._auto_untranslated_indexes(plan)
        if not pending:
            self._auto_log("Все нужные главы уже переведены; перевод пропущен", project_id=pid, stage="translation")
            self._auto_set_stage("publish")
            self._auto_schedule_continue()
            return
        controller = self._ensure_translation_controller()
        if controller.is_running():
            self._auto_schedule_continue(250)
            return
        restore = False
        if self._auto_resume_translation:
            recovery = controller.inspect_recovery(pid)
            restore = bool(recovery and not recovery.get("invalid") and int(recovery.get("recoverable_count") or 0) > 0)
            self._auto_resume_translation = False
        try:
            self._auto_prepare_translation_ui_state(pid)
            self._auto_set_stage("translation", running=True, chapter=min(pending))
            self._auto_log(
                f"Перевод глав: {self._format_auto_ranges(pending)}" + ("; восстановление checkpoint" if restore else ""),
                project_id=pid,
                stage="translation",
                chapter=min(pending),
            )
            controller.start(
                project_id=pid,
                project_source_id=source_id,
                chapter_indexes=pending,
                options=self._translation_options_for_project(pid, self._auto_options),
                glossary_only=False,
                restore_recovery=restore,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self._active_translation_project_id = None
            self._auto_pause(f"Перевод: {exc}")

    def _auto_start_publish(self, plan: dict) -> None:
        # Запускает автоматическую публикацию только для готового диапазона глав.
        pid = int(plan.get("project_id") or 0)
        source_id = int(plan.get("project_source_id") or 0)
        account_id = int(plan.get("account_id") or 0)
        work = self._auto_work_indexes(plan)
        if not work:
            self._auto_log("Выкладка не нужна: все плановые главы уже есть на Rulate", project_id=pid, stage="publish")
            self._auto_complete_current_project()
            return
        summary = self._project_store.summarize_publishability(source_id, work)
        if int(summary.get("unready") or 0) > 0:
            self._auto_pause(
                f"После перевода не готовы к выкладке {int(summary.get('unready') or 0)} глав из диапазона "
                f"{self._format_auto_ranges(work)}"
            )
            return
        if int(summary.get("ready") or 0) <= 0:
            self._auto_log("Новых готовых к выкладке глав нет", project_id=pid, stage="publish")
            self._auto_complete_current_project()
            return
        try:
            self._active_publisher_project_id = pid
            self._auto_set_stage("publish", running=True, chapter=min(work))
            self._auto_log(
                f"Выкладываю главы: {self._format_auto_ranges(work)}",
                project_id=pid,
                stage="publish",
                chapter=min(work),
            )
            from full_cycle_app.publishing.controller import PublishRequest

            self._publisher_controller.start(PublishRequest(
                project_id=pid,
                project_source_id=source_id,
                account_id=account_id,
                chapter_indexes=tuple(work),
                delayed=True,
                subscription=True,
                delay_sec=0.5,
                ads_free=True,
                ads_paid=False,
            ))
        except (ValueError, RuntimeError) as exc:
            self._active_publisher_project_id = None
            self._auto_pause(f"Выкладка: {exc}")

    def _auto_advance_cursor_from_db(self) -> None:
        plan = self._auto_current_plan()
        if plan is None:
            return
        existing = self._auto_existing_rulate_indexes(plan)
        handled = set(existing)
        start = int(plan.get("start_index") or 1)
        end = int(plan.get("end_index") or start)
        cursor = start - 1
        for index in range(start, end + 1):
            if index not in handled:
                break
            cursor = index
        if cursor >= start:
            rid = int(existing.get(cursor) or 0)
            self._project_store.set_automation_cursor(int(plan.get("project_id") or 0), cursor, rulate_chapter_id=rid)
            self._project_store.update_automation_run(self._auto_run_id, current_chapter=cursor)

    def _auto_complete_current_project(self) -> None:
        plan = self._auto_current_plan()
        if plan is None:
            return
        self._auto_advance_cursor_from_db()
        existing = self._auto_existing_rulate_indexes(plan)
        targets = self._auto_target_indexes(plan)
        missing = [index for index in targets if index not in existing]
        if missing:
            self._auto_pause("Не все главы подтверждены на Rulate: " + self._format_auto_ranges(missing))
            return
        end = int(plan.get("end_index") or 0)
        rid = int(existing.get(end) or 0)
        self._project_store.set_automation_cursor(int(plan.get("project_id") or 0), end, rulate_chapter_id=rid)
        plan["status"] = "completed"
        plan["stage"] = "completed"
        self._project_store.update_automation_run(
            self._auto_run_id,
            current_project_id=int(plan.get("project_id") or 0),
            current_stage="project_completed",
            current_chapter=end,
            plan=self._auto_plan,
            last_error="",
        )
        self._auto_log(
            f"Проект завершён; auto-cursor={end}",
            project_id=int(plan.get("project_id") or 0),
            stage="project_completed",
            chapter=end,
        )
        self._auto_project_pos += 1
        self._auto_resume_translation = False
        self._auto_schedule_continue()

    def _auto_pause(self, message: str) -> None:
        if not self._auto_run_id:
            return
        text = str(message or "Ошибка авторежима")
        plan = self._auto_current_plan()
        pid = int((plan or {}).get("project_id") or 0)
        stage = str((plan or {}).get("stage") or "paused")
        self._project_store.update_automation_run(
            self._auto_run_id,
            status="paused",
            current_project_id=pid,
            current_stage=stage,
            plan=self._auto_plan,
            last_error=text,
        )
        self._auto_log(text, level="error", project_id=pid, stage=stage)
        self._auto_running = False
        self.auto_mode_button.setEnabled(True)
        self.status.setText("Авторежим приостановлен")
        QMessageBox.warning(self, "Авторежим приостановлен", text + "\n\nЗапуск сохранён. Нажмите «Авторежим», чтобы продолжить.")

