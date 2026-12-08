from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path

from full_cycle_app.common.pipeline import PipelineStage
from full_cycle_app.translation.epub_bridge import list_source_epub_chapter_indexes, validate_source_epub
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.task_worker import TranslationTaskWorker

class RetryUsageTranslationControllerMixin:
    def reconcile_completed_outputs(self, project_id: int, project_source_id: int) -> dict:
        # После crash/restart восстанавливает DB-статусы из уже записанных Gemini-файлов, если source.epub всё ещё совпадает с source БД.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        source = self.project_store.get_project_source(source_id)
        if pid <= 0 or source_id <= 0 or not source or int(source.get("project_id") or 0) != pid:
            return {"saved": 0, "qc_saved": 0, "reason": "source_mismatch"}
        project_folder = Path.cwd() / "data" / "gemini" / "projects" / f"project_{pid}"
        epub_path = project_folder / "source.epub"
        if not epub_path.exists():
            return {"saved": 0, "qc_saved": 0, "reason": "no_epub"}
        indexes = list_source_epub_chapter_indexes(epub_path)
        if not indexes:
            return {"saved": 0, "qc_saved": 0, "reason": "empty_epub"}
        chapters = self.project_store.list_source_chapters_by_indexes(source_id, indexes, require_saved=True)
        actual = {int(item.get("chapter_index") or 0) for item in chapters}
        if actual != set(indexes):
            return {"saved": 0, "qc_saved": 0, "reason": "source_incomplete"}
        try:
            bridge = validate_source_epub(epub_path=epub_path, chapters=chapters)
        except (OSError, ValueError, zipfile.BadZipFile):
            return {"saved": 0, "qc_saved": 0, "reason": "source_changed"}
        manager = TranslationProjectManager(str(project_folder))
        result = self._collect_translation_results_for_context(
            project_source_id=source_id,
            project_folder=project_folder,
            bridge=bridge,
            project_manager=manager,
            chapter_paths=list(bridge.get("chapter_paths") or []),
            include_missing=False,
            require_fresh_after_epub=False,
            skip_existing_durable=True,
        )
        translations = list(result.get("translations") or [])
        qc_by_chapter_index = dict(result.get("qc_by_chapter_index") or {})
        saved = self.project_store.save_chapter_translations(project_source_id=source_id, translations=translations) if translations else 0
        qc_saved = self.project_store.save_translation_qc_batch(
            project_source_id=source_id, qc_by_chapter_index=qc_by_chapter_index,
        ) if qc_by_chapter_index else 0
        return {"saved": saved, "qc_saved": qc_saved, "found": len(translations)}

    def _on_results_collected(self, worker: TranslationTaskWorker) -> None:
        # Коммитит переводы в SQLite одной batch-транзакцией и публикует terminal project-state.
        if self._phase == "idle":
            return
        if self._import_worker is worker:
            self._import_worker = None
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else {}
        translations = list(result.get("translations") or [])
        qc_by_chapter_index = dict(result.get("qc_by_chapter_index") or {})
        missing = list(result.get("missing") or [])
        skipped_edited = list(result.get("skipped_edited") or [])
        saved = self.project_store.save_chapter_translations(
            project_source_id=self._project_source_id,
            translations=translations,
        )
        qc_saved = self.project_store.save_translation_qc_batch(
            project_source_id=self._project_source_id,
            qc_by_chapter_index=qc_by_chapter_index,
        ) if qc_by_chapter_index else 0
        if missing:
            self.project_store.mark_translation_failed(
                project_source_id=self._project_source_id,
                chapter_indexes=missing,
                error="TranslationEngine не зарегистрировал terminal translation file",
            )
        status = "translation_partial" if missing else "translation_ready"
        self.project_store.set_state(self._project_id, stage="translator", status=status)
        self.progress.emit(100)
        self._record(
            "finished",
            f"Переводы сохранены: {saved}; QC={qc_saved}; missing={len(missing)}; edited preserved={len(skipped_edited)}",
            details={"saved": saved, "qc_saved": qc_saved, "missing": missing, "skipped_edited": skipped_edited},
        )
        payload = {
            "project_id": self._project_id,
            "project_source_id": self._project_source_id,
            "saved": saved,
            "qc_saved": qc_saved,
            "missing": missing,
            "skipped_edited": skipped_edited,
            "glossary_count": len(self._existing_glossary()),
        }
        self.log.emit(
            f"[TRANSLATOR] saved={saved} | qc={qc_saved} | missing={len(missing)} | edited_preserved={len(skipped_edited)}"
        )
        self._reset_runtime_state()
        self.busy.emit(False)
        self.finished.emit(payload)

    def _record(self, status: str, message: str, *, details: dict | None = None) -> None:
        # Пишет структурированную translator-диагностику с единым project/run context.
        if self._context is not None:
            self.diagnostics.record(self._context, PipelineStage.TRANSLATOR, status, message, details=details)

    def _finish_stopped(self) -> None:
        # Завершает пользовательскую остановку без применения частичного glossary/translation результата.
        glossary_stop = bool(self._glossary_only or self._phase == "glossary")
        status = "glossary_stopped" if glossary_stop else "translation_stopped"
        label = "Генерация глоссария" if glossary_stop else "Перевод"
        if self._project_id > 0:
            self.project_store.set_state(self._project_id, stage="translator", status=status)
        self._record("stopped", f"{label} остановлен пользователем", details={"phase": self._phase})
        self.log.emit(f"[TRANSLATOR] {label} остановлен пользователем")
        self._reset_runtime_state()
        self.busy.emit(False)
        self.finished.emit({"stopped": True, "glossary_only": glossary_stop})

    def _assembly_pending_indexes(self) -> list[int]:
        # Находит главы, у которых provider chunks уже готовы и осталась только локальная crash-safe сборка.
        task_manager = self.runtime.task_manager
        if task_manager is None:
            return []
        chapter_paths = [str(path).replace("\\", "/") for path in (self._bridge.get("chapter_paths") or [])]
        if not chapter_paths:
            return []
        try:
            statuses = task_manager.get_chapter_execution_statuses(chapter_paths)
        except (sqlite3.Error, TypeError, ValueError):
            return []
        mapping = dict(self._bridge.get("mapping") or {})
        result = []
        for path, status in statuses.items():
            if status != "awaiting_assembly":
                continue
            chapter_index = int((mapping.get(path) or {}).get("chapter_index") or 0)
            if chapter_index > 0:
                result.append(chapter_index)
        return sorted(set(result))

    def _fail(self, message: str) -> None:
        # Фиксирует terminal translator error, вычисляет только реально незавершённые главы для manual retry и освобождает runtime state.
        text = str(message or "Unknown translator error")
        project_id = int(self._project_id or 0)
        project_source_id = int(self._project_source_id or 0)
        mapping = dict(self._bridge.get("mapping") or {})
        chapter_indexes = [
            int((mapping.get(path) or {}).get("chapter_index") or 0)
            for path in self._bridge.get("chapter_paths") or []
        ]
        if not chapter_indexes:
            chapter_indexes = list(self._selected_chapter_indexes)
        chapter_indexes = sorted({value for value in chapter_indexes if value > 0})
        assembly_pending = set(self._assembly_pending_indexes())
        terminal_indexes = [value for value in chapter_indexes if value not in assembly_pending]
        retryable_indexes: list[int] = []
        if not self._glossary_only and project_source_id > 0 and terminal_indexes:
            self.project_store.mark_translation_failed(
                project_source_id=project_source_id,
                chapter_indexes=terminal_indexes,
                error=text,
            )
            retryable_indexes = self.project_store.list_retryable_failed_translation_indexes(
                project_source_id, terminal_indexes,
            )
        if assembly_pending:
            text += (
                "\n\nЛокальная сборка ожидает повтора для глав: "
                + ", ".join(str(value) for value in sorted(assembly_pending))
                + ". Их готовые Gemini-чанки сохранены и в повторный перевод не попадут."
            )
        self._last_failed_retry_context = {
            "project_id": project_id,
            "project_source_id": project_source_id,
            "chapter_indexes": retryable_indexes,
            "error": text,
        } if retryable_indexes else {}
        if project_id > 0:
            self.project_store.set_state(project_id, stage="translator", status="failed", last_error=text)
        self._record("failed", text, details={"retryable_chapter_indexes": retryable_indexes, "assembly_pending_indexes": sorted(assembly_pending)})
        self.log.emit(f"[TRANSLATOR ERROR] {text}")
        self._reset_runtime_state()
        self.busy.emit(False)
        self.failed.emit(text)

    def _reset_runtime_state(self) -> None:
        # Сбрасывает adapter state и детачит auto-checkpoint, сохранив dirty queue перед выходом из run.
        if self.runtime.task_manager is not None:
            self.runtime.task_manager.configure_recovery_checkpoint(None, None)
        self._phase = "idle"
        self._context = None
        self._project_id = 0
        self._project_source_id = 0
        self._options = {}
        self._bridge = {}
        self._project_folder = None
        self._project_manager = None
        self._active_session_id = None
        self._stopping = False
        self._glossary_only = False
        self._restore_recovery = False
        self._selected_chapter_indexes = []
        self._checkpoint_import_timer.stop()
        self._checkpoint_import_paths.clear()
        self._terminal_import_pending = False
        self.network_state_changed.emit({"health_state": "IDLE", "state": "idle"})

