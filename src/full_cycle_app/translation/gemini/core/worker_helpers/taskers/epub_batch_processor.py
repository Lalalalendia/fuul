# -*- coding: utf-8 -*-
import os
import sqlite3
from collections import Counter
from .base_processor import BaseTaskProcessor
from full_cycle_app.translation.gemini.api.errors import SuccessSignal, ValidationFailedError, PartialGenerationError
from full_cycle_app.translation.gemini.utils.text import clean_html_content, clean_translation_output_artifacts, prettify_translation_html
from full_cycle_app.translation.gemini.utils.atomic_io import atomic_write_text
from full_cycle_app.translation.gemini.utils.semantic_auditor import persist_semantic_audit, run_semantic_audit_if_enabled
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk, prepare_source_from_store
from full_cycle_app.translation.gemini.utils.targeted_repair import persist_translation_quality
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import (
    build_translation_provenance,
    finalize_publication_html,
    strip_source_boilerplate,
    strip_translation_unit_markers,
    validate_translation_completeness,
)
class EpubBatchProcessor(BaseTaskProcessor):
    async def execute(self, task_info, use_stream=False):
        # Обрабатывает один EPUB batch и коммитит результат только от текущего worker-owner.
        """Обрабатывает пакет. Версия 10.0: Разведка и принятие решений."""
        task_id, task_payload = task_info
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        api_call_id = None
        try:
            epub_path = task_payload[1]
            chapter_list = task_payload[2]
        except IndexError:
            raise ValueError(f"Некорректный формат задачи epub_batch: {task_payload}")
        user_prompt, _, _, original_contents = self.worker.prompt_builder.prepare_batch_for_api(epub_path, chapter_list, self.worker.system_instruction)
        for warning in getattr(self.worker.prompt_builder, 'last_context_warnings', []):
            self.worker._post_event('log_message', {'message': warning})
        batch_requires_tseg = '<!-- TSEG_' in user_prompt
        raw_response = ""
        finish_reason_exc = None
        allow_incomplete = use_stream
        try:
            raw_response = await self.worker.api_handler_instance.execute_api_call(
                user_prompt, 
                f"Пакет из {len(chapter_list)} глав", 
                use_stream=use_stream, 
                allow_incomplete=allow_incomplete,
            )
            api_call_id = diagnostics.current_api_call_id() if diagnostics else None
        except PartialGenerationError as e:
            api_call_id = diagnostics.current_api_call_id() if diagnostics else None
            raw_response = e.partial_text
            finish_reason_exc = e
            self.worker._post_event('log_message', {'message': f"📦 [BATCH WARN] Ответ частичный (Причина: {e.reason}). Пытаюсь извлечь готовые главы..."})
        cleaned_response = clean_html_content(raw_response, is_html=False)
        if diagnostics:
            diagnostics.record_text_artifact('response.cleaned.txt', cleaned_response, api_call_id)
        report = self.worker.response_parser.unpack_and_validate_batch(cleaned_response, chapter_list, original_contents)
        successful_chapters_data = report.get('successful', [])
        successful_chapters_paths = [] 
        failed_chapters_details = report.get('failed', [])
        failed_chapters_paths = [x[0] for x in failed_chapters_details]
        if diagnostics:
            success_count = len(successful_chapters_data)
            failed_count = len(failed_chapters_details)
            diagnostics.annotate_api_call(
                api_call_id,
                stage='batch_validation',
                status='accepted' if failed_count == 0 else ('partial' if success_count else 'rejected'),
                reason=None if failed_count == 0 else f'{failed_count}/{len(chapter_list)} глав не прошли batch validation.',
                decision='accept' if failed_count == 0 else 'partial_batch',
                details={'successful_chapters': [item.get('original_path') for item in successful_chapters_data], 'failed_chapters': failed_chapters_details},
            )
        file_suffix = self.worker.provider_config['file_suffix']
        registrations_to_make = []
        audit_jobs = []
        for success_data in successful_chapters_data:
            try:
                original_path = success_data['original_path']
                final_marked_html = success_data['final_html']
                cleaned_source = strip_source_boilerplate(original_contents[original_path], current_chapter_path=original_path)
                marked_source = prepare_provider_chunk(cleaned_source, self.worker.prompt_builder).marked_source_html
                if batch_requires_tseg:
                    complete, completeness_reason = validate_translation_completeness(marked_source, final_marked_html)
                    if not complete:
                        raise ValidationFailedError(f"Batch TSEG completeness: {completeness_reason}")
                chapter_basename = os.path.splitext(os.path.basename(original_path))[0]
                new_filename = f"{chapter_basename}{file_suffix}"
                destination_dir = os.path.join(self.worker.output_folder, os.path.dirname(original_path))
                os.makedirs(destination_dir, exist_ok=True)
                out_path = os.path.join(destination_dir, new_filename)
                use_prettify = getattr(self.worker, "use_prettify", False)
                quality_store = getattr(getattr(self.worker, 'project_manager', None), 'quality_store', None)
                prepared_source = prepare_source_from_store(quality_store, original_path, original_contents[original_path]) if quality_store else None
                document_id = prepared_source.document_id if prepared_source else None
                source_unit_ids = [unit['source_unit_id'] for unit in prepared_source.translatable_source_units] if prepared_source else None
                provenance = build_translation_provenance(
                    marked_source,
                    final_marked_html,
                    document_id,
                    source_unit_ids=source_unit_ids,
                ) if batch_requires_tseg else []
                if batch_requires_tseg and document_id and {item['source_unit_id'] for item in provenance} != set(source_unit_ids or []):
                    raise ValidationFailedError("Batch provenance не покрывает все переводимые source units.")
                final_html = clean_translation_output_artifacts(strip_translation_unit_markers(final_marked_html))
                if use_prettify:
                    final_html = prettify_translation_html(final_html, source_html=cleaned_source)
                try:
                    final_html = finalize_publication_html(original_contents[original_path], final_html, current_chapter_path=original_path)
                except ValueError as exc:
                    raise ValidationFailedError(str(exc)) from exc
                atomic_write_text(out_path, final_html)
                revision_id = None
                if self.worker.project_manager and quality_store:
                    revision_id = persist_translation_quality(
                        quality_store,
                        original_path=original_path,
                        source_content=original_contents[original_path],
                        translated_content=final_html,
                        version_suffix=file_suffix,
                        provider_id=getattr(self.worker, 'api_provider_name', None),
                        semantic_audit_result=None,
                        repair_outcome=None,
                        document_id=document_id,
                        provenance=provenance,
                    )
                if getattr(self.worker, 'semantic_audit_enabled', False):
                    audit_jobs.append((original_path, original_contents[original_path], final_html, document_id, provenance, quality_store, revision_id))
                relative_path = os.path.relpath(out_path, self.worker.output_folder)
                registrations_to_make.append((original_path, file_suffix, relative_path))
                successful_chapters_paths.append(original_path)
            except (OSError, sqlite3.Error, ValidationFailedError) as e:
                original_path = success_data.get('original_path')
                reason = f"Ошибка сохранения: {e}"
                self.worker._post_event('log_message', {'message': f"🔻 [BATCH CRITICAL] Ошибка сохранения '{original_path}': {e}"})
                if original_path not in failed_chapters_paths:
                    failed_chapters_paths.append(original_path)
                    failed_chapters_details.append((original_path, reason))
        if self.worker.project_manager and registrations_to_make:
            try:
                self.worker.project_manager.register_multiple_translations(registrations_to_make)
            except OSError as e:
                self.worker._post_event('log_message', {'message': f"🔻 [BATCH CRITICAL] Ошибка пакетной регистрации в карте проекта: {e}"})
                raise ValidationFailedError(f"Не удалось зарегистрировать пакет в карте проекта: {e}") from e
        batch_committed = self.worker.task_manager.replace_batch_with_results(
            original_batch_task_id=str(task_id),
            epub_path=epub_path,
            successful_chapters=successful_chapters_paths,
            failed_chapters=failed_chapters_paths,
            worker_id=self.worker.worker_id
        )
        if not batch_committed:
            raise ValidationFailedError("Результат пакета отклонен: worker больше не владеет задачей.")
        for original_path, source_html, published_html, document_id, provenance, quality_store, revision_id in audit_jobs:
            semantic_audit_result = await run_semantic_audit_if_enabled(
                self.worker, source_html, published_html, document_id=document_id, log_prefix=original_path,
                provenance=provenance, current_chapters_list=[original_path]
            )
            if quality_store and revision_id is not None:
                try:
                    persist_semantic_audit(quality_store, revision_id, semantic_audit_result)
                except sqlite3.Error as exc:
                    self.worker._post_event('log_message', {'message': f"[SEMANTIC-QA-WARN] {original_path}: translation сохранен, audit persistence не удался: {exc}"})
        total_count = len(chapter_list)
        failed_count = len(failed_chapters_paths)
        success_count = len(successful_chapters_paths)
        if failed_count == 0:
            self.worker._post_event('log_message', {'message': f"📦 [BATCH DONE] Пакет ({total_count} глав) полностью выполнен."})
            raise SuccessSignal("Пакет завершен.")
        reasons = [x[1] for x in failed_chapters_details]
        reason_counts = Counter(reasons)
        short_summary_parts = []
        for reason, count in reason_counts.items():
            short_reason = reason.split(':')[0]
            short_summary_parts.append(f"{count}x {short_reason}")
        short_summary_str = ", ".join(short_summary_parts)
        log_header = f"📦 [BATCH PARTIAL] {success_count} ok, {failed_count} fail." if success_count > 0 else f"📦 [BATCH FAILED] {failed_count} fail."
        self.worker._post_event('log_message', {'message': f"{log_header} Сводка: {short_summary_str}"})
        detailed_errors = [f"[{os.path.basename(path)}]: {reason}" for path, reason in failed_chapters_details]
        full_error_details = "; ".join(detailed_errors)
        if finish_reason_exc:
            original_message = str(finish_reason_exc)
            enriched_message = f"{original_message}. Детали провала глав: {full_error_details}"
            if isinstance(finish_reason_exc, PartialGenerationError):
                if bool(getattr(finish_reason_exc, 'is_network_partial', False)):
                    finish_reason_exc.args = (enriched_message,)
                    raise finish_reason_exc
                raise ValidationFailedError(enriched_message)
            else:
                raise type(finish_reason_exc)(enriched_message)
        else:
            exception_msg = f"Провал {failed_count}/{total_count} глав. Детали: {full_error_details}"
            raise ValidationFailedError(exception_msg)
