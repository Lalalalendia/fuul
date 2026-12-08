# -*- coding: utf-8 -*-
import os
import sqlite3
import zipfile
from .base_processor import BaseTaskProcessor
from .epub_chunk_processor import EpubChunkProcessor
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.utils.atomic_io import atomic_write_text
from full_cycle_app.translation.gemini.utils.text import process_body_tag, is_content_effectively_empty
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_source_boilerplate
from full_cycle_app.translation.gemini.utils.semantic_auditor import persist_semantic_audit, run_semantic_audit_if_enabled
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk, prepare_source_from_store
class EpubSingleFileProcessor(BaseTaskProcessor):
    async def execute(self, task_info, use_stream=True):
        # Переводит EPUB-главу через единый completeness authority без proactive split нормального первого запроса.
        task_id, task_payload = task_info
        try:
            epub_path = task_payload[1]
            internal_chapter_path = task_payload[2]
        except IndexError:
            raise ValueError(f"Некорректный формат задачи epub: {task_payload}")
        recovery_metadata = task_payload[3] if len(task_payload) > 3 and isinstance(task_payload[3], dict) else {}
        recovery_checkpoint = recovery_metadata.get('recovery_checkpoint')
        log_prefix = f"{os.path.basename(internal_chapter_path)} (ключ …{self.worker.api_key[-4:]})"
        if self.worker.is_cancelled:
            return task_info, False, 'CANCELLED', "Отменено пользователем"
        with zipfile.ZipFile(epub_path, "r") as zf:
            original_content = zf.read(internal_chapter_path).decode("utf-8", "ignore")
        prefix_html, body_content, html_suffix = process_body_tag(original_content, return_parts=True, body_content_only=False)
        body_content = strip_source_boilerplate(body_content, current_chapter_path=internal_chapter_path)
        cleaned_full_content = prefix_html + body_content + html_suffix
        version_suffix = self.worker.provider_config['file_suffix']
        internal_dir = os.path.dirname(internal_chapter_path)
        chapter_basename = os.path.splitext(os.path.basename(internal_chapter_path))[0]
        new_filename = f"{chapter_basename}{version_suffix}"
        destination_dir = os.path.join(self.worker.output_folder, internal_dir)
        os.makedirs(destination_dir, exist_ok=True)
        out_path = os.path.join(destination_dir, new_filename)
        if not body_content.strip():
            self._copy_original_as_result(out_path, cleaned_full_content, internal_chapter_path, version_suffix, source_content=original_content)
            return task_info, True, 'SUCCESS', "Файл пуст или с пустым <body>, скопирован."
        provider_prepared = prepare_provider_chunk(body_content, self.worker.prompt_builder)
        marked_segmented_text = provider_prepared.marked_source_html
        content_with_placeholders = provider_prepared.content_with_placeholders
        if is_content_effectively_empty(content_with_placeholders):
            self._copy_original_as_result(out_path, cleaned_full_content, internal_chapter_path, version_suffix, source_content=original_content)
            return task_info, True, 'SUCCESS', "Пропущено (нет текста, только медиа/теги), оригинал скопирован."
        quality_store = getattr(getattr(self.worker, 'project_manager', None), 'quality_store', None)
        prepared_source = prepare_source_from_store(quality_store, internal_chapter_path, original_content) if quality_store else None
        document_id = prepared_source.document_id if prepared_source else None
        provenance_edges = []
        source_unit_ids = [unit['source_unit_id'] for unit in prepared_source.translatable_source_units] if prepared_source else None
        chunk_processor = EpubChunkProcessor(self.worker)
        chunk_processor._task_info = task_info
        restored_body = await chunk_processor.translate_complete_content(
            body_content,
            internal_chapter_path,
            log_prefix,
            use_stream,
            depth=0,
            restore_source_html=original_content,
            provenance_sink=provenance_edges,
            document_id=document_id,
            apply_prettify=getattr(self.worker, 'use_prettify', False),
            source_unit_ids=source_unit_ids,
            recovery_checkpoint=recovery_checkpoint,
        )
        if not restored_body or not restored_body.strip():
            raise ValidationFailedError("API вернуло пустой ответ после очистки и восстановления.")
        content_prettified = bool(getattr(self.worker, 'use_prettify', False))
        provenance = sorted(provenance_edges, key=lambda item: (item['source_unit_id'], item.get('part_index', 0), item['target_fragment_id']))
        publication_result = self.worker.response_parser.process_and_save_single_file(
            translated_body_content=restored_body,
            original_full_content=original_content,
            prefix_html=prefix_html,
            suffix_html=html_suffix,
            output_path=out_path,
            original_internal_path=internal_chapter_path,
            version_suffix=version_suffix,
            semantic_audit_result=None,
            repair_outcome=None,
            document_id=document_id,
            content_prettified=content_prettified,
            provenance=provenance,
        )
        if getattr(self.worker, 'semantic_audit_enabled', False):
            revision_id, published_html = publication_result
            semantic_audit_result = await run_semantic_audit_if_enabled(
                self.worker, original_content, published_html, document_id=document_id, log_prefix=log_prefix,
                provenance=provenance, current_chapters_list=[internal_chapter_path]
            )
            if quality_store and revision_id is not None:
                try:
                    persist_semantic_audit(quality_store, revision_id, semantic_audit_result)
                except sqlite3.Error as exc:
                    self.worker._post_event('log_message', {'message': f"[SEMANTIC-QA-WARN] {log_prefix}: translation сохранен, audit persistence не удался: {exc}"})
        return task_info, True, 'SUCCESS', ""
    def _copy_original_as_result(self, out_path, content, internal_path, suffix, source_content=None):
        # Копирует нетекстовую главу и сохраняет explicit deterministic quality-state без semantic API.
        """Копирует оригинал на диск и регистрирует его в проекте."""
        atomic_write_text(out_path, content)
        project_manager = self.worker.project_manager
        if project_manager:
            quality_store = getattr(project_manager, 'quality_store', None)
            if quality_store:
                revision_id = quality_store.record_translation(
                    original_path=internal_path,
                    source_content=source_content if source_content is not None else content,
                    translated_content=content,
                    version_suffix=suffix,
                    provider_id=getattr(self.worker, 'api_provider_name', None),
                )
                quality_store.set_quality_status(revision_id, 'deterministic_accepted')
            relative_path = os.path.relpath(out_path, project_manager.project_folder)
            project_manager.register_translation(
                original_internal_path=internal_path,
                version_suffix=suffix,
                translated_relative_path=relative_path,
            )