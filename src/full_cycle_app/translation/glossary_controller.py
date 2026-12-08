from __future__ import annotations

import sqlite3
from pathlib import Path

from PyQt6 import QtCore

from full_cycle_app.translation.gemini.utils.glossary_tools import TaskPreparer
from full_cycle_app.translation.gemini.utils.chapter_context import batch_chapter_paths_by_size, context_is_current
from full_cycle_app.translation.task_worker import TranslationTaskWorker

class GlossaryTranslationControllerMixin:
    def _prepare_translation_plan(self) -> dict:
        # Строит normal existing queue по exact выбору, используя full-book размеры как отдельный baseline.
        settings = self._translation_settings()
        selected_sizes = self._task_sizes()
        book_sizes = self._book_task_sizes()
        preparer = TaskPreparer(settings, selected_sizes, book_sizes)
        payloads = preparer.prepare_tasks(list(self._bridge.get("chapter_paths") or []))
        if not payloads:
            raise RuntimeError("TaskPreparer не создал задач перевода")
        return {"settings": settings, "payloads": payloads}


    def _prepare_chapter_context_plan(self) -> dict:
        # Build bounded context batches while preserving the real full-book predecessor dependency for every chapter.
        chapter_paths = [str(path).replace("\\", "/") for path in (self._bridge.get("chapter_paths") or [])]
        if not chapter_paths:
            raise RuntimeError("Нет глав для context pre-pass")
        sizes = self._task_sizes()
        limit = max(2500, int(self._options.get("task_size_limit") or 30000))
        settings = self._translation_settings()
        glossary_hash = str(settings.get("chapter_context_glossary_fingerprint") or "")
        context_dependencies, predecessor_sources = self._chapter_context_dependencies(chapter_paths)
        epub_path = str(self._bridge.get("epub_path") or "")
        pending_paths: list[str] = []
        cache_hits = 0
        context_source_hashes = self._chapter_context_source_hashes(chapter_paths)
        assert self._project_manager is not None
        for chapter_path in chapter_paths:
            source_hash = str(context_source_hashes.get(chapter_path) or "")
            snapshot = self._project_manager.load_chapter_context(chapter_path)
            if source_hash and context_is_current(
                snapshot,
                source_hash=source_hash,
                glossary_hash=glossary_hash,
                predecessor=context_dependencies.get(chapter_path),
            ):
                cache_hits += 1
            else:
                pending_paths.append(chapter_path)
        batches = batch_chapter_paths_by_size(
            pending_paths,
            sizes,
            limit,
            ordered_paths=list(self._bridge.get("book_chapter_paths") or chapter_paths),
        )
        settings.update({
            "chapter_context_enabled": True,
            "chapter_context_data": {},
            "chapter_context_fingerprint": "",
        })
        payloads = []
        for batch in batches:
            predecessors = {path: context_dependencies.get(path, {}) for path in batch}
            first_path = batch[0]
            first_predecessor = dict(context_dependencies.get(first_path) or {})
            predecessor_anchor = {}
            if str(first_predecessor.get("chapter_path") or ""):
                predecessor_anchor = {
                    "chapter_path": str(first_predecessor.get("chapter_path") or ""),
                    "source": str(predecessor_sources.get(first_path) or ""),
                    "translation_tail": str(first_predecessor.get("translation_tail") or ""),
                }
            payloads.append((
                "chapter_context_task",
                epub_path,
                batch,
                {
                    "phase": "extract",
                    "schema_version": 3,
                    "predecessors": predecessors,
                    "predecessor_anchor": predecessor_anchor,
                },
            ))
        return {
            "settings": settings,
            "payloads": payloads,
            "cache_hits": cache_hits,
            "pending_chapters": len(pending_paths),
            "cache_hit_all": bool(chapter_paths) and not pending_paths,
        }

    def _start_chapter_context_prepare(self) -> None:
        worker = TranslationTaskWorker(self._prepare_chapter_context_plan)
        self._context_prepare_worker = worker
        worker.finished.connect(lambda current=worker: self._on_chapter_context_plan_ready(current))
        worker.start()

    def _on_chapter_context_plan_ready(self, worker: TranslationTaskWorker) -> None:
        if self._phase == "idle":
            return
        if self._context_prepare_worker is worker:
            self._context_prepare_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else None
        if not result:
            self._fail("Semantic preflight plan завершился без результата")
            return
        if result.get("cache_hit_all"):
            self.log.emit(
                f"[SEMANTIC-PREFLIGHT] cache hit: {int(result.get('cache_hits') or 0)} глав; provider session не требуется."
            )
            self._phase = "chapter_context"
            self.progress.emit(35)
            if self._glossary_only:
                try:
                    self._persist_semantic_preflight_glossary()
                    self._finish_glossary_only()
                except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
                    self._fail(str(exc))
                return
            self.stage_changed.emit("Подготовка задач перевода")
            self._start_translation_prepare()
            return
        if not result.get("payloads"):
            self._fail("Semantic preflight не создал задач для отсутствующих snapshots")
            return
        payloads = list(result["payloads"])
        self.log.emit(
            f"[SEMANTIC-PREFLIGHT] cache={int(result.get('cache_hits') or 0)} | "
            f"pending={int(result.get('pending_chapters') or 0)} | requests~={len(payloads)}"
        )
        self._phase = "chapter_context_queue"
        self.stage_changed.emit("Сохранение очереди анализа книги")
        queue_worker = TranslationTaskWorker(self._commit_chapter_context_queue, payloads)
        self._context_queue_worker = queue_worker
        queue_worker.finished.connect(
            lambda current=queue_worker, settings=dict(result["settings"]), count=len(payloads):
            self._on_chapter_context_queue_committed(current, settings, count)
        )
        queue_worker.start()

    def _commit_chapter_context_queue(self, payloads: list[tuple]) -> dict:
        # Context is a rebuildable pre-pass and must not replace the crash-recovery snapshot for translation work.
        assert self.runtime.task_manager is not None
        self.runtime.task_manager.configure_recovery_checkpoint(None, None)
        self.runtime.task_manager.clear_all_queues()
        self.runtime.task_manager.set_pending_tasks(payloads)
        return {"queued": len(payloads)}

    def _on_chapter_context_queue_committed(self, worker: TranslationTaskWorker, settings: dict, task_count: int) -> None:
        if self._phase == "idle":
            return
        if self._context_queue_worker is worker:
            self._context_queue_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        self._phase = "chapter_context"
        self._active_session_id = None
        self.stage_changed.emit("Анализ книги: контекст + термины")
        self.project_store.set_state(
            self._project_id,
            stage="translator",
            status="glossary_running" if self._glossary_only else "translation_preparing",
        )
        self._record(
            "semantic_preflight_started",
            f"Запущено semantic preflight tasks: {task_count}",
            details={"tasks": task_count, "mode": "chapter_memory_plus_session_ledger"},
        )
        self.progress.emit(10)
        assert self.runtime.event_bus is not None
        self.runtime.event_bus.event_posted.emit({
            "event": "start_session_requested",
            "source": "FullCycleTranslator",
            "data": {"settings": settings},
        })

    def _start_translation_prepare(self) -> None:
        # Уводит построение translation task plan из GUI thread и использует уже сохранённый project glossary.
        worker = TranslationTaskWorker(self._prepare_translation_plan)
        self._translation_prepare_worker = worker
        worker.finished.connect(lambda current=worker: self._on_translation_plan_ready(current))
        worker.start()

    def _on_translation_plan_ready(self, worker: TranslationTaskWorker) -> None:
        # Передаёт готовый existing plan отдельному DB worker для queue commit + crash-safe checkpoint.
        if self._phase == "idle":
            return
        if self._translation_prepare_worker is worker:
            self._translation_prepare_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else None
        if not result:
            self._fail("Translation plan завершился без результата")
            return
        payloads = list(result.get("payloads") or [])
        if not payloads:
            self._fail("Translation plan не содержит задач")
            return
        self._phase = "translation_queue"
        self.stage_changed.emit("Сохранение очереди перевода")
        queue_worker = TranslationTaskWorker(self._commit_translation_queue, payloads)
        self._queue_worker = queue_worker
        queue_worker.finished.connect(
            lambda current=queue_worker, settings=result["settings"], count=len(payloads):
            self._on_translation_queue_committed(current, settings, count)
        )
        queue_worker.start()

    def _recovery_paths(self) -> tuple[Path, Path]:
        # Возвращает project-local existing EPUB и queue snapshot для текущего controller run.
        if self._project_folder is None:
            raise RuntimeError("Gemini project folder не подготовлен")
        return self._project_folder / "source.epub", self._project_folder / "queue_snapshot.db"

    def _commit_translation_queue(self, payloads: list[tuple]) -> dict:
        # Атомарно заменяет existing queue и фиксирует стартовый recovery snapshot до запуска TranslationEngine.
        assert self.runtime.task_manager is not None
        epub_path, snapshot_path = self._recovery_paths()
        self.runtime.task_manager.configure_recovery_checkpoint(str(snapshot_path), str(epub_path))
        self.runtime.task_manager.clear_all_queues()
        self.runtime.task_manager.set_pending_tasks(payloads)
        checkpoint_ok = self.runtime.task_manager.save_queue_snapshot(str(snapshot_path), str(epub_path))
        return {"checkpoint_ok": bool(checkpoint_ok)}

    def _on_translation_queue_committed(self, worker: TranslationTaskWorker, settings: dict, task_count: int) -> None:
        # Запускает engine только после terminal результата background queue/checkpoint commit.
        if self._phase == "idle":
            return
        if self._queue_worker is worker:
            self._queue_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else {}
        if not result.get("checkpoint_ok"):
            self.log.emit("[RECOVERY WARN] Не удалось подтвердить стартовый queue_snapshot.db; сессия продолжится без гарантии crash restore")
        self._start_translation_engine(settings, task_count=task_count, recovered=False)

    def _start_recovery_restore(self) -> None:
        # Загружает незавершённую existing queue из project checkpoint в background worker без перестройки TaskPreparer.
        worker = TranslationTaskWorker(self._restore_recovery_plan)
        self._recovery_worker = worker
        worker.finished.connect(lambda current=worker: self._on_recovery_restored(current))
        worker.start()

    def _restore_recovery_plan(self) -> dict:
        # Валидирует source EPUB, восстанавливает queue ownership/state и собирает текущий session settings snapshot.
        assert self.runtime.task_manager is not None
        epub_path, snapshot_path = self._recovery_paths()
        if not snapshot_path.exists():
            raise ValueError("Recovery checkpoint уже отсутствует")
        self.runtime.task_manager.configure_recovery_checkpoint(str(snapshot_path), str(epub_path))
        recovered_paths = list(self.runtime.task_manager.load_queue_snapshot(str(snapshot_path), str(epub_path)) or [])
        mapping = dict(self._bridge.get("mapping") or {})
        selected_paths = [path for path in recovered_paths if path in mapping]
        if not selected_paths:
            raise ValueError("Recovery queue не содержит глав текущего source")
        self._bridge["chapter_paths"] = list(dict.fromkeys(selected_paths))
        checkpoint_ok = self.runtime.task_manager.save_queue_snapshot(str(snapshot_path), str(epub_path))
        return {
            "settings": self._translation_settings(),
            "chapter_paths": list(self._bridge["chapter_paths"]),
            "checkpoint_ok": bool(checkpoint_ok),
        }

    def _on_recovery_restored(self, worker: TranslationTaskWorker) -> None:
        # Продолжает восстановленную сессию только после успешной проверки existing snapshot и source identity.
        if self._phase == "idle":
            return
        if self._recovery_worker is worker:
            self._recovery_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else None
        if not result:
            self._fail("Recovery worker завершился без результата")
            return
        if not result.get("checkpoint_ok"):
            self.log.emit("[RECOVERY WARN] Восстановленная очередь загружена, но повторный checkpoint не подтверждён")
        self.log.emit(f"[RECOVERY] Восстановлено глав: {len(result.get('chapter_paths') or [])}")
        self._record(
            "recovery_restored",
            f"Восстановлена очередь перевода: {len(result.get('chapter_paths') or [])} глав",
            details={"chapter_paths": list(result.get("chapter_paths") or [])},
        )
        summary = self.runtime.task_manager.get_execution_summary() if self.runtime.task_manager is not None else {}
        task_count = int(summary.get("active_tasks", 0) or 0) + int(summary.get("completed_tasks", 0) or 0) + int(summary.get("failed_tasks", 0) or 0)
        self._start_translation_engine(dict(result["settings"]), task_count=max(1, task_count), recovered=True)

    def _start_translation_engine(self, settings: dict, *, task_count: int, recovered: bool) -> None:
        # Публикует единственный start_session_requested после готовой fresh/recovered existing queue.
        assert self.runtime.event_bus is not None
        self._phase = "translation"
        self._active_session_id = None
        self.stage_changed.emit("Перевод + coverage/repair" + (" (recovery)" if recovered else ""))
        self.project_store.set_state(self._project_id, stage="translator", status="translation_running")
        self._record(
            "translation_started",
            f"Запущено translation tasks: {task_count}",
            details={"tasks": task_count, "recovered": bool(recovered)},
        )
        self.progress.emit(10)
        self.runtime.event_bus.event_posted.emit({
            "event": "start_session_requested",
            "source": "FullCycleTranslator",
            "data": {"settings": settings},
        })

    @QtCore.pyqtSlot(dict)
    def _on_runtime_event(self, event: dict) -> None:
        # Task queue UI может прислать последний compact delta уже ПОСЛЕ session_finished:
        # TaskManager обновляет UI-cache асинхронно. Поэтому task_state_changed нельзя
        # отбрасывать только потому, что controller уже успел перейти в idle. Иначе
        # последняя задача остаётся визуально «В работе» до следующего запуска.
        event_name = str(event.get("event") or "")
        data = event.get("data") or {}
        if event_name == "task_state_changed":
            if isinstance(data, dict) and (
                "snapshot" in data or "changed_tasks" in data or "removed_task_ids" in data or "task_order" in data
            ):
                self.tasks_changed.emit(dict(data))
            else:
                # Compatibility fallback для старого/неполного runtime event.
                self.tasks_changed.emit(self.current_task_snapshot())
            return
        # Остальные runtime events относятся только к активной Gemini session.
        if not self.is_running():
            return
        if event_name == "network_resilience_state_changed" and self._active_session_id and event.get("session_id") == self._active_session_id:
            payload = dict(data) if isinstance(data, dict) else {}
            self.network_state_changed.emit(payload)
            return
        if event_name == "provider_transient_warning_received" and self._active_session_id and event.get("session_id") == self._active_session_id:
            # Сохраняет authoritative OFFLINE/PROBING/RECOVERING snapshot и дополняет его данными конкретного transient сбоя.
            warning = dict(data) if isinstance(data, dict) else {}
            original_exception = warning.pop("original_exception", None)
            network_snapshot = getattr(original_exception, "network_controller_state", None)
            payload = dict(network_snapshot) if isinstance(network_snapshot, dict) else {}
            payload.update(warning)
            payload.setdefault("health_state", "DEGRADED")
            self.network_state_changed.emit(payload)
            return
        if event_name == "log_message":
            message = str(data.get("message") or "")
            if message:
                self.log.emit(message)
            return
        if event_name == "api_key_replenishment_requested" and self._active_session_id and event.get("session_id") == self._active_session_id:
            payload = dict(data) if isinstance(data, dict) else {}
            payload["phase"] = self._phase
            self.key_replenishment_requested.emit(payload)
            return
        if event_name == "session_started" and event.get("source") == "TranslationEngine":
            self._active_session_id = str(event.get("session_id") or data.get("session_id") or "") or None
            self.network_state_changed.emit({"health_state": "HEALTHY", "state": "healthy"})
            self._record("session_started", f"Gemini session started: {self._phase}", details={"session_id": self._active_session_id})
            if self._stopping and self.runtime.event_bus is not None and self._active_session_id:
                self.runtime.event_bus.event_posted.emit({
                    "event": "manual_stop_requested",
                    "source": "FullCycleTranslator",
                    "session_id": self._active_session_id,
                    "data": {},
                })
            return
        if event_name == "task_finished" and self._active_session_id and event.get("session_id") == self._active_session_id:
            self._update_task_progress()
            if self._phase == "translation":
                chapter_path = self._chapter_path_from_task_event(data)
                if chapter_path:
                    self._queue_translation_checkpoint_import([chapter_path])
            return
        if event_name == "assembly_finished" and self._active_session_id and event.get("session_id") == self._active_session_id:
            if self._phase == "translation":
                chapter_path = str(data.get("original_chapter_path") or "").replace("\\", "/")
                if chapter_path:
                    self._queue_translation_checkpoint_import([chapter_path])
            return
        if event_name == "session_finished" and self._active_session_id and event.get("session_id") == self._active_session_id:
            self._handle_session_finished(dict(data), session_id=self._active_session_id)

    def _update_task_progress(self) -> None:
        # Оценивает progress по terminal task-count центральной existing queue без вмешательства в task ownership.
        if self.runtime.task_manager is None:
            return
        summary = self.runtime.task_manager.get_execution_summary()
        completed = int(summary.get("completed_tasks", 0) or 0)
        failed = int(summary.get("failed_tasks", 0) or 0)
        pending = int(summary.get("active_tasks", 0) or 0)
        total = completed + failed + pending
        if total <= 0:
            return
        ratio = (completed + failed) / total
        if self._phase == "glossary":
            value = 10 + int(ratio * 85)
        else:
            value = 10 + int(ratio * 85)
        self.progress.emit(max(0, min(95, value)))

    def _handle_session_finished(self, data: dict, *, session_id: str = "") -> None:
        # Завершает текущую Gemini session, durable-пишет API usage и запускает следующую фазу/import.
        outcome = data.get("outcome") or {}
        execution = outcome.get("execution") or {}
        api_usage = outcome.get("api") or {}
        execution_status = str(execution.get("status") or "")
        phase = self._phase
        self._record("session_finished", f"Gemini session finished: {phase}", details={"execution_status": execution_status, "outcome": outcome})
        sid = str(session_id or self._active_session_id or "").strip()
        usage_operation = "glossary" if self._glossary_only and phase == "chapter_context" else (phase or "translation")
        if sid:
            try:
                self.project_store.record_project_api_usage(
                    project_id=self._project_id,
                    project_source_id=self._project_source_id,
                    session_id=sid,
                    operation=usage_operation,
                    provider="gemini",
                    model=str(self._options.get("model") or ""),
                    status=execution_status,
                    chapter_count=int(execution.get("chapter_count") or execution.get("translation_task_count") or 0),
                    api_usage=dict(api_usage),
                )
                tokens = dict(api_usage.get("token_totals") or {})
                self.log.emit(
                    "[API-USAGE] "
                    f"{usage_operation}: requests={int(api_usage.get('provider_requests') or 0)}, "
                    f"keys={len(api_usage.get('requests_by_key') or {})}, "
                    f"input={int(tokens.get('prompt') or 0)}, output={int(tokens.get('output') or 0)}, "
                    f"thought={int(tokens.get('thought') or 0)}, total={int(tokens.get('total') or 0)}."
                )
            except (sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
                self.log.emit(f"[API-USAGE WARN] Не удалось сохранить статистику сессии: {exc}")
        self._active_session_id = None
        if self._stopping or execution_status == "cancelled":
            self._finish_stopped()
            return
        if phase == "translation" and execution_status == "partial":
            # Partial chapter sessions can still contain many durable terminal outputs.
            # Import them first and derive the retry scope from the final files/DB state;
            # otherwise the UI can offer already successful chapters while the last
            # checkpoint import is still catching up.
            self.log.emit(
                "[TRANSLATOR] Partial Gemini session: импортирую terminal outputs перед расчётом retry scope."
            )
            self._prune_terminal_recovery_checkpoint()
            self._start_result_import()
            return
        if execution_status not in {"completed", "not_applicable"}:
            # Не предлагает повторный Gemini для глав, у которых provider chunks уже готовы и осталась только локальная assembly.
            assembly_pending = int(execution.get("assembly_pending_count") or 0)
            failed_count = int(execution.get("translation_failed_count") or 0)
            unfinished_count = int(execution.get("translation_unfinished_count") or 0)
            if assembly_pending and failed_count == 0 and unfinished_count == assembly_pending:
                self._fail(
                    f"Перевод Gemini готов, но локальная сборка не завершена для {assembly_pending} глав. "
                    "Готовые чанки сохранены и повторно в Gemini не отправляются."
                )
            else:
                self._fail(f"Gemini {phase} session завершилась со статусом {execution_status or 'unknown'}")
            return
        if phase == "chapter_context":
            if self._glossary_only:
                try:
                    self._persist_semantic_preflight_glossary()
                    self._finish_glossary_only()
                except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
                    self._fail(str(exc))
                return
            self.log.emit("[SEMANTIC-PREFLIGHT] Анализ завершен; session ledger зафиксирован, запускаю обычную очередь перевода.")
            self.progress.emit(35)
            self.stage_changed.emit("Подготовка задач перевода")
            self._start_translation_prepare()
            return
        if phase == "glossary":
            try:
                self._persist_glossary_result()
                if self._glossary_only:
                    self._finish_glossary_only()
                else:
                    self.progress.emit(48)
                    self._start_translation_prepare()
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                self._fail(str(exc))
            return
        if phase == "translation":
            self._prune_terminal_recovery_checkpoint()
            self._start_result_import()

