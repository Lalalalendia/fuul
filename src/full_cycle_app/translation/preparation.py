from __future__ import annotations

import math
import re
import sqlite3
import zipfile
from pathlib import Path

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter
from full_cycle_app.translation.epub_bridge import source_text_hash, working_source_text
from full_cycle_app.translation.gemini.utils.glossary_tools import TaskPreparer
from full_cycle_app.translation.gemini.utils.language_tools import LanguageDetector
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.gemini.utils.chapter_context import (
    bounded_translation_tail,
    context_conflict_fingerprint,
    context_is_current,
    detect_glossary_context_conflicts,
    glossary_fingerprint,
    make_snapshot,
    normalize_predecessor_dependency,
    sha256_text,
)
from full_cycle_app.translation.gemini.utils.semantic_preflight import (
    build_session_canonical_ledger,
    merge_session_ledger,
)
from full_cycle_app.sources.normalization import (
    learn_timotxt_hangul_mapping,
    normalize_glossary_rows,
)
from full_cycle_app.translation.task_worker import TranslationTaskWorker

class PreparationTranslationControllerMixin:
    def _on_source_epub_prepared(self, worker: TranslationTaskWorker) -> None:
        # Принимает готовый DB→EPUB snapshot и запускает единый semantic preflight либо translation flow.
        if self._phase == "idle":
            return
        if self._prepare_worker is worker:
            self._prepare_worker = None
        if self._stopping:
            self._finish_stopped()
            return
        if worker.error:
            self._fail(str(worker.error))
            return
        result = worker.result if isinstance(worker.result, dict) else None
        if not result:
            self._fail("Подготовка EPUB завершилась без результата")
            return
        self._bridge = dict(result["bridge"])
        source_normalization = dict(result.get("source_normalization") or {})
        if source_normalization.get("eligible"):
            self.log.emit(
                "[SOURCE-NORMALIZE] timotxt | "
                f"mapping={int(source_normalization.get('mapping_size') or 0)} | "
                f"chapters={int(source_normalization.get('chapters') or 0)} | "
                f"changed={int(source_normalization.get('changed') or 0)} | "
                f"raw_hangul={int(source_normalization.get('raw_hangul') or 0)} | "
                f"replaced={int(source_normalization.get('replacements') or 0)} | "
                f"unresolved={int(source_normalization.get('unresolved_hangul') or 0)} | "
                f"mapping_conflicts={int(source_normalization.get('mapping_conflicts') or 0)}"
            )
            if int(source_normalization.get('stale_translations') or 0) > 0:
                self.log.emit(
                    "[SOURCE-NORMALIZE] "
                    f"translation stale={int(source_normalization.get('stale_translations') or 0)} "
                    "because the effective working source changed."
                )
        session_count = len(self._bridge.get("chapter_paths") or [])
        baseline_count = len(self._bridge.get("book_chapter_sizes") or {})
        cache_label = "hit" if self._bridge.get("epub_cache_hit") else "rebuilt"
        self.log.emit(f"[EPUB] session={session_count} | book_baseline={baseline_count} | cache={cache_label}")
        self._project_folder = Path(str(result["project_folder"]))
        self._project_manager = TranslationProjectManager(str(self._project_folder))
        if self.runtime.settings_manager is not None:
            self.runtime.settings_manager.add_to_project_history(
                str(self._bridge.get("epub_path") or ""),
                str(self._project_folder),
            )
        self.progress.emit(8)
        try:
            if self._glossary_only:
                self.stage_changed.emit("Анализ книги: контекст + термины")
                self._start_chapter_context_prepare()
            elif self._restore_recovery:
                self.stage_changed.emit("Восстановление очереди перевода")
                self._start_recovery_restore()
            else:
                if self._chapter_context_enabled():
                    self.stage_changed.emit("Анализ книги: контекст + термины")
                    self._start_chapter_context_prepare()
                else:
                    self.stage_changed.emit("Подготовка задач перевода")
                    self._start_translation_prepare()
        except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
            self._fail(str(exc))

    def _task_sizes_for(self, chapter_paths: list[str]) -> dict[str, int]:
        # Читает exact HTML-размеры заданных bridge-глав одним ZipFile pass для existing TaskPreparer.
        epub_path = str(self._bridge.get("epub_path") or "")
        with zipfile.ZipFile(epub_path, "r") as archive:
            return {path: len(archive.read(path).decode("utf-8", "ignore")) for path in chapter_paths}

    def _task_sizes(self) -> dict[str, int]:
        # Возвращает размеры только exact выбранных глав текущей translation/glossary сессии.
        return self._task_sizes_for(list(self._bridge.get("chapter_paths") or []))

    def _book_task_sizes(self) -> dict[str, int]:
        # Возвращает full-book baseline из lightweight DB metadata, не читая тысячу XHTML entries из session EPUB.
        cached = self._bridge.get("book_chapter_sizes")
        if isinstance(cached, dict) and cached:
            return {str(path): int(size or 0) for path, size in cached.items() if int(size or 0) > 0}
        paths = list(self._bridge.get("book_chapter_paths") or self._bridge.get("chapter_paths") or [])
        return self._task_sizes_for(paths)

    def _base_settings(self) -> dict:
        # Собирает совместимый snapshot ModelSettings/TranslationOptions без изменения translation runtime contracts.
        model_name = str(self._options.get("model") or api_config.default_model_name())
        model_config = dict(api_config.all_models().get(model_name) or {})
        if not model_config:
            raise ValueError(f"Gemini model не найден в api_providers.json: {model_name}")
        keys = list(self._options.get("api_keys") or [])
        workers = max(1, min(int(self._options.get("num_instances") or 1), len(keys)))
        return {
            "provider": "gemini",
            "model": model_name,
            "model_config": model_config,
            "api_keys": keys,
            "file_path": str(self._bridge.get("epub_path") or ""),
            "output_folder": str(self._project_folder or ""),
            "custom_prompt": str(self._options.get("custom_prompt") or api_config.default_prompt()),
            "auto_start": True,
            "num_instances": workers,
            "rpm_limit": max(1, int(self._options.get("rpm_limit") or model_config.get("rpm") or 1)),
            "rpd_limit": max(0, int(self._options.get("rpd_limit") or 0)),
            "max_concurrent_requests": int(self._options.get("max_concurrent_requests") or 0) or None,
            "temperature": float(self._options.get("temperature", 0.5)),
            "thinking_enabled": bool(self._options.get("thinking_enabled", False)),
            "thinking_budget": self._options.get("thinking_budget"),
            "thinking_level": self._options.get("thinking_level") or None,
            "dynamic_glossary": bool(self._options.get("dynamic_glossary", True)),
            "use_jieba": bool(self._options.get("use_jieba", False)),
            "segment_cjk_text": bool(self._options.get("segment_cjk_text", False)),
            "fuzzy_threshold": int(self._options.get("fuzzy_threshold", 100)),
            "use_system_instruction": bool(self._options.get("use_system_instruction", False)),
            "system_instruction": str(self._options.get("system_instruction") or "") or None,
            "force_accept": bool(self._options.get("force_accept", False)),
            "use_prettify": bool(self._options.get("use_prettify", True)),
            "use_warmup": bool(self._options.get("use_warmup", False)),
            "use_batching": bool(self._options.get("use_batching", False)),
            "chunking": bool(self._options.get("chunking", False)),
            "chunk_on_error": bool(self._options.get("chunk_on_error", True)),
            "task_size_limit": max(2500, int(self._options.get("task_size_limit") or 30000)),
            "semantic_audit_enabled": bool(self._options.get("semantic_audit_enabled", False)),
            "chapter_context_enabled": bool(self._options.get("chapter_context_enabled", False)),
        }

    @staticmethod
    def _glossary_signature(rows: object) -> tuple[tuple[str, str, str], ...]:
        clean: list[tuple[str, str, str]] = []
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            original = str(item.get("original") or "").strip()
            if not original:
                continue
            clean.append((original, str(item.get("rus") or item.get("translation") or ""), str(item.get("note") or "")))
        return tuple(sorted(clean, key=lambda row: row[0]))

    def _existing_glossary(self) -> list[dict]:
        # Existing JSON и SQLite — зеркала одного glossary. Старые проекты могли иметь заполнен только один слой.
        # Before syncing, normalize only fully-proven Timotxt-corrupted source keys.
        assert self._project_manager is not None
        file_rows = self._project_manager.load_project_glossary()
        db_rows = self.project_store.list_project_glossary(self._project_id)
        corpus = self.project_store.list_glossary_normalization_corpus()
        normalization = learn_timotxt_hangul_mapping(corpus)
        mapping = dict(normalization.get("mapping") or {})
        mapping_fp = str(normalization.get("fingerprint") or "")

        primary_rows = file_rows or db_rows
        normalized_rows, stats = normalize_glossary_rows(
            primary_rows,
            mapping,
            mapping_fingerprint=mapping_fp,
        )
        glossary = [
            dict(item) for item in normalized_rows
            if isinstance(item, dict) and str(item.get("original") or "").strip()
        ]
        if not glossary:
            return []
        try:
            changed = any(int(stats.get(name) or 0) > 0 for name in ("renamed", "merged"))
            if changed:
                # Persist the normalized mirror first. replace_project_glossary is atomic at DB level.
                self._project_manager.save_project_glossary(glossary)
                self.project_store.replace_project_glossary(self._project_id, glossary)
                self.log.emit(
                    "[GLOSSARY-NORMALIZE] "
                    f"mapping={len(mapping)} | renamed={int(stats.get('renamed') or 0)} | "
                    f"merged={int(stats.get('merged') or 0)} | conflicts={int(stats.get('conflicts') or 0)} | "
                    f"unresolved={int(stats.get('unresolved') or 0)}"
                )
            elif file_rows:
                if self._glossary_signature(db_rows) != self._glossary_signature(glossary):
                    self.project_store.replace_project_glossary(self._project_id, glossary)
                    self.log.emit(f"[GLOSSARY-SYNC] project={self._project_id} | project_glossary.json → SQLite | terms={len(glossary)}")
            elif db_rows:
                self._project_manager.save_project_glossary(glossary)
                self.log.emit(f"[GLOSSARY-SYNC] project={self._project_id} | SQLite → project_glossary.json | terms={len(glossary)}")
            if int(stats.get("conflicts") or 0) > 0:
                self.log.emit(
                    "[GLOSSARY-NORMALIZE WARN] "
                    f"conflicts={int(stats.get('conflicts') or 0)}; conflicting corrupted keys were preserved verbatim."
                )
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            self.log.emit(f"[GLOSSARY-SYNC WARN] project={self._project_id} | {exc}")
        return glossary

    def _start_glossary_session(self) -> None:
        # Создаёт existing parallel glossary discovery queue с теми же settings/context правилами старого GenerationSessionDialog.
        assert self.runtime.task_manager is not None
        assert self.runtime.event_bus is not None
        assert self.runtime.settings_manager is not None
        assert self._project_manager is not None
        sizes = self._task_sizes()
        task_settings = {
            "use_batching": True,
            "chunking": False,
            "chunk_on_error": False,
            "task_size_limit": max(2500, int(self._options.get("task_size_limit") or 30000)),
            "file_path": str(self._bridge.get("epub_path") or ""),
        }
        existing = self._existing_glossary()
        effective_glossary, effective_non_terms = self.runtime.settings_manager.build_effective_glossary_context(
            str(self._project_folder or ""),
            existing,
        )
        reference = [
            {
                "original": original, "rus": str(data.get("rus") or ""), "note": str(data.get("note") or ""),
                "authority": str(data.get("authority") or "required"), "scope": str(data.get("scope") or "project"),
                "provenance": dict(data.get("provenance") or {}) if isinstance(data.get("provenance"), dict) else {},
            }
            for original, data in effective_glossary.items()
            if original and isinstance(data, dict) and data.get("rus")
        ]
        settings = self._base_settings()
        settings.update({
            "dynamic_glossary": False,
            "use_jieba": False,
            "segment_cjk_text": False,
            "initial_glossary_list": [dict(item) for item in existing],
            "reference_glossary_list": reference,
            "effective_non_terms": list(effective_non_terms),
            "glossary_generation_prompt": self._glossary_prompt(),
            "custom_prompt": api_config.default_prompt(),
            "glossary_merge_mode": str(self._options.get("glossary_merge_mode") or "supplement"),
            "send_notes_in_sequence": bool(self._options.get("send_notes_in_sequence", True)),
            "new_terms_limit": self._glossary_new_terms_limit(),
        })
        preparer = TaskPreparer(task_settings, sizes)
        base_tasks = preparer.prepare_tasks(list(self._bridge.get("chapter_paths") or []))
        glossary_tasks = []
        for payload in base_tasks:
            if payload[0] == "epub":
                glossary_tasks.append(("glossary_batch_task", payload[1], (payload[2],), {"phase": "discovery"}))
            elif payload[0] == "epub_batch":
                glossary_tasks.append(("glossary_batch_task", payload[1], payload[2], {"phase": "discovery"}))
        if not glossary_tasks:
            raise RuntimeError("TaskPreparer не создал glossary-задач")
        self.runtime.task_manager.clear_all_queues()
        self.runtime.task_manager.clear_glossary_results()
        if existing:
            self.runtime.task_manager.save_glossary_batch("initial", 0.0, "[]", existing)
        self.runtime.task_manager.set_pending_tasks(glossary_tasks)
        self._phase = "glossary"
        self._active_session_id = None
        self.stage_changed.emit("Глоссарий: discovery → canonization")
        self.project_store.set_state(self._project_id, stage="translator", status="glossary_running")
        self._record(
            "glossary_started",
            f"Запущено glossary tasks: {len(glossary_tasks)}",
            details={
                "tasks": len(glossary_tasks),
                "mode": "parallel",
                "merge_mode": settings["glossary_merge_mode"],
                "local_terms": len(existing),
                "reference_terms": len(reference),
                "effective_non_terms": len(effective_non_terms),
                "new_terms_limit": settings["new_terms_limit"],
                "task_size_limit": task_settings["task_size_limit"],
            },
        )
        self.log.emit(
            "[GLOSSARY CONFIG] "
            f"mode=parallel | merge={settings['glossary_merge_mode']} | local={len(existing)} | "
            f"reference={len(reference)} | non_terms={len(effective_non_terms)} | "
            f"new_terms_limit={settings['new_terms_limit']} | task_size={task_settings['task_size_limit']}"
        )
        self.progress.emit(10)
        self.runtime.event_bus.event_posted.emit({"event": "start_session_requested", "source": "FullCycleTranslator", "data": {"settings": settings}})

    def _glossary_prompt(self) -> str:
        # Берёт явно переданный glossary prompt, затем последний prompt старого SettingsManager и только потом existing default.
        explicit = str(self._options.get("glossary_generation_prompt") or "").strip()
        if explicit:
            return explicit
        if self.runtime.settings_manager is not None:
            saved = str(self.runtime.settings_manager.get_last_glossary_prompt_text() or "").strip()
            if saved:
                return saved
        return api_config.default_glossary_prompt()

    def _glossary_new_terms_limit(self) -> int:
        # Повторяет auto-limit старого GenerationSessionDialog: примерно один новый термин на 500 input tokens.
        current_chars = max(2500, int(self._options.get("task_size_limit") or 30000))
        chars_per_token = api_config.CHARS_PER_ASCII_TOKEN
        epub_path = str(self._bridge.get("epub_path") or "")
        chapter_paths = list(self._bridge.get("chapter_paths") or [])
        if epub_path and chapter_paths:
            try:
                with zipfile.ZipFile(epub_path, "r") as archive:
                    sample = archive.read(chapter_paths[0]).decode("utf-8", "ignore")[:2000]
                if LanguageDetector.is_cjk_text(sample):
                    chars_per_token = 1.5
                elif re.search(r"[а-яА-ЯёЁ]", sample):
                    chars_per_token = api_config.CHARS_PER_CYRILLIC_TOKEN
            except (OSError, KeyError, zipfile.BadZipFile):
                pass
        estimated_tokens = current_chars / max(float(chars_per_token or 1.0), 0.1)
        recommended = int(math.ceil(max(10, int(estimated_tokens / 500)) / 10.0)) * 10
        return max(5, min(recommended, 500))

    def _chapter_context_enabled(self) -> bool:
        # Explicit glossary generation always needs semantic preflight; translation keeps the A/B feature flag.
        return bool(self._glossary_only or self._options.get('chapter_context_enabled', False))

    def _rebase_chapter_contexts_to_glossary_hash(self, chapter_paths: list[str], glossary_hash: str) -> dict[str, dict]:
        # Re-fingerprints already extracted semantic snapshots after project-glossary promotion without another model call.
        assert self._project_manager is not None
        normalized_paths = [str(path or '').replace('\\', '/') for path in chapter_paths if str(path or '').strip()]
        if not normalized_paths:
            return {}
        dependencies, _ = self._chapter_context_dependencies(normalized_paths)
        source_hashes = self._chapter_context_source_hashes(normalized_paths)
        snapshots = self._project_manager.load_chapter_contexts(normalized_paths)
        rebased: dict[str, dict] = {}
        for chapter_path in normalized_paths:
            snapshot = snapshots.get(chapter_path)
            source_hash = str(source_hashes.get(chapter_path) or '')
            if not isinstance(snapshot, dict) or not source_hash:
                raise RuntimeError(f'Не удалось rebase semantic snapshot: {chapter_path}')
            predecessor = dependencies.get(chapter_path)
            # The just-finished preflight was validated before promotion; only glossary authority changed.
            rebased_snapshot = make_snapshot(
                chapter_path=chapter_path,
                source_hash=source_hash,
                glossary_hash=str(glossary_hash or ''),
                context=snapshot,
                predecessor=predecessor,
                semantic_terms=snapshot.get('semantic_terms') or [],
            )
            self._project_manager.save_chapter_context(chapter_path, rebased_snapshot)
            rebased[chapter_path] = rebased_snapshot
        return rebased

    @staticmethod
    def _chapter_index_from_path(chapter_path: str) -> int:
        normalized = str(chapter_path or '').replace('\\', '/')
        match = re.search(r'(?:^|/)chapter_(\d{6})\.xhtml$', normalized)
        return int(match.group(1)) if match else 0

    def _chapter_context_source_hashes(self, chapter_paths: list[str]) -> dict[str, str]:
        # Context snapshots fingerprint the exact XHTML presented to the context extractor.
        epub_path = str(self._bridge.get('epub_path') or '')
        result: dict[str, str] = {}
        if not epub_path or not chapter_paths:
            return result
        with zipfile.ZipFile(epub_path, 'r') as archive:
            for raw_path in chapter_paths:
                chapter_path = str(raw_path or '').replace('\\', '/')
                raw_html = archive.read(raw_path).decode('utf-8', 'ignore')
                result[chapter_path] = prepare_source_chapter(raw_html, original_path=chapter_path).source_hash
        return result

    def _chapter_context_dependencies(self, chapter_paths: list[str]) -> tuple[dict[str, dict], dict[str, str]]:
        # Resolve N-1 from full-book order, never from the selected or cache-miss subset.
        selected = [str(path or '').replace('\\', '/') for path in chapter_paths if str(path or '').strip()]
        book_paths = [
            str(path or '').replace('\\', '/')
            for path in (self._bridge.get('book_chapter_paths') or self._bridge.get('chapter_paths') or [])
            if str(path or '').strip()
        ]
        positions = {path: index for index, path in enumerate(book_paths)}
        predecessor_path_by_chapter: dict[str, str] = {}
        predecessor_indexes: set[int] = set()
        for chapter_path in selected:
            position = positions.get(chapter_path)
            predecessor_path = book_paths[position - 1] if position is not None and position > 0 else ''
            predecessor_path_by_chapter[chapter_path] = predecessor_path
            predecessor_index = self._chapter_index_from_path(predecessor_path)
            if predecessor_index > 0:
                predecessor_indexes.add(predecessor_index)

        rows_by_index: dict[int, dict] = {}
        source_id = int(getattr(self, '_project_source_id', 0) or 0)
        project_store = getattr(self, 'project_store', None)
        if source_id > 0 and project_store is not None and predecessor_indexes:
            rows = project_store.list_source_chapters_by_indexes(
                source_id, sorted(predecessor_indexes), require_saved=True
            )
            rows_by_index = {int(row.get('chapter_index') or 0): row for row in rows}

        dependencies: dict[str, dict] = {}
        predecessor_sources: dict[str, str] = {}
        for chapter_path in selected:
            predecessor_path = predecessor_path_by_chapter.get(chapter_path, '')
            predecessor_index = self._chapter_index_from_path(predecessor_path)
            row = rows_by_index.get(predecessor_index)
            if not predecessor_path or not row:
                dependencies[chapter_path] = normalize_predecessor_dependency(None)
                predecessor_sources[chapter_path] = ''
                continue

            source_text = working_source_text(row)
            predecessor_source_hash = source_text_hash(source_text)
            translation_tail = ''
            translation_status = str(row.get('translation_status') or '').strip().lower()
            translation_source_hash = str(row.get('translation_source_hash') or '').strip().lower()
            if (
                translation_status in {'translated', 'edited'}
                and int(row.get('translated_text_len') or 0) > 0
                and translation_source_hash
                and translation_source_hash == predecessor_source_hash.lower()
            ):
                translation_tail = bounded_translation_tail(str(row.get('translated_text') or ''))

            dependencies[chapter_path] = normalize_predecessor_dependency({
                'chapter_path': predecessor_path,
                'source_hash': predecessor_source_hash,
                'translation_tail_hash': sha256_text(translation_tail) if translation_tail else '',
                'translation_tail': translation_tail,
            })
            predecessor_sources[chapter_path] = source_text
        return dependencies, predecessor_sources

    def _translation_settings(self) -> dict:
        # Собирает existing session settings с project-global glossary context без перестройки очереди.
        assert self.runtime.settings_manager is not None
        assert self._project_manager is not None
        settings = self._base_settings()
        glossary = self._existing_glossary()
        full_glossary_data, effective_non_terms = self.runtime.settings_manager.build_effective_glossary_context(
            str(self._project_folder), glossary
        )
        context_enabled = self._chapter_context_enabled()
        context_glossary_hash = glossary_fingerprint(full_glossary_data)
        chapter_context_data = {}
        selected_context_paths = [str(path).replace('\\', '/') for path in (self._bridge.get('chapter_paths') or [])]
        if context_enabled:
            context_dependencies, _predecessor_sources = self._chapter_context_dependencies(selected_context_paths)
            context_source_hashes = self._chapter_context_source_hashes(selected_context_paths)
            for chapter_path, snapshot in self._project_manager.load_chapter_contexts(selected_context_paths).items():
                current_source_hash = str(context_source_hashes.get(chapter_path) or '')
                if current_source_hash and context_is_current(
                    snapshot,
                    source_hash=current_source_hash,
                    glossary_hash=context_glossary_hash,
                    predecessor=context_dependencies.get(chapter_path),
                ):
                    chapter_context_data[chapter_path] = snapshot
        if context_enabled and (self._phase == 'chapter_context' or self._restore_recovery):
            missing_contexts = [path for path in selected_context_paths if path not in chapter_context_data]
            if missing_contexts:
                sample = ', '.join(missing_contexts[:5])
                raise RuntimeError(
                    f'ChapterContext snapshot отсутствует или несовместим для {len(missing_contexts)} глав: {sample}. ' +
                    'Для обычного запуска выполните свежий context pre-pass; recovery не меняет context semantics молча.'
                )
        context_set_fingerprint = sha256_text('|'.join(
            str(chapter_context_data[path].get('context_fingerprint') or '')
            for path in sorted(chapter_context_data)
        )) if chapter_context_data else ''
        semantic_session_ledger = {}
        semantic_session_ledger_fingerprint = ''
        if context_enabled and chapter_context_data:
            self.log.emit(
                f"[CHAPTER-CONTEXT] loaded={len(chapter_context_data)}/{len(selected_context_paths)} "
                f"fingerprint={context_set_fingerprint[:12]}"
            )
        if context_enabled and chapter_context_data and (self._phase == 'chapter_context' or self._restore_recovery):
            conflict_count = 0
            conflict_chapters = 0
            for chapter_path, snapshot in chapter_context_data.items():
                conflicts = detect_glossary_context_conflicts(
                    snapshot,
                    full_glossary_data,
                    chapter_path=chapter_path,
                )
                self._project_manager.save_chapter_context_conflicts(
                    chapter_path,
                    context_fingerprint=str(snapshot.get('context_fingerprint') or ''),
                    glossary_fingerprint=context_glossary_hash,
                    conflict_fingerprint=context_conflict_fingerprint(conflicts),
                    conflicts=conflicts,
                )
                if conflicts:
                    conflict_chapters += 1
                    conflict_count += len(conflicts)
            if conflict_count:
                self.log.emit(
                    f"[CHAPTER-CONTEXT-CONFLICT] unresolved={conflict_count} across={conflict_chapters} chapter(s); "
                    "glossary unchanged; source remains local authority for conflicted metadata."
                )
        if context_enabled and chapter_context_data and (self._phase == 'chapter_context' or self._restore_recovery):
            semantic_session_ledger = build_session_canonical_ledger(
                chapter_context_data,
                full_glossary_data,
                chapter_paths=selected_context_paths,
            )
            semantic_session_ledger_fingerprint = str(semantic_session_ledger.get('ledger_fingerprint') or '')
            self._project_manager.save_semantic_session_ledger(semantic_session_ledger)
            session_bindings = semantic_session_ledger.get('bindings') if isinstance(semantic_session_ledger, dict) else {}
            conflict_terms = semantic_session_ledger.get('conflicts') if isinstance(semantic_session_ledger, dict) else []
            suspicious = semantic_session_ledger.get('suspicious_observations') if isinstance(semantic_session_ledger, dict) else []
            full_glossary_data = merge_session_ledger(full_glossary_data, semantic_session_ledger)
            self.log.emit(
                f"[SEMANTIC-PREFLIGHT] ledger={len(session_bindings or {})} | "
                f"conflicts={len(conflict_terms or [])} | suspicious_source={len(suspicious or [])} | "
                f"fingerprint={semantic_session_ledger_fingerprint[:12]}"
            )

        settings.update({
            "project_manager": self._project_manager,
            "full_glossary_data": full_glossary_data,
            "effective_non_terms": effective_non_terms,
            "glossary_source": "project_global_union+semantic_session" if semantic_session_ledger.get("bindings") else "project_global_union",
            "glossary_empty_confirmed": not bool(full_glossary_data),
            "chapter_context_enabled": context_enabled,
            "chapter_context_data": chapter_context_data,
            "chapter_context_glossary_fingerprint": context_glossary_hash,
            "chapter_context_fingerprint": context_set_fingerprint,
            "semantic_session_ledger": semantic_session_ledger,
            "semantic_session_ledger_fingerprint": semantic_session_ledger_fingerprint,
        })
        return settings

