from __future__ import annotations

from full_cycle_app.translation.api_keys import filter_valid_api_keys

import json
import os
import uuid
import zipfile
from pathlib import Path

from PyQt6 import QtCore

from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.sources.chapter_order import source_sequence_error
from full_cycle_app.sources.normalization import learn_timotxt_hangul_mapping, merge_hangul_mappings
from full_cycle_app.translation.epub_bridge import (
    build_source_epub,
    list_source_epub_chapter_indexes,
    validate_source_epub,
    working_source_text,
)
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.runtime import GeminiRuntime
from full_cycle_app.translation.task_worker import TranslationTaskWorker

class LifecycleTranslationControllerMixin:
    def __init__(
        self,
        *,
        project_store: ProjectStore,
        diagnostics: DiagnosticsStore,
        runtime: GeminiRuntime,
        parent=None,
    ):
        # Создаёт adapter между project SQLite и неизменённым Gemini core/runtime.
        super().__init__(parent)
        self.project_store = project_store
        self.diagnostics = diagnostics
        self.runtime = runtime
        self._phase = "idle"
        self._context: PipelineContext | None = None
        self._project_id = 0
        self._project_source_id = 0
        self._options: dict = {}
        self._bridge: dict = {}
        self._project_folder: Path | None = None
        self._project_manager: TranslationProjectManager | None = None
        self._active_session_id: str | None = None
        self._stopping = False
        self._glossary_only = False
        self._restore_recovery = False
        self._selected_chapter_indexes: list[int] = []
        self._last_failed_retry_context: dict = {}
        self._prepare_worker: TranslationTaskWorker | None = None
        self._translation_prepare_worker: TranslationTaskWorker | None = None
        self._context_prepare_worker: TranslationTaskWorker | None = None
        self._context_queue_worker: TranslationTaskWorker | None = None
        self._queue_worker: TranslationTaskWorker | None = None
        self._recovery_worker: TranslationTaskWorker | None = None
        self._import_worker: TranslationTaskWorker | None = None
        self._checkpoint_import_worker: TranslationTaskWorker | None = None
        self._checkpoint_import_paths: set[str] = set()
        self._terminal_import_pending = False
        self._checkpoint_import_timer = QtCore.QTimer(self)
        self._checkpoint_import_timer.setSingleShot(True)
        self._checkpoint_import_timer.setInterval(650)
        self._checkpoint_import_timer.timeout.connect(self._flush_translation_checkpoint_import)
        self._event_bus_connected = False

    def is_running(self) -> bool:
        # Возвращает true для любого активного шага DB→EPUB→glossary→translation→DB.
        return self._phase != "idle"

    def current_task_snapshot(self) -> list[dict]:
        # Возвращает последнюю compact UI-проекцию existing queue без SQLite-чтения из карточки проекта.
        if self.runtime.task_manager is None:
            return []
        return [dict(item) for item in self.runtime.task_manager.get_ui_state_list() if isinstance(item, dict)]

    def last_failed_retry_context(self) -> dict:
        # Возвращает immutable-копию последнего manual retry scope, вычисленного после terminal Gemini failure.
        return dict(self._last_failed_retry_context)

    def inspect_recovery(self, project_id: int) -> dict | None:
        # Проверяет existing queue_snapshot выбранного проекта и изолирует несовместимый checkpoint до нового запуска.
        self.runtime.ensure_started()
        assert self.runtime.task_manager is not None
        project_folder = Path.cwd() / "data" / "gemini" / "projects" / f"project_{int(project_id or 0)}"
        epub_path = project_folder / "source.epub"
        snapshot_path = project_folder / "queue_snapshot.db"
        if not epub_path.exists() or not snapshot_path.exists():
            return None
        try:
            info = self.runtime.task_manager.inspect_queue_snapshot(str(snapshot_path), str(epub_path))
        except ValueError as exc:
            quarantine = snapshot_path.with_name(f"{snapshot_path.name}.rejected.{uuid.uuid4().hex[:8]}")
            try:
                os.replace(snapshot_path, quarantine)
            except OSError:
                quarantine = None
            return {
                "invalid": True,
                "error": str(exc),
                "quarantine_path": str(quarantine) if quarantine is not None else "",
            }
        if not info or int(info.get("recoverable_count") or 0) <= 0:
            try:
                snapshot_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return {
            **dict(info),
            "snapshot_path": str(snapshot_path),
            "epub_path": str(epub_path),
        }

    def start(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        options: dict,
        glossary_only: bool = False,
        restore_recovery: bool = False,
    ) -> None:
        # Запускает полный Gemini pipeline либо glossary-only строго для явно выбранных source-глав.
        if self.is_running():
            raise RuntimeError("Переводческая сессия уже выполняется")
        self.runtime.ensure_started()
        assert self.runtime.event_bus is not None
        if not self._event_bus_connected:
            self.runtime.event_bus.event_posted.connect(self._on_runtime_event)
            self._event_bus_connected = True
        self._project_id = int(project_id or 0)
        self._project_source_id = int(project_source_id or 0)
        selected_indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        self._selected_chapter_indexes = list(selected_indexes)
        self._last_failed_retry_context = {}
        if self._project_id <= 0 or self._project_source_id <= 0:
            raise ValueError("Некорректный project/source для перевода")
        if not selected_indexes and not (restore_recovery and not glossary_only):
            raise ValueError("Не выбраны главы для Gemini Translator")
        self._options = dict(options or {})
        keys = filter_valid_api_keys(self._options.get("api_keys", []), "gemini")
        if not keys:
            raise ValueError("Добавьте хотя бы один Gemini API key")
        self.runtime.save_api_keys(keys, "gemini")
        self._options["api_keys"] = keys
        self._context = PipelineContext.create(str(self._project_id))
        self._stopping = False
        self._glossary_only = bool(glossary_only)
        self._restore_recovery = bool(restore_recovery and not self._glossary_only)
        self._active_session_id = None
        self._phase = "preparing"
        self.busy.emit(True)
        self.stage_changed.emit("Подготовка EPUB")
        self.progress.emit(2)
        initial_status = "glossary_preparing" if self._glossary_only else "translation_preparing"
        self.project_store.set_state(self._project_id, stage="translator", status=initial_status)
        mode = "glossary-only" if self._glossary_only else "translation-only"
        self._record("started", f"Подготовка выбранных source-глав к Gemini Translator: {mode}", details={"mode": mode})
        worker = TranslationTaskWorker(
            self._prepare_source_epub,
            self._project_id,
            self._project_source_id,
            selected_indexes,
            self._restore_recovery,
        )
        self._prepare_worker = worker
        worker.finished.connect(lambda current=worker: self._on_source_epub_prepared(current))
        worker.start()

    def stop(self) -> None:
        # Передаёт штатный manual_stop активной TranslationEngine session и запрещает переход к следующей фазе.
        if not self.is_running():
            return
        self._stopping = True
        self.stage_changed.emit("Остановка…")
        if self.runtime.event_bus is not None and self.runtime.engine is not None and self.runtime.engine.session_id:
            self.runtime.event_bus.event_posted.emit({
                "event": "manual_stop_requested",
                "source": "FullCycleTranslator",
                "session_id": self.runtime.engine.session_id,
                "data": {},
            })
        elif self._phase not in {"glossary", "chapter_context", "translation"}:
            self._finish_stopped()

    def add_live_api_keys(self, keys: list[str]) -> dict:
        # Догружает keys в активную glossary/translation session без рестарта queue/EPUB и без изменения worker cap.
        if self._phase not in {"translation", "glossary", "chapter_context"} or not self._active_session_id:
            raise RuntimeError("Догрузка API keys доступна только во время активной Gemini-сессии")
        if self.runtime.event_bus is None or self.runtime.engine is None:
            raise RuntimeError("Gemini runtime не запущен")
        clean = filter_valid_api_keys(keys, "gemini")
        if not clean:
            return {"added": 0, "total": len(self._options.get("api_keys") or [])}
        self.runtime.save_api_keys(clean, "gemini")
        current = list(dict.fromkeys(str(key or "").strip() for key in (self._options.get("api_keys") or []) if str(key or "").strip()))
        current_set = set(current)
        new_keys = [key for key in clean if key not in current_set]
        if not new_keys:
            return {"added": 0, "total": len(current)}
        current.extend(new_keys)
        self._options["api_keys"] = current
        workers = max(1, min(int(self._options.get("num_instances") or 1), len(current)))
        self.runtime.event_bus.event_posted.emit({
            "event": "live_session_capacity_update",
            "source": "FullCycleTranslator",
            "session_id": self._active_session_id,
            "data": {
                "api_keys": current,
                "num_instances": workers,
                "provider": "gemini",
            },
        })
        self._record(
            "live_keys_added",
            f"В активную translation session добавлено API keys: {len(new_keys)}",
            details={"added": len(new_keys), "total": len(current), "workers": workers},
        )
        self.log.emit(f"[LIVE-SCALE] Добавлено ключей в активную сессию: {len(new_keys)}; всего: {len(current)}.")
        return {"added": len(new_keys), "total": len(current), "workers": workers}

    def decline_key_replenishment(self) -> None:
        # Сообщает engine, что пользователь не хочет подключать свободный persistent pool и разрешает штатный incomplete finish.
        if not self._active_session_id or self.runtime.event_bus is None:
            return
        self.runtime.event_bus.event_posted.emit({
            "event": "key_replenishment_declined",
            "source": "FullCycleTranslator",
            "session_id": self._active_session_id,
            "data": {},
        })

    def shutdown(self) -> None:
        # Останавливает controller и дожидается adapter workers перед закрытием ProjectStore приложения.
        self._checkpoint_import_timer.stop()
        self.stop()
        for worker in (self._prepare_worker, self._translation_prepare_worker, self._context_prepare_worker, self._context_queue_worker, self._queue_worker, self._recovery_worker, self._import_worker, self._checkpoint_import_worker):
            if worker is not None and worker.isRunning():
                worker.wait(30000)

    def _prepare_source_epub(
        self,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        restore_existing: bool,
    ) -> dict:
        # Строит session-slim EPUB только для выбранных глав, а full-book baseline берёт из lightweight DB metadata.
        project = self.project_store.get_project(project_id)
        source = self.project_store.get_project_source(project_source_id)
        if not project or not source or int(source.get("project_id") or 0) != project_id:
            raise ValueError("Проект или выбранный source не найден")
        selected_indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})

        # Timotxt stores a reversible site-obfuscation layer as Hangul codepoints.
        # Learn only exact-position substitutions proven by the durable cross-project glossary corpus,
        # then persist a derived working-source layer without modifying parser source_text.
        glossary_normalization_report = learn_timotxt_hangul_mapping(
            self.project_store.list_glossary_normalization_corpus()
        )
        persisted_normalization_mapping = self.project_store.list_timotxt_normalization_mapping_evidence()
        merged_normalization = merge_hangul_mappings(
            persisted_normalization_mapping,
            dict(glossary_normalization_report.get('mapping') or {}),
        )
        normalization_mapping = dict(merged_normalization.get('mapping') or {})
        normalization_report = {
            **dict(glossary_normalization_report),
            'mapping': normalization_mapping,
            'mapping_size': len(normalization_mapping),
            'fingerprint': str(merged_normalization.get('fingerprint') or ''),
            'persisted_mapping_size': len(persisted_normalization_mapping),
            'merge_conflicts': dict(merged_normalization.get('conflicts') or {}),
        }
        normalization_indexes = set(selected_indexes)
        # Context preflight may need N-1 even when the user selected a sparse/ranged set.
        for index in selected_indexes:
            if index > 1:
                normalization_indexes.add(index - 1)
        source_normalization = self.project_store.normalize_timotxt_source_chapters(
            project_source_id=project_source_id,
            mapping=normalization_mapping,
            mapping_fingerprint=str(normalization_report.get('fingerprint') or ''),
            chapter_indexes=normalization_indexes,
        )
        source_normalization['corpus_rows'] = int(normalization_report.get('corpus_rows') or 0)
        source_normalization['corrupt_glossary_rows'] = int(normalization_report.get('corrupt_rows') or 0)
        source_normalization['mapping_conflicts'] = len(normalization_report.get('conflicts') or {}) + len(normalization_report.get('merge_conflicts') or {})
        source_normalization['persisted_mapping_size'] = int(normalization_report.get('persisted_mapping_size') or 0)

        selected_chapters: list[dict] = []
        if not restore_existing:
            selected_chapters = self.project_store.list_source_chapters_by_indexes(
                project_source_id,
                selected_indexes,
                require_saved=True,
            )
            actual = {int(item.get("chapter_index") or 0) for item in selected_chapters}
            missing = sorted(set(selected_indexes) - actual)
            if missing:
                sample = ", ".join(str(value) for value in missing[:10])
                raise ValueError(f"Сначала соберите source-текст выбранных глав. Нет глав: {sample}")
            empty = [int(item.get("chapter_index") or 0) for item in selected_chapters if not working_source_text(item).strip()]
            if empty:
                sample = ", ".join(str(value) for value in empty[:10])
                raise ValueError(f"Выбранные source-главы не содержат текста: {sample}")

        book_chapters = self.project_store.list_source_chapter_summaries(
            project_source_id,
            saved_only=True,
        )
        sequence_error = source_sequence_error(book_chapters)
        if sequence_error:
            raise ValueError(sequence_error)
        book_sizes: dict[str, int] = {}
        for item in book_chapters:
            chapter_index = int(item.get("chapter_index") or 0)
            working_len = int(item.get("working_text_len") or 0)
            if chapter_index > 0 and working_len > 0:
                path = f"OEBPS/chapters/chapter_{chapter_index:06d}.xhtml"
                book_sizes[path] = working_len
        if not book_sizes:
            raise ValueError("У источника нет собранных source-глав для перевода")

        project_folder = Path.cwd() / "data" / "gemini" / "projects" / f"project_{project_id}"
        project_folder.mkdir(parents=True, exist_ok=True)
        if source_normalization.get('eligible'):
            audit_path = project_folder / "timotxt_normalization_map.json"
            audit_payload = {
                'schema': 1,
                'method': 'timotxt_glossary_parallel_evidence',
                'mapping': normalization_mapping,
                'mapping_fingerprint': str(normalization_report.get('fingerprint') or ''),
                'mapping_size': len(normalization_mapping),
                'persisted_mapping_size': int(normalization_report.get('persisted_mapping_size') or 0),
                'glossary_corpus_rows': int(normalization_report.get('corpus_rows') or 0),
                'corrupt_glossary_rows': int(normalization_report.get('corrupt_rows') or 0),
                'audit': dict(normalization_report.get('audit') or {}),
                'conflicts': {
                    'glossary': dict(normalization_report.get('conflicts') or {}),
                    'merge': dict(normalization_report.get('merge_conflicts') or {}),
                },
            }
            tmp_path = audit_path.with_suffix('.json.tmp')
            tmp_path.write_text(json.dumps(audit_payload, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
            os.replace(tmp_path, audit_path)
        epub_path = project_folder / "source.epub"
        snapshot_path = project_folder / "queue_snapshot.db"
        cache_hit = False

        if restore_existing:
            try:
                recovery_indexes = list_source_epub_chapter_indexes(epub_path)
                if not recovery_indexes:
                    raise ValueError("Recovery EPUB не содержит translator source-глав")
                recovery_chapters = self.project_store.list_source_chapters_by_indexes(
                    project_source_id,
                    recovery_indexes,
                    require_saved=True,
                )
                actual = {int(item.get("chapter_index") or 0) for item in recovery_chapters}
                missing = sorted(set(recovery_indexes) - actual)
                if missing:
                    sample = ", ".join(str(value) for value in missing[:10])
                    raise ValueError(f"В БД отсутствуют главы recovery EPUB: {sample}")
                bridge = validate_source_epub(epub_path=epub_path, chapters=recovery_chapters)
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                quarantine = snapshot_path.with_name(f"{snapshot_path.name}.rejected.{uuid.uuid4().hex[:8]}")
                try:
                    os.replace(snapshot_path, quarantine)
                except OSError:
                    quarantine = None
                suffix = f" Checkpoint изолирован: {quarantine.name}." if quarantine is not None else ""
                raise ValueError(f"Recovery source больше не совпадает с текущей БД: {exc}.{suffix}") from exc
        else:
            try:
                snapshot_path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                existing_indexes = list_source_epub_chapter_indexes(epub_path)
                if existing_indexes != selected_indexes:
                    raise ValueError("Набор глав session EPUB изменился")
                bridge = validate_source_epub(epub_path=epub_path, chapters=selected_chapters)
                # Content signature остаётся прежней для recovery, но mtime становится marker-ом текущей fresh session.
                os.utime(epub_path, None)
                cache_hit = True
            except (OSError, ValueError, zipfile.BadZipFile):
                bridge = build_source_epub(
                    project_title=str(project.get("title_ru") or f"Project {project_id}"),
                    chapters=selected_chapters,
                    output_path=epub_path,
                )

        mapping = dict(bridge.get("mapping") or {})
        session_paths = list(bridge.get("chapter_paths") or [])
        all_paths = list(book_sizes)
        selected_paths = session_paths
        if not selected_paths and not restore_existing:
            raise ValueError("Выбранные главы не попали в translation EPUB")
        bridge["book_chapter_sizes"] = dict(book_sizes)
        bridge["book_chapter_paths"] = all_paths
        bridge["chapter_paths"] = selected_paths
        bridge["epub_cache_hit"] = bool(cache_hit)
        return {
            "project": project,
            "source": source,
            "chapters": selected_chapters,
            "book_chapters": book_chapters,
            "project_folder": str(project_folder),
            "bridge": bridge,
            "source_normalization": source_normalization,
        }

