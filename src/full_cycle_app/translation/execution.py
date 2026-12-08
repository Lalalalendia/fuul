from __future__ import annotations

import json
import re
from pathlib import Path

from bs4 import BeautifulSoup

from full_cycle_app.common.performance import performance_profiler
from full_cycle_app.quality import QcService
from full_cycle_app.translation.epub_bridge import working_source_text
from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.core.translation_text_salvage import sanitize_rendered_html_text_nodes
from full_cycle_app.translation.gemini.utils.chapter_context import glossary_fingerprint
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.gemini.utils.semantic_preflight import (
    build_session_canonical_ledger,
    promote_session_ledger_to_project_glossary,
)
from full_cycle_app.translation.task_worker import TranslationTaskWorker

class TranslationTranslationControllerMixin:
    def _prune_terminal_recovery_checkpoint(self) -> None:
        # Удаляет existing checkpoint только когда в нём больше нет pending/in_progress/held задач.
        if self.runtime.task_manager is None or self._project_folder is None:
            return
        epub_path, snapshot_path = self._recovery_paths()
        if not snapshot_path.exists():
            return
        try:
            info = self.runtime.task_manager.inspect_queue_snapshot(str(snapshot_path), str(epub_path))
        except ValueError:
            return
        if info and int(info.get("recoverable_count") or 0) == 0:
            try:
                snapshot_path.unlink()
            except OSError:
                pass

    def _persist_glossary_result(self) -> None:
        # Сохраняет terminal glossary и добавляет в generation map только главы реально завершённого existing glossary pipeline.
        assert self.runtime.task_manager is not None
        assert self._project_manager is not None
        glossary = self.runtime.task_manager.fetch_and_clean_glossary(
            mode=str(self._options.get("glossary_merge_mode") or "supplement"),
            return_raw=True,
        )
        self._project_manager.save_project_glossary(glossary)
        processed_paths = self._processed_glossary_chapters_from_runtime()
        generated = self._project_manager.load_glossary_generation_map()
        generated.update(processed_paths)
        self._project_manager.save_glossary_generation_map(generated)
        processed_indexes: set[int] = set()
        for internal_path in processed_paths:
            match = re.search(r"chapter_(\d+)\.xhtml$", str(internal_path or "").replace("\\", "/"))
            if match:
                processed_indexes.add(int(match.group(1)))
        if processed_indexes:
            self.project_store.mark_glossary_chapters_processed(
                self._project_id,
                self._project_source_id,
                processed_indexes,
            )
        count = self.project_store.replace_project_glossary(self._project_id, glossary)
        self.glossary_updated.emit(count)
        self.log.emit(
            f"[GLOSSARY] project={self._project_id} | terms={count} | covered_chapters={len(processed_indexes)}"
        )
        self._record(
            "glossary_saved",
            f"Глоссарий сохранён: {count} терминов",
            details={"terms": count, "covered_chapters": sorted(processed_indexes)},
        )

    def _persist_semantic_preflight_glossary(self) -> None:
        # Promotes the already-extracted session canon and keeps the just-built chapter memory cache reusable.
        assert self._project_manager is not None
        assert self.runtime.settings_manager is not None
        selected_paths = [
            str(path or '').replace('\\', '/')
            for path in (self._bridge.get('chapter_paths') or [])
            if str(path or '').strip()
        ]
        if not selected_paths:
            raise RuntimeError('Semantic glossary promotion: выбранные главы отсутствуют')

        # _translation_settings validates that every selected snapshot is current against
        # source/predecessor + the pre-promotion glossary, then derives one deterministic ledger.
        settings = self._translation_settings()
        snapshots = dict(settings.get('chapter_context_data') or {})
        missing = [path for path in selected_paths if path not in snapshots]
        if missing:
            raise RuntimeError(
                f'Semantic glossary promotion: нет current snapshot для {len(missing)} глав: ' + ', '.join(missing[:5])
            )
        ledger = dict(settings.get('semantic_session_ledger') or {})
        existing = self._existing_glossary()
        promoted_glossary, stats = promote_session_ledger_to_project_glossary(
            existing,
            ledger,
            new_terms_limit=self._glossary_new_terms_limit(),
        )

        # Durable project authority first. SQLite is a compact mirror; JSON retains
        # authority/provenance so a later session does not downgrade the promoted rows.
        self._project_manager.save_project_glossary(promoted_glossary)
        count = self.project_store.replace_project_glossary(self._project_id, promoted_glossary)

        # Promotion changes the effective glossary fingerprint. Rebase the exact same
        # source-derived snapshots to the new authority state instead of paying for a
        # second semantic LLM pass during translation.
        full_glossary_after, _effective_non_terms = self.runtime.settings_manager.build_effective_glossary_context(
            str(self._project_folder or ''),
            promoted_glossary,
        )
        new_glossary_hash = glossary_fingerprint(full_glossary_after)
        rebased = self._rebase_chapter_contexts_to_glossary_hash(selected_paths, new_glossary_hash)
        refreshed_ledger = build_session_canonical_ledger(
            rebased,
            full_glossary_after,
            chapter_paths=selected_paths,
        )
        self._project_manager.save_semantic_session_ledger(refreshed_ledger)

        generated = self._project_manager.load_glossary_generation_map()
        generated.update(selected_paths)
        self._project_manager.save_glossary_generation_map(generated)
        processed_indexes: set[int] = set()
        for internal_path in selected_paths:
            match = re.search(r"chapter_(\d+)\.xhtml$", internal_path)
            if match:
                processed_indexes.add(int(match.group(1)))
        if processed_indexes:
            self.project_store.mark_glossary_chapters_processed(
                self._project_id,
                self._project_source_id,
                processed_indexes,
            )

        self.glossary_updated.emit(count)
        remaining_session = len((refreshed_ledger.get('bindings') or {})) if isinstance(refreshed_ledger, dict) else 0
        self.log.emit(
            '[SEMANTIC-GLOSSARY] '
            f"promoted={int(stats.get('promoted') or 0)} | total={count} | "
            f"skipped_existing={int(stats.get('skipped_existing') or 0)} | "
            f"withheld_session={int(stats.get('withheld_session') or 0)} | "
            f"truncated={int(stats.get('truncated') or 0)} | session_remaining={remaining_session} | "
            f"rebased_context={len(rebased)} | covered_chapters={len(processed_indexes)}"
        )
        self._record(
            'semantic_glossary_saved',
            f"Semantic glossary сохранён: {count} терминов; повышено {int(stats.get('promoted') or 0)}",
            details={
                'terms': count,
                'promoted': int(stats.get('promoted') or 0),
                'skipped_existing': int(stats.get('skipped_existing') or 0),
                'withheld_session': int(stats.get('withheld_session') or 0),
                'truncated': int(stats.get('truncated') or 0),
                'session_remaining': remaining_session,
                'rebased_contexts': len(rebased),
                'covered_chapters': sorted(processed_indexes),
            },
        )

    def _processed_glossary_chapters_from_runtime(self) -> set[str]:
        # Повторяет existing _get_all_processed_chapters для global-parallel flow и не помечает главы при failed/incomplete фазах.
        if self.runtime.task_manager is None:
            return set()
        processed: set[str] = set()
        with self.runtime.task_manager._get_read_only_conn() as conn:
            rows = conn.execute("SELECT chapters_json FROM glossary_results").fetchall()
            for row in rows:
                raw = row["chapters_json"]
                if not raw or raw == "[]":
                    continue
                try:
                    values = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                processed.update(str(value) for value in values if str(value or ""))
            phase_rows = conn.execute("SELECT payload, status FROM tasks").fetchall()
        discovery_chapters: set[str] = set()
        global_pipeline_seen = False
        global_pipeline_complete = True
        for row in phase_rows:
            try:
                payload = json.loads(row["payload"])
            except (json.JSONDecodeError, TypeError):
                global_pipeline_complete = False
                continue
            metadata = payload[3] if len(payload) > 3 and isinstance(payload[3], dict) else {}
            phase = metadata.get("phase") if payload and payload[0] == "glossary_batch_task" else None
            if phase not in {"discovery", "canonization"}:
                continue
            global_pipeline_seen = True
            if row["status"] != "completed":
                global_pipeline_complete = False
            if phase == "discovery" and len(payload) > 2:
                discovery_chapters.update(str(value) for value in payload[2] if str(value or ""))
        if global_pipeline_seen and global_pipeline_complete:
            processed.update(discovery_chapters)
        return processed

    def _finish_glossary_only(self) -> None:
        # Завершает glossary-only pipeline сразу после durable existing/SQLite save, не создавая translation tasks.
        count = len(self._existing_glossary())
        self.project_store.set_state(self._project_id, stage="translator", status="glossary_ready")
        self.progress.emit(100)
        self.stage_changed.emit("Глоссарий готов")
        self._record("glossary_only_finished", f"Глоссарий готов: {count} терминов", details={"terms": count})
        self.log.emit(f"[GLOSSARY] Готово | terms={count}")
        payload = {"glossary_only": True, "glossary_count": count}
        self._reset_runtime_state()
        self.busy.emit(False)
        self.finished.emit(payload)

    @staticmethod
    def _chapter_path_from_task_event(data: dict) -> str:
        # Извлекает original EPUB chapter path только из terminal parent-задачи; chunk assembly приходит отдельным событием.
        task_info = data.get("task_info") if isinstance(data, dict) else None
        if not (isinstance(task_info, (list, tuple)) and len(task_info) == 2):
            return ""
        payload = task_info[1]
        if not (isinstance(payload, (list, tuple)) and payload):
            return ""
        if str(payload[0]) != "epub" or len(payload) < 3:
            return ""
        return str(payload[2] or "").replace("\\", "/")

    def _queue_translation_checkpoint_import(self, chapter_paths: list[str]) -> None:
        # Coalesce bursts of terminal chapter events so checkpoint import does not rescan project state per chapter.
        if self._phase != "translation" or self._project_manager is None or self._project_folder is None:
            return
        allowed = set(self._bridge.get("chapter_paths") or [])
        for value in chapter_paths:
            path = str(value or "").replace("\\", "/")
            if path and path in allowed:
                self._checkpoint_import_paths.add(path)
        if not self._checkpoint_import_paths:
            return
        if self._checkpoint_import_worker is not None and self._checkpoint_import_worker.isRunning():
            return
        # A short debounce usually collapses several simultaneously finishing Gemini workers into one DB checkpoint.
        self._checkpoint_import_timer.start()

    def _flush_translation_checkpoint_import(self) -> None:
        if self._phase == "idle" or not self._checkpoint_import_paths:
            return
        if self._checkpoint_import_worker is not None and self._checkpoint_import_worker.isRunning():
            return
        paths = sorted(self._checkpoint_import_paths)
        self._checkpoint_import_paths.difference_update(paths)
        worker = TranslationTaskWorker(
            self._collect_translation_results, paths, False, True, True, False
        )
        self._checkpoint_import_worker = worker
        worker.finished.connect(lambda current=worker: self._on_checkpoint_results_collected(current))
        worker.start()

    def _on_checkpoint_results_collected(self, worker: TranslationTaskWorker) -> None:
        # Коммитит только уже материализованные главы; missing здесь не является ошибкой, т.к. debt/assembly мог быть ещё активен.
        if self._checkpoint_import_worker is worker:
            self._checkpoint_import_worker = None
        if self._phase == "idle":
            return
        if worker.error:
            self.log.emit(f"[TRANSLATOR-CHECKPOINT WARN] {str(worker.error).splitlines()[-1] if str(worker.error).splitlines() else worker.error}")
        else:
            result = worker.result if isinstance(worker.result, dict) else {}
            translations = list(result.get("translations") or [])
            qc_by_chapter_index = dict(result.get("qc_by_chapter_index") or {})
            if translations:
                saved = self.project_store.save_chapter_translations(
                    project_source_id=self._project_source_id,
                    translations=translations,
                )
                qc_saved = self.project_store.save_translation_qc_batch(
                    project_source_id=self._project_source_id,
                    qc_by_chapter_index=qc_by_chapter_index,
                ) if qc_by_chapter_index else 0
                if saved or qc_saved:
                    chapter_indexes = [int(item.get("chapter_index") or 0) for item in translations if int(item.get("chapter_index") or 0) > 0]
                    self.log.emit(f"[TRANSLATOR-CHECKPOINT] durable chapters={saved} | qc={qc_saved}")
                    self.translations_checkpointed.emit({
                        "project_id": self._project_id,
                        "project_source_id": self._project_source_id,
                        "chapter_indexes": chapter_indexes,
                        "saved": saved,
                    })
        if self._terminal_import_pending:
            self._terminal_import_pending = False
            self._checkpoint_import_paths.clear()
            self._start_result_import()
        elif self._checkpoint_import_paths:
            self._checkpoint_import_timer.start()

    def _start_result_import(self) -> None:
        # Final full import is serialized with any active incremental checkpoint and subsumes its pending debounce batch.
        self._checkpoint_import_timer.stop()
        if self._checkpoint_import_worker is not None and self._checkpoint_import_worker.isRunning():
            self._terminal_import_pending = True
            return
        self._checkpoint_import_paths.clear()
        worker = TranslationTaskWorker(self._collect_translation_results)
        self._import_worker = worker
        worker.finished.connect(lambda current=worker: self._on_results_collected(current))
        worker.start()

    def _collect_translation_results(
        self,
        chapter_paths: list[str] | None = None,
        include_missing: bool = True,
        require_fresh_after_epub: bool = True,
        skip_existing_durable: bool = False,
        refresh_project_map: bool = True,
    ) -> dict:
        # Читает registered translation files; может работать как terminal full import либо как incremental durable checkpoint.
        assert self._project_manager is not None
        assert self._project_folder is not None
        return self._collect_translation_results_for_context(
            project_source_id=self._project_source_id,
            project_folder=self._project_folder,
            bridge=self._bridge,
            project_manager=self._project_manager,
            chapter_paths=chapter_paths,
            include_missing=include_missing,
            require_fresh_after_epub=require_fresh_after_epub,
            skip_existing_durable=skip_existing_durable,
            refresh_project_map=refresh_project_map,
        )

    def _collect_translation_results_for_context(
        self,
        *,
        project_source_id: int,
        project_folder: Path,
        bridge: dict,
        project_manager: TranslationProjectManager,
        chapter_paths: list[str] | None,
        include_missing: bool,
        require_fresh_after_epub: bool,
        skip_existing_durable: bool,
        refresh_project_map: bool = True,
    ) -> dict:
        selected_count = len(chapter_paths or bridge.get("chapter_paths") or [])
        with performance_profiler.span(
            "translation.checkpoint",
            "collect_results",
            project_id=int(getattr(self, "_project_id", 0) or 0),
            units=selected_count,
            details={
                "chapters": selected_count,
                "refresh_project_map": bool(refresh_project_map),
                "include_missing": bool(include_missing),
            },
        ):
            return self._collect_translation_results_for_context_impl(
                project_source_id=project_source_id,
                project_folder=project_folder,
                bridge=bridge,
                project_manager=project_manager,
                chapter_paths=chapter_paths,
                include_missing=include_missing,
                require_fresh_after_epub=require_fresh_after_epub,
                skip_existing_durable=skip_existing_durable,
                refresh_project_map=refresh_project_map,
            )

    def _collect_translation_results_for_context_impl(
        self,
        *,
        project_source_id: int,
        project_folder: Path,
        bridge: dict,
        project_manager: TranslationProjectManager,
        chapter_paths: list[str] | None,
        include_missing: bool,
        require_fresh_after_epub: bool,
        skip_existing_durable: bool,
        refresh_project_map: bool = True,
    ) -> dict:
        # Единый importer для live checkpoint, terminal import и crash reconciliation.
        # Live translation shares this exact ProjectManager with existing workers, so its in-memory map is already current.
        if refresh_project_map:
            project_manager.reload_data_from_disk()
        # Crash-recovery может запускаться при открытии карточки до initialize_configs().
        # Поэтому не предполагаем наличие конкретного provider id (например, "gemini").
        providers = api_config.api_providers() or {}
        preferred_suffix = ""
        gemini_provider = providers.get("gemini") if isinstance(providers, dict) else None
        if isinstance(gemini_provider, dict):
            preferred_suffix = str(gemini_provider.get("file_suffix") or "").strip()
        full_map = project_manager.get_full_map()
        mapping = dict(bridge.get("mapping") or {})
        selected_paths = [str(path).replace("\\", "/") for path in (chapter_paths or bridge.get("chapter_paths") or [])]
        selected_paths = [path for path in selected_paths if path in mapping]
        chapter_indexes = [
            int((mapping.get(path) or {}).get("chapter_index") or 0)
            for path in selected_paths
            if int((mapping.get(path) or {}).get("chapter_index") or 0) > 0
        ]
        quality_snapshot = project_manager.quality_store.build_quality_report_snapshot(original_paths=selected_paths)
        quality_by_path = {
            str(item.get("original_path") or "").replace("\\", "/"): dict(item)
            for item in quality_snapshot.get("chapters", [])
            if isinstance(item, dict) and item.get("original_path")
        }
        current_rows = self.project_store.list_source_chapters_by_indexes(
            project_source_id, chapter_indexes, require_saved=False,
        )
        current_by_index = {int(row.get("chapter_index") or 0): row for row in current_rows}
        translations = []
        qc_by_chapter_index: dict[int, dict] = {}
        missing = []
        skipped_edited = []
        local_salvage_chapters = []
        qc_service = QcService()
        source_epub = Path(str(bridge.get("epub_path") or ""))
        epub_mtime = source_epub.stat().st_mtime_ns if require_fresh_after_epub and source_epub.exists() else 0
        for internal_path in selected_paths:
            bridge_item = dict(mapping.get(internal_path) or {})
            chapter_index = int(bridge_item.get("chapter_index") or 0)
            current = current_by_index.get(chapter_index) or {}
            if str(current.get("translation_edited_at") or "").strip():
                skipped_edited.append(chapter_index)
                continue
            if (
                skip_existing_durable
                and str(current.get("translation_status") or "") in {"translated", "edited"}
                and int(current.get("translated_text_len") or 0) > 0
                and str(current.get("translation_source_hash") or "") == str(bridge_item.get("source_hash") or "")
            ):
                # Старые версии могли сохранить model-owned < p > / < h1 > как literal text.
                # Чиним только text nodes детерминированно; реальный source-owned DOM не трогаем.
                existing_html = str(current.get("translated_html") or "")
                repaired_html, salvage_stats = sanitize_rendered_html_text_nodes(
                    existing_html,
                    working_source_text(current),
                )
                if salvage_stats.get("changed"):
                    repaired_soup = BeautifulSoup(repaired_html, "html.parser")
                    repaired_body = repaired_soup.body or repaired_soup
                    repaired_text = repaired_body.get_text(separator="\n", strip=True)
                    if repaired_text.strip():
                        quality_raw = current.get("translation_quality_json")
                        if isinstance(quality_raw, dict):
                            current_quality = dict(quality_raw)
                        else:
                            try:
                                current_quality = json.loads(str(quality_raw or "{}"))
                            except (TypeError, ValueError, json.JSONDecodeError):
                                current_quality = {}
                        translations.append({
                            "chapter_index": chapter_index,
                            "translated_html": repaired_html,
                            "translated_text": repaired_text,
                            "translation_status": str(current.get("translation_status") or "translated"),
                            "translation_error": str(current.get("translation_error") or ""),
                            "translation_source_hash": str(current.get("translation_source_hash") or bridge_item.get("source_hash") or ""),
                            "translation_quality_status": str(current.get("translation_quality_status") or ""),
                            "translation_quality": current_quality if isinstance(current_quality, dict) else {},
                            "translation_revision_id": int(current.get("translation_revision_id") or 0),
                        })
                        qc_by_chapter_index[chapter_index] = qc_service.run_chapter_checks({
                            "id": chapter_index,
                            "chapter_no": chapter_index,
                            "title": str(bridge_item.get("chapter_title") or current.get("chapter_title") or f"Глава {chapter_index}"),
                            "body": repaired_text,
                        })
                        local_salvage_chapters.append(chapter_index)
                continue
            versions = dict(full_map.get(internal_path) or {})
            candidates: list[tuple[int, int, str, Path]] = []
            for suffix, relative in versions.items():
                suffix_text = str(suffix or "").strip()
                relative_text = str(relative or "").strip()
                if not relative_text:
                    continue
                suffix_lower = suffix_text.lower()
                # validated/dry-run не являются основным результатом перевода для project DB.
                if "validated" in suffix_lower or "dry_run" in suffix_lower:
                    continue
                full_candidate = project_folder / relative_text
                try:
                    candidate_mtime = full_candidate.stat().st_mtime_ns
                except OSError:
                    continue
                if epub_mtime and candidate_mtime < epub_mtime:
                    continue
                priority = 0
                if preferred_suffix and suffix_text == preferred_suffix:
                    priority += 100
                if "translated" in suffix_lower:
                    priority += 20
                if suffix_lower.endswith(".html"):
                    priority += 5
                candidates.append((priority, candidate_mtime, relative_text, full_candidate))
            if not candidates:
                if include_missing:
                    missing.append(chapter_index)
                continue
            # При нескольких provider-версиях берем наиболее подходящую, а при равенстве — свежую.
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            _priority, _mtime, relative_path, full_path = candidates[0]
            translated_html = full_path.read_text(encoding="utf-8")
            translated_html, salvage_stats = sanitize_rendered_html_text_nodes(
                translated_html,
                working_source_text(current),
            )
            if salvage_stats.get("changed"):
                local_salvage_chapters.append(chapter_index)
            soup = BeautifulSoup(translated_html, "html.parser")
            body = soup.body or soup
            translated_text = body.get_text(separator="\n", strip=True)
            if not translated_text.strip():
                if include_missing:
                    missing.append(chapter_index)
                continue
            quality = dict(quality_by_path.get(str(internal_path).replace("\\", "/")) or {})
            translations.append({
                "chapter_index": chapter_index,
                "translated_html": translated_html,
                "translated_text": translated_text,
                "translation_status": "translated",
                "translation_error": "",
                "translation_source_hash": str(bridge_item.get("source_hash") or ""),
                "translation_quality_status": str(quality.get("quality_status") or ""),
                "translation_quality": quality,
                "translation_revision_id": int(quality.get("revision_id") or 0),
            })
            qc_by_chapter_index[chapter_index] = qc_service.run_chapter_checks({
                "id": chapter_index,
                "chapter_no": chapter_index,
                "title": str(bridge_item.get("chapter_title") or current.get("chapter_title") or f"Глава {chapter_index}"),
                "body": translated_text,
            })
        if local_salvage_chapters:
            sample = ", ".join(str(value) for value in sorted(set(local_salvage_chapters))[:12])
            suffix = "…" if len(set(local_salvage_chapters)) > 12 else ""
            self.log.emit(
                f"[LOCAL-SALVAGE] HTML/Markdown dust исправлен без API: главы {sample}{suffix}"
            )
        return {
            "translations": translations,
            "qc_by_chapter_index": qc_by_chapter_index,
            "missing": [value for value in missing if value > 0],
            "skipped_edited": [value for value in skipped_edited if value > 0],
            "local_salvage_chapters": sorted(set(local_salvage_chapters)),
        }

