from __future__ import annotations

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.common.pipeline import PipelineContext
from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.projects.ui.dialogs import AddSourceDialog
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.books.source_bridge import source_toc_entries
from full_cycle_app.sources.parsers.chapter_storage import map_parse_pages_to_toc
from full_cycle_app.sources.parsers.chunked_parse_worker import parse_result_is_successful
from full_cycle_app.sources.parsers.request import SourceParseRequest
from pathlib import Path

class SourceRuntimeMainWindowActions:
    def _parse_text_for_project(self, payload: object) -> None:
        # Запускает отдельный ChinaBookTextParseWorker по выбранному диапазону уже сохранённого TOC.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        source = dict(data.get("source") or {})
        source_book_id = int(source.get("source_book_id") or 0)
        if project_id <= 0 or source_book_id <= 0:
            QMessageBox.warning(self._project_card or self, "Сбор текста", "Не выбран проект или источник")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, "Сбор текста", "Source-операция уже выполняется")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Сбор текста", "Сначала завершите Gemini Translator")
            return

        chrome_exe = str(source.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
        profile_dir = str(source.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
        try:
            request = SourceParseRequest(
                source_url=str(source.get("source_url") or ""),
                chrome_exe=chrome_exe,
                profile_dir=profile_dir,
                start_chapter_index=int(data.get("start_chapter_index") or 1),
                end_chapter_index=data.get("end_chapter_index"),
            ).validate()
            context = PipelineContext.create(str(project_id))
            self._active_source_project_id = project_id
            self._active_source_request = request
            self._active_source_mode = "text"
            self._active_project_source_id = int(source.get("id") or 0)
            all_entries = source_toc_entries(source, self._source_db_path)
            self._active_source_entries = [
                dict(entry)
                for entry in all_entries
                if int(entry.get("chapter_index") or 0) >= request.start_chapter_index
                and (request.end_chapter_index is None or int(entry.get("chapter_index") or 0) <= request.end_chapter_index)
            ]
            self._reset_source_chunk_state()
            self._project_store.set_state(project_id, stage="source", status="text_running")
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.clear_operation_log()
                card.set_parse_busy(True)
                card.append_log(
                    f"[SOURCE] text start | book_id={source_book_id} | "
                    f"range={request.start_chapter_index}-{request.end_chapter_index}"
                )
            self._source_controller.start_parse(
                request, context, book_id=source_book_id,
                toc_entries=all_entries if source.get("catalog_kind") else None,
            )
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        except Exception as exc:
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            self._active_project_source_id = None
            self._active_source_entries = []
            QMessageBox.warning(self._project_card or self, "Сбор текста", str(exc))

    def _collect_selected_source_toc(self, payload: object) -> None:
        # Собирает TOC по URL выделенного источника карточки, включая discovery-only строку без Source ID.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        source_url = str(data.get("source_url") or "").strip()
        if project_id <= 0 or not source_url:
            QMessageBox.warning(self._project_card or self, "Источник", "Некорректный выбранный источник")
            return
        from full_cycle_app.sources.urls import source_url_identity
        if any(
            row.get("catalog_kind") and source_url_identity(row.get("source_url")) == source_url_identity(source_url)
            for row in self._project_store.list_sources(project_id)
        ):
            QMessageBox.information(
                self._project_card or self, "Источник",
                "Оглавление подключено из China Manager. Обновите его в China Manager, затем обновите карточку.",
            )
            return
        if self._source_toc_batch_account_id > 0 or self._source_toc_batch_worker is not None:
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите массовый сбор Source TOC")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите текущую Source-операцию")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите Gemini Translator")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите выкладку Rulate")
            return

        chrome_exe = str(data.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
        profile_dir = str(data.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
        try:
            request = SourceParseRequest(
                source_url=source_url,
                chrome_exe=chrome_exe,
                profile_dir=profile_dir,
            ).validate()
            context = PipelineContext.create(str(project_id))
            self._active_source_project_id = project_id
            self._active_source_request = request
            self._active_source_mode = "catalog"
            self._project_store.set_state(project_id, stage="source", status="source_running")
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.clear_operation_log()
                card.append_log(
                    f"[SOURCE] selected source TOC | project={project_id} | {request.canonical_book_url}"
                )
            self._source_controller.start(request, context)
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        except Exception as exc:
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            QMessageBox.warning(self._project_card or self, "Источник", str(exc))

    def _add_source_for_project(self, project_id: int) -> None:
        # Запускает существующий China TOC flow из карточки конкретного Rulate-проекта.
        project = self._project_store.get_project(project_id)
        if not project:
            QMessageBox.warning(self, "Источник", "Проект не найден")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите Gemini Translator")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите выкладку Rulate")
            return
        dialog = AddSourceDialog(self._project_card or self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        data = dialog.get_data()
        try:
            request = SourceParseRequest(
                source_url=data["source_url"],
                chrome_exe=data["chrome_exe"],
                profile_dir=data["profile_dir"],
            ).validate()
            context = PipelineContext.create(str(project_id))
            self._active_source_project_id = int(project_id)
            self._active_source_request = request
            self._active_source_mode = "catalog"
            self._project_store.set_state(project_id, stage="source", status="source_running")
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.clear_operation_log()
                card.append_log(f"[ORCHESTRATOR] project_id={project_id} | run_id={context.run_id}")
            self._source_controller.start(request, context)
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        except Exception as exc:
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            QMessageBox.warning(self._project_card or self, "Источник", str(exc))

    def _stop_source(self) -> None:
        # Передаёт stop активному existing source worker.
        self._source_controller.stop()

    def _set_source_busy(self, busy: bool) -> None:
        # Направляет source busy-state в карточку и общий idle registry.
        is_busy = bool(busy)
        activity_registry.set_active("source", is_busy)
        project_id = int(self._active_source_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            if self._active_source_mode == "text":
                card.set_parse_busy(is_busy)
            else:
                card.set_source_busy(is_busy)
        if is_busy:
            label = "сбор текста" if self._active_source_mode == "text" else "сбор TOC"
            self.status.setText(f"Проект {project_id}: {label}")

    def _on_source_progress(self, value: int) -> None:
        # Направляет progress source scan в открытую карточку активного проекта.
        card = self._project_card
        project_id = int(self._active_source_project_id or 0)
        if card is not None and card.project_id == project_id:
            card.set_progress(value)

    def _on_source_finished(self, envelope: object) -> None:
        # Привязывает сохранённый existing TOC к Rulate-проекту; bulk-flow сразу запускает следующий источник.
        result = dict(envelope) if isinstance(envelope, dict) else {}
        project_id = int(self._active_source_project_id or 0)
        request = self._active_source_request
        mode = str(self._active_source_mode or "")
        bulk_mode = mode == "bulk_catalog"
        try:
            if project_id <= 0 or request is None:
                raise RuntimeError("Потерян контекст проекта source scan")
            toc_count = int(result.get("toc_count") or 0)
            self._project_store.add_or_update_source(
                project_id=project_id,
                source_book_id=int(result.get("book_id") or 0),
                source_url=request.canonical_book_url,
                domain=request.domain,
                external_book_id=request.external_book_id,
                toc_count=toc_count,
                chrome_exe=request.chrome_exe,
                profile_dir=request.profile_dir,
            )
            self.status.setText(f"Проект {project_id}: TOC готов ({toc_count})")
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.set_operation_status(f"TOC источника сохранён: {toc_count} глав")
                card.set_progress(100)
            self._append_log(f"[SOURCE] project={project_id} | TOC ready={toc_count}")
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
            if bulk_mode:
                self._source_toc_batch_done += 1
                self._source_toc_batch_success += 1
                self.progress.setValue(
                    round(self._source_toc_batch_done * 100 / max(1, self._source_toc_batch_total))
                )
                self._append_log(
                    f"[SOURCE_TOC_BATCH] OK | project={project_id} | toc={toc_count}"
                )
            else:
                auto_plan = self._auto_current_plan()
                if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
                    self._auto_log(
                        f"Source TOC обновлён: {toc_count} глав",
                        project_id=project_id,
                        stage="source_scan",
                    )
                    self._auto_set_stage("source_parse")
                    self._auto_schedule_continue()
        except Exception as exc:
            if project_id > 0:
                self._project_store.set_state(project_id, stage="source", status="failed", last_error=str(exc))
            if bulk_mode:
                self._source_toc_batch_done += 1
                self._source_toc_batch_failed += 1
                self._append_log(f"[SOURCE_TOC_BATCH] ERROR | project={project_id} | {exc}")
                self.progress.setValue(
                    round(self._source_toc_batch_done * 100 / max(1, self._source_toc_batch_total))
                )
            else:
                auto_plan = self._auto_current_plan()
                if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
                    self._auto_pause(f"Источник: {exc}")
                else:
                    QMessageBox.warning(self._project_card or self, "Источник", str(exc))
        finally:
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.set_source_busy(False)
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            if bulk_mode:
                QTimer.singleShot(0, self._source_toc_batch_next)

    def _on_source_failed(self, message: str) -> None:
        # Ошибка одиночного source-flow показывается пользователю; bulk-flow логирует и продолжает очередь.
        text = str(message or "Unknown source error")
        project_id = int(self._active_source_project_id or 0)
        mode = str(self._active_source_mode or "")
        bulk_mode = mode == "bulk_catalog"
        if project_id > 0 and not (bulk_mode and self._source_toc_batch_stop_requested):
            self._project_store.set_state(project_id, stage="source", status="failed", last_error=text)
        self.status.setText(f"Проект {project_id}: ошибка source")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_operation_status("Сбор TOC завершился с ошибкой")
            card.set_source_busy(False)
        self._append_log(f"[SOURCE ERROR] {text}")
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self._active_source_project_id = None
        self._active_source_request = None
        self._active_source_mode = None

        if bulk_mode:
            if not self._source_toc_batch_stop_requested:
                self._source_toc_batch_done += 1
                self._source_toc_batch_failed += 1
                self._append_log(f"[SOURCE_TOC_BATCH] ERROR | project={project_id} | {text}")
                self.progress.setValue(
                    round(self._source_toc_batch_done * 100 / max(1, self._source_toc_batch_total))
                )
            QTimer.singleShot(0, self._source_toc_batch_next)
            return

        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            self._auto_pause(text)
            return
        QMessageBox.warning(self._project_card or self, "Source catalog", text)

    def _reset_source_chunk_state(self) -> None:
        self._active_source_chunk_rows = 0
        self._active_source_chunk_success = 0
        self._active_source_chunk_errors = 0
        self._active_source_chunk_chars = 0
        self._active_source_chunk_indexes = set()

    def _on_text_parse_chunk_finished(self, result: object) -> None:
        chunk = dict(result) if isinstance(result, dict) else {"result": result}
        project_id = int(self._active_source_project_id or 0)
        project_source_id = int(self._active_project_source_id or 0)
        if project_id <= 0 or project_source_id <= 0:
            return
        chapter_indexes = {
            int(value)
            for value in chunk.get("chapter_indexes", [])
            if int(value or 0) > 0
        }
        pages = list(chunk.get("pages") or []) if isinstance(chunk.get("pages") or [], list) else []
        entries = [
            dict(entry)
            for entry in self._active_source_entries
            if int(entry.get("chapter_index") or 0) in chapter_indexes
        ]
        try:
            chapters = map_parse_pages_to_toc(entries, pages)
            if chapters:
                self._project_store.save_source_chapters(
                    project_source_id=project_source_id,
                    chapters=chapters,
                )
            new_chapters = [
                chapter
                for chapter in chapters
                if int(chapter.get("chapter_index") or 0) not in self._active_source_chunk_indexes
            ]
            for chapter in new_chapters:
                self._active_source_chunk_indexes.add(int(chapter.get("chapter_index") or 0))
            success_now = sum(1 for chapter in new_chapters if str(chapter.get("parse_status") or "") == "saved")
            errors_now = sum(1 for chapter in new_chapters if str(chapter.get("parse_status") or "") == "error")
            chars_now = sum(len(str(chapter.get("source_text") or "")) for chapter in new_chapters)
            self._active_source_chunk_rows += len(new_chapters)
            self._active_source_chunk_success += success_now
            self._active_source_chunk_errors += errors_now
            self._active_source_chunk_chars += chars_now

            chunk_no = int(chunk.get("chunk_number") or 0)
            chunk_count = int(chunk.get("chunk_count") or 0)
            progress = int(chunk.get("progress") or 0)
            stopped = bool(chunk.get("stopped"))
            blocked = bool(chunk.get("blocked"))
            self._project_store.set_state(project_id, stage="source", status="text_running")
            card = self._project_card
            if card is not None and card.project_id == project_id:
                if stopped:
                    card.set_operation_status(
                        f"\u0421\u0431\u043e\u0440 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d \u0432 \u0431\u043b\u043e\u043a\u0435 {chunk_no}/{chunk_count}; "
                        f"\u0437\u0430\u043a\u0440\u044b\u0442\u044b\u0439 \u043f\u0440\u043e\u0433\u0440\u0435\u0441\u0441 {progress}%"
                    )
                elif blocked:
                    card.set_operation_status(
                        f"\u0411\u043b\u043e\u043a {chunk_no}/{chunk_count} \u043d\u0435 \u0437\u0430\u043a\u0440\u044b\u0442: "
                        f"\u043e\u0448\u0438\u0431\u043e\u043a {errors_now}; \u043f\u043b\u043e\u0442\u043d\u044b\u0439 \u043f\u0440\u043e\u0433\u0440\u0435\u0441\u0441 {progress}%"
                    )
                else:
                    card.set_operation_status(
                        f"\u0411\u043b\u043e\u043a {chunk_no}/{chunk_count} \u0437\u0430\u043a\u0440\u044b\u0442 ({progress}%): "
                        f"\u0443\u0441\u043f\u0435\u0448\u043d\u043e {success_now}, \u043e\u0448\u0438\u0431\u043e\u043a {errors_now}"
                    )
                if card.selected_source_book_id > 0:
                    self._load_source_toc_in_card(card.selected_source_book_id)
            self._append_log(
                f"[SOURCE] chunk stored | project={project_id} | chunk={chunk_no}/{chunk_count} | "
                f"progress={progress}% | rows={len(new_chapters)} | ok={success_now} | errors={errors_now}"
            )
        except Exception as exc:
            self._append_log(f"[SOURCE CHUNK ERROR] {exc}")
            self._source_controller.stop()
            self._project_store.set_state(project_id, stage="source", status="failed", last_error=str(exc))
            auto_plan = self._auto_current_plan()
            if not (self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id):
                QMessageBox.warning(self._project_card or self, "\u0421\u0431\u043e\u0440 \u0442\u0435\u043a\u0441\u0442\u0430", str(exc))

    def _on_text_parse_finished(self, result: object) -> None:
        parse_result = dict(result) if isinstance(result, dict) else {"result": result}
        project_id = int(self._active_source_project_id or 0)
        project_source_id = int(self._active_project_source_id or 0)
        chunked = bool(parse_result.get("chunked"))
        stopped = bool(parse_result.get("stopped"))
        blocked = bool(parse_result.get("blocked"))
        parse_errors = int(parse_result.get("error_count") or 0)
        completed_chunks = int(parse_result.get("completed_chunks") or 0) if chunked else 1
        parse_success = parse_result_is_successful(parse_result)
        saved = 0
        saved_chars = 0
        auto_plan = self._auto_current_plan()
        auto_match = bool(self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id)
        try:
            if project_id <= 0 or project_source_id <= 0:
                raise RuntimeError("Lost source chapter context while storing parse result")
            if chunked:
                saved = int(self._active_source_chunk_rows or 0)
                saved_chars = int(self._active_source_chunk_chars or 0)
                parse_errors = max(parse_errors, int(self._active_source_chunk_errors or 0))
            else:
                pages = list(parse_result.get("pages") or []) if isinstance(parse_result.get("pages") or [], list) else []
                chapters = map_parse_pages_to_toc(self._active_source_entries, pages)
                saved = self._project_store.save_source_chapters(
                    project_source_id=project_source_id,
                    chapters=chapters,
                )
                saved_chars = sum(len(str(chapter.get("source_text") or "")) for chapter in chapters)

            status = "text_ready" if parse_success else "text_partial"
            self._project_store.set_state(project_id, stage="source", status=status)
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.set_parse_busy(False)
                if chunked:
                    final_progress = max(0, min(100, int(parse_result.get("progress") or 0)))
                    card.set_progress(final_progress)
                    if stopped:
                        card.set_operation_status(
                            f"\u0421\u0431\u043e\u0440 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d \u043d\u0430 {final_progress}%: "
                            f"\u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e {saved} \u0433\u043b\u0430\u0432, {saved_chars} \u0441\u0438\u043c\u0432\u043e\u043b\u043e\u0432"
                        )
                    elif blocked:
                        card.set_operation_status(
                            f"\u0421\u0431\u043e\u0440 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d \u043d\u0430 \u043d\u0435\u0437\u0430\u043a\u0440\u044b\u0442\u043e\u043c \u0431\u043b\u043e\u043a\u0435; "
                            f"\u043f\u043b\u043e\u0442\u043d\u044b\u0439 \u043f\u0440\u043e\u0433\u0440\u0435\u0441\u0441 {final_progress}%, \u043e\u0448\u0438\u0431\u043e\u043a {parse_errors}"
                        )
                    else:
                        card.set_operation_status(
                            f"\u0421\u0431\u043e\u0440 \u043f\u043e \u0431\u043b\u043e\u043a\u0430\u043c \u0437\u0430\u0432\u0435\u0440\u0448\u0451\u043d: "
                            f"\u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e {saved} \u0433\u043b\u0430\u0432, {saved_chars} \u0441\u0438\u043c\u0432\u043e\u043b\u043e\u0432"
                            + (f", \u043e\u0448\u0438\u0431\u043e\u043a: {parse_errors}" if parse_errors else "")
                        )
                else:
                    card.set_progress(100)
                    card.set_operation_status(
                        f"\u0421\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e \u0432 \u0411\u0414: {saved} \u0433\u043b\u0430\u0432, {saved_chars} \u0441\u0438\u043c\u0432\u043e\u043b\u043e\u0432"
                        + (f", \u043e\u0448\u0438\u0431\u043e\u043a: {parse_errors}" if parse_errors else "")
                    )
                if card.selected_source_book_id > 0:
                    self._load_source_toc_in_card(card.selected_source_book_id)
            self._append_log(
                f"[SOURCE] text stored | project={project_id} | chapters={saved} | "
                f"chars={saved_chars} | errors={parse_errors} | chunked={chunked} | "
                f"completed_chunks={completed_chunks} | stopped={stopped} | blocked={blocked}"
            )
        except Exception as exc:
            if project_id > 0:
                self._project_store.set_state(project_id, stage="source", status="failed", last_error=str(exc))
            card = self._project_card
            if card is not None and card.project_id == project_id:
                card.set_parse_busy(False)
                card.set_operation_status("\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u0441\u043e\u0431\u0440\u0430\u043d\u043d\u044b\u0435 \u0433\u043b\u0430\u0432\u044b \u0432 \u0411\u0414")
            if auto_match:
                self._auto_pause(f"Сбор Source: {exc}")
            else:
                QMessageBox.warning(self._project_card or self, "\u0421\u0431\u043e\u0440 \u0442\u0435\u043a\u0441\u0442\u0430", str(exc))
        finally:
            if project_id > 0:
                self._refresh_project_row(project_id)
                self._select_project_by_id(project_id)
                self._refresh_project_card(project_id)
            self._active_source_project_id = None
            self._active_source_request = None
            self._active_source_mode = None
            self._active_project_source_id = None
            self._active_source_entries = []
            self._reset_source_chunk_state()
        if auto_match and self._auto_running:
            if not parse_success:
                self._auto_pause(
                    f"Сбор Source завершён не полностью: ошибок={parse_errors}, "
                    f"completed_chunks={completed_chunks}, stopped={stopped}, blocked={blocked}"
                )
            else:
                self._auto_log(
                    f"Source сохранён: глав {saved}, символов {saved_chars}",
                    project_id=project_id,
                    stage="source_parse",
                )
                self._auto_set_stage("source_parse")
                self._auto_schedule_continue()

    def _on_text_parse_failed(self, message: str) -> None:
        text = str(message or "Unknown source parse error")
        project_id = int(self._active_source_project_id or 0)
        partial_rows = int(self._active_source_chunk_rows or 0)
        if project_id > 0:
            status = "text_partial" if partial_rows > 0 else "failed"
            self._project_store.set_state(project_id, stage="source", status=status, last_error=text)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_parse_busy(False)
            if partial_rows > 0:
                card.set_operation_status(
                    f"\u0421\u0431\u043e\u0440 \u043f\u0440\u0435\u0440\u0432\u0430\u043d \u043e\u0448\u0438\u0431\u043a\u043e\u0439; "
                    f"\u0443\u0436\u0435 \u0441\u043e\u0445\u0440\u0430\u043d\u0435\u043d\u043e {partial_rows} \u0433\u043b\u0430\u0432"
                )
                if card.selected_source_book_id > 0:
                    self._load_source_toc_in_card(card.selected_source_book_id)
            else:
                card.set_operation_status("\u0421\u0431\u043e\u0440 \u0442\u0435\u043a\u0441\u0442\u0430 \u0437\u0430\u0432\u0435\u0440\u0448\u0438\u043b\u0441\u044f \u0441 \u043e\u0448\u0438\u0431\u043a\u043e\u0439")
        self._append_log(
            f"[SOURCE TEXT ERROR] {text} | preserved_chunk_rows={partial_rows}"
        )
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self._active_source_project_id = None
        self._active_source_request = None
        self._active_source_mode = None
        self._active_project_source_id = None
        self._active_source_entries = []
        self._reset_source_chunk_state()
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == project_id:
            self._auto_pause(text)
            return
        QMessageBox.warning(self._project_card or self, "\u0421\u0431\u043e\u0440 \u0442\u0435\u043a\u0441\u0442\u0430", text)

