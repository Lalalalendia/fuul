# -*- coding: utf-8 -*-
import os
from .base_processor import BaseTaskProcessor
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import finalize_publication_html
from full_cycle_app.translation.gemini.utils.atomic_io import atomic_write_text
from full_cycle_app.translation.gemini.utils.targeted_repair import (
    persist_pending_repair_candidate_verdict,
    verify_pending_repair_candidate,
)


class RepairVerifyProcessor(BaseTaskProcessor):
    def _output_path(self, draft: dict) -> tuple[str, str]:
        # Разрешает existing project-map path либо совместимый default path для той же EPUB chapter revision.
        project_manager = self.worker.project_manager
        original_path = str(draft['original_path']).replace('\\', '/')
        version_suffix = draft['version_suffix']
        relative_path = (project_manager.get_full_map().get(original_path) or {}).get(version_suffix)
        if not relative_path:
            basename = os.path.splitext(os.path.basename(original_path))[0]
            relative_path = os.path.join(os.path.dirname(original_path), f'{basename}{version_suffix}')
        return os.path.join(project_manager.project_folder, relative_path), relative_path

    async def execute(self, task_info, use_stream=False):
        # Продолжает durable scoped verify candidate без повторной translation, audit или repair generation.
        _, task_payload = task_info
        try:
            candidate_id = int(task_payload[1])
        except (IndexError, TypeError, ValueError) as error:
            raise ValueError(f'Некорректный repair_verify_task payload: {task_payload}') from error
        project_manager = getattr(self.worker, 'project_manager', None)
        quality_store = getattr(project_manager, 'quality_store', None)
        if quality_store is None:
            raise ValidationFailedError('Repair verify task требует project quality store.')
        result = await verify_pending_repair_candidate(
            self.worker,
            quality_store,
            candidate_id,
            log_prefix=f'candidate_{candidate_id}',
        )
        context = result.pop('context', None)
        status = result.get('status')
        if not result.get('completed') or status == 'pending':
            persisted = persist_pending_repair_candidate_verdict(quality_store, context, result)
            transient = result.get('error_type') in {'TemporaryRateLimitError', 'NetworkError'}
            if transient:
                return task_info, False, 'REQUEUED_NON_COUNTABLE', result.get('error') or 'Scoped verify временно недоступен.'
            return task_info, True, 'QUALITY_PENDING_VERIFY', result.get('error') or 'Scoped verify перенесен на следующую сессию.'
        if status == 'resolved':
            if not context:
                raise ValidationFailedError('Scoped verify завершился без durable candidate context.')
            draft = context['draft']
            try:
                final_html = finalize_publication_html(
                    draft['source_content'],
                    context['candidate']['candidate_content'],
                    current_chapter_path=draft['original_path'],
                )
            except ValueError as error:
                review_result = dict(result)
                review_result.update({'status': 'review_required', 'error_type': type(error).__name__, 'error': str(error)})
                persist_pending_repair_candidate_verdict(quality_store, context, review_result)
                return task_info, True, 'QUALITY_REVIEW_REQUIRED', str(error)
            output_path, relative_path = self._output_path(draft)
            atomic_write_text(output_path, final_html, encoding='utf-8')
            project_manager.register_translation(
                original_internal_path=draft['original_path'],
                version_suffix=draft['version_suffix'],
                translated_relative_path=relative_path,
            )
            persisted = persist_pending_repair_candidate_verdict(
                quality_store,
                context,
                result,
                final_html=final_html,
            )
            self.worker._post_event('log_message', {
                'message': (
                    f'[TARGETED-REPAIR] candidate #{candidate_id} подтвержден и опубликован '
                    f'как revision {persisted.get("final_revision_id")}.'
                )
            })
            return task_info, True, 'QUALITY_VERIFIED', 'Сохраненный repair candidate подтвержден.'
        persisted = persist_pending_repair_candidate_verdict(quality_store, context, result)
        if persisted['status'] == 'review_required':
            return task_info, True, 'QUALITY_REVIEW_REQUIRED', result.get('error') or 'Repair candidate требует ручной проверки.'
        if persisted['status'] == 'rejected':
            return task_info, True, 'QUALITY_REJECTED', 'Scoped verifier отклонил repair candidate.'
        return task_info, True, 'QUALITY_ALREADY_TERMINAL', f'Repair candidate уже имеет status {persisted["status"]}.'
