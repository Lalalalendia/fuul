from __future__ import annotations

from full_cycle_app.translation.gemini.api.errors import ContentFilterError
from full_cycle_app.translation.gemini.api.errors import PartialGenerationError
from full_cycle_app.translation.gemini.api.errors import RequestBudgetExceededError
from full_cycle_app.translation.gemini.api.errors import TranslationDebtDeferredError
from full_cycle_app.translation.gemini.api.errors import TranslationValidationRecoveryExhaustedError
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.utils.text import clean_html_content
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import merge_retry_translations
from full_cycle_app.translation.gemini.core.translation_units import normalize_coverage_provenance
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import split_html_for_retry
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_source_boilerplate


class TranslationOperations:
    async def translate_complete_content(self, source_html, chapter_path, log_prefix, use_stream, partial_translation=None, depth=0, restore_source_html=None, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None, recovery_checkpoint=None, coverage_job_id=None):
        # Делает bounded recovery и переносит только безопасный recovery checkpoint между RPD-exhausted ключами.
        source_html = strip_source_boilerplate(source_html, current_chapter_path=chapter_path)
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        checkpoint = recovery_checkpoint if isinstance(recovery_checkpoint, dict) else {}
        checkpoint_mode = checkpoint.get('mode')
        if checkpoint_mode == 'coverage_v2':
            try:
                return self._resume_coverage_v2(
                    source_html, chapter_path, log_prefix, checkpoint, restore_source_html=restore_source_html,
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset,
                    apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                )
            except TranslationDebtDeferredError:
                raise
            except TranslationValidationRecoveryExhaustedError:
                raise
            except ValidationFailedError as exc:
                raise TranslationValidationRecoveryExhaustedError(
                    f"Coverage-v2 recovery исчерпан: {exc}"
                ) from exc
        if checkpoint_mode == 'split_v2':
            try:
                return await self._resume_split_v2(
                    source_html, chapter_path, log_prefix, checkpoint, restore_source_html=restore_source_html,
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset,
                    apply_prettify=apply_prettify, source_unit_ids=source_unit_ids, use_stream=use_stream,
                )
            except TranslationValidationRecoveryExhaustedError:
                raise
            except ValidationFailedError as exc:
                raise TranslationValidationRecoveryExhaustedError(
                    f"Split-v2 recovery исчерпан: {exc}"
                ) from exc
        recovery_call_id = None
        recovery_exc = None
        if checkpoint_mode == 'split':
            split_plan = split_html_for_retry(source_html)
            if split_plan is None:
                raise TranslationValidationRecoveryExhaustedError('Recovery checkpoint требует split, но DOM-safe split недоступен.')
            try:
                return await self._translate_split_plan(
                    split_plan,
                    chapter_path,
                    log_prefix,
                    use_stream,
                    depth,
                    'resume checkpoint',
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                )
            except RequestBudgetExceededError as exc:
                # Не затирает split_v2 progress, созданный nested/leaf-aware planner-ом.
                if not isinstance(getattr(exc, 'recovery_checkpoint', None), dict):
                    exc.recovery_checkpoint = {'mode': 'split'}
                raise
        if checkpoint_mode == 'unit_json_repair':
            unit_partial = checkpoint.get('partial_translation')
            if not unit_partial:
                recovery_exc = ValidationFailedError('Recovery checkpoint unit_json_repair не содержит partial_translation.')
            else:
                provider_prepared = prepare_provider_chunk(source_html, self.worker.prompt_builder)
                marked_segmented_text = provider_prepared.marked_source_html
                content_with_placeholders = provider_prepared.content_with_placeholders
                source_units = [dict(item) for item in provider_prepared.provider_units]
                if len(source_units) != provider_prepared.unit_count:
                    recovery_exc = ValidationFailedError('Recovery checkpoint не смог восстановить полный deterministic source-unit payload.')
                else:
                    try:
                        recovered, repaired_unit_ids = await self._rebuild_unit_json_response(
                            unit_partial, source_units, content_with_placeholders, chapter_path, log_prefix, allow_repair=True
                        )
                        return self._finalize_response(
                            source_html, recovered, log_prefix, marked_segmented_text=marked_segmented_text, chapter_path=chapter_path,
                            restore_source_html=restore_source_html, provenance_sink=provenance_sink, document_id=document_id,
                            source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                            repaired_unit_ids=repaired_unit_ids,
                        )
                    except RequestBudgetExceededError as budget_exc:
                        budget_exc.recovery_checkpoint = {'mode': 'unit_json_repair', 'partial_translation': unit_partial}
                        raise
                    except (ValueError, TypeError, ValidationFailedError) as exc:
                        recovery_exc = ValidationFailedError(f'Unit JSON recovery checkpoint не подтвержден: {exc}')
        if checkpoint_mode == 'local_repair':
            partial_translation = checkpoint.get('partial_translation')
            if not partial_translation:
                recovery_exc = ValidationFailedError('Recovery checkpoint local_repair не содержит partial_translation.')
        if partial_translation:
            clean_partial = clean_html_content(partial_translation, is_html=False)
            if clean_partial:
                try:
                    recovered = self._finalize_response(
                        source_html,
                        clean_partial,
                        log_prefix,
                        chapter_path=chapter_path,
                        restore_source_html=restore_source_html,
                        provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                    )
                except ValidationFailedError as exc:
                    try:
                        repaired_partial = await self._repair_missing_translation_units(
                            source_html,
                            prepare_provider_chunk(source_html, self.worker.prompt_builder).marked_source_html,
                            clean_partial,
                            chapter_path,
                            log_prefix,
                            restore_source_html=restore_source_html,
                            allow_trailing_partial_salvage=True,
                            provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                        )
                    except RequestBudgetExceededError as budget_exc:
                        budget_exc.recovery_checkpoint = {'mode': 'local_repair', 'partial_translation': clean_partial}
                        raise
                    if repaired_partial is not None:
                        return repaired_partial
                    if checkpoint_mode == 'local_repair':
                        recovery_exc = exc
                    else:
                        self.worker._post_event('log_message', {
                            'message': f"[RECOVERY] {log_prefix}: сохраненный partial не доказал полноту ({exc}); перевожу chunk заново без continuation prompt."
                        })
                else:
                    self.worker._post_event('log_message', {
                        'message': f"[RECOVERY] {log_prefix}: сохраненный partial уже структурно полный; новый API-запрос не нужен."
                    })
                    return recovered
        if recovery_exc is None and checkpoint_mode is None and self._proactive_split_enabled():
            proactive_split = self._build_proactive_split_plan(source_html)
            if proactive_split is not None:
                return await self._translate_split_plan(
                    proactive_split,
                    chapter_path,
                    log_prefix,
                    use_stream,
                    depth,
                    'proactive unit limit',
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                    proactive=True,
                )
        if recovery_exc is None:
            attempts = 2 if depth == 0 else 1
            for attempt_index in range(attempts):
                try:
                    return await self._translate_once(
                        source_html,
                        chapter_path,
                        log_prefix,
                        use_stream,
                        restore_source_html=restore_source_html,
                        provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                        request_role='translation' if depth == 0 and attempt_index == 0 else 'translation_recovery',
                        coverage_job_id=coverage_job_id,
                    )
                except PartialGenerationError as exc:
                    recovery_call_id = getattr(exc, 'diagnostic_call_id', None) or (diagnostics.current_api_call_id() if diagnostics else None)
                    if exc.partial_text:
                        exc.partial_text = clean_html_content(exc.partial_text, is_html=False)
                        try:
                            recovered = self._finalize_response(
                                source_html,
                                exc.partial_text,
                                log_prefix,
                                chapter_path=chapter_path,
                                restore_source_html=restore_source_html,
                                provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                            )
                        except ValidationFailedError:
                            try:
                                repaired_partial = await self._repair_missing_translation_units(
                                    source_html,
                                    prepare_provider_chunk(source_html, self.worker.prompt_builder).marked_source_html,
                                    exc.partial_text,
                                    chapter_path,
                                    log_prefix,
                                    restore_source_html=restore_source_html,
                                    allow_trailing_partial_salvage=True,
                                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                                )
                            except RequestBudgetExceededError as budget_exc:
                                budget_exc.recovery_checkpoint = {'mode': 'local_repair', 'partial_translation': exc.partial_text}
                                raise
                            if repaired_partial is not None:
                                return repaired_partial
                        else:
                            self.worker._post_event('log_message', {
                                'message': f"[RECOVERY] {log_prefix}: transport завершился ошибкой, но накопленный ответ структурно полный; partial принят без повторного API-запроса."
                            })
                            return recovered
                    if bool(getattr(exc, 'is_network_partial', False)):
                        if not isinstance(getattr(exc, 'recovery_checkpoint', None), dict) and exc.partial_text:
                            exc.recovery_checkpoint = {'mode': 'local_repair', 'partial_translation': exc.partial_text}
                        checkpoint = getattr(exc, 'recovery_checkpoint', None)
                        mode = checkpoint.get('mode') if isinstance(checkpoint, dict) else 'none'
                        self.worker._post_event('log_message', {
                            'message': f"[NETWORK-RECOVERY] {log_prefix}: transport partial сохранен (checkpoint={mode}); полный retry/split отложен до восстановления сети."
                        })
                        raise exc
                    recovery_exc = exc
                except ContentFilterError as exc:
                    recovery_call_id = getattr(exc, 'diagnostic_call_id', None) or (diagnostics.current_api_call_id() if diagnostics else None)
                    recovery_exc = exc
                    break
                except ValidationFailedError as exc:
                    recovery_call_id = getattr(exc, 'diagnostic_call_id', None) or (diagnostics.current_api_call_id() if diagnostics else None)
                    recovery_exc = exc
                    break
                if attempt_index + 1 < attempts:
                    if diagnostics:
                        diagnostics.annotate_api_call(
                            recovery_call_id,
                            stage='recovery',
                            status='rejected',
                            reason=f'{type(recovery_exc).__name__}: {recovery_exc}',
                            decision='retry_full',
                        )
                    self.worker._post_event('log_message', {
                        'message': f"[RECOVERY] {log_prefix}: {type(recovery_exc).__name__}: {recovery_exc}. Повторяю текущий chunk целиком один раз."
                    })
        if recovery_exc is None:
            recovery_exc = ValidationFailedError("Chunk не завершил перевод без явной причины.")
        if depth >= self.MAX_COMPLETENESS_SPLIT_DEPTH:
            if diagnostics:
                diagnostics.annotate_api_call(
                    recovery_call_id,
                    stage='recovery',
                    status='terminal_failure',
                    reason=f'{type(recovery_exc).__name__}: {recovery_exc}',
                    decision='terminal_fail',
                )
            raise recovery_exc
        split_plan = split_html_for_retry(source_html)
        if split_plan is None:
            if diagnostics:
                diagnostics.annotate_api_call(
                    recovery_call_id,
                    stage='recovery',
                    status='terminal_failure',
                    reason=f'{type(recovery_exc).__name__}: {recovery_exc}',
                    decision='terminal_fail',
                )
            if isinstance(recovery_exc, ValidationFailedError):
                raise TranslationValidationRecoveryExhaustedError(
                    f"Локальный recovery исчерпан: {recovery_exc}"
                ) from recovery_exc
            raise recovery_exc
        if diagnostics:
            diagnostics.annotate_api_call(
                recovery_call_id,
                stage='recovery',
                status='rejected',
                reason=f'{type(recovery_exc).__name__}: {recovery_exc}',
                decision='split',
            )
        try:
            return await self._translate_split_plan(
                split_plan,
                chapter_path,
                log_prefix,
                use_stream,
                depth,
                f"{type(recovery_exc).__name__}: {recovery_exc}",
                provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
            )
        except RequestBudgetExceededError as exc:
            # Сохраняет уже построенный split_v2 checkpoint; legacy marker добавляется только когда state еще не был зафиксирован.
            if not isinstance(getattr(exc, 'recovery_checkpoint', None), dict):
                exc.recovery_checkpoint = {'mode': 'split'}
            raise
        except ValidationFailedError as exc:
            if depth == 0:
                raise TranslationValidationRecoveryExhaustedError(
                    f"Локальный recovery исчерпан: {exc}"
                ) from exc
            raise


    async def _translate_split_plan(self, split_plan, chapter_path, log_prefix, use_stream, depth, reason, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None, proactive=False):
        # Обходит независимые siblings, сохраняя complete/deferred/pending leaf state до parent-level handoff.
        left_source, right_source, merge_path = split_plan
        left_units = prepare_provider_chunk(left_source, self.worker.prompt_builder).unit_count
        right_units = prepare_provider_chunk(right_source, self.worker.prompt_builder).unit_count
        child_depth = depth if proactive else depth + 1
        message = (
            f"[PROACTIVE-SPLIT] {log_prefix}: {left_units + right_units} units превышают безопасный предел "
            f"{self._translation_soft_target_units()}; до provider call делю DOM-safe на {left_units}+{right_units}."
        ) if proactive else (
            f"[COMPLETENESS] {log_prefix}: {reason}. "
            f"После ограниченного recovery делю DOM-safe один раз на {left_units}+{right_units} TSEG."
        )
        self.worker._post_event('log_message', {'message': message})
        owns_context = getattr(self, '_active_split_context', None) is None
        if owns_context:
            self._active_split_context = {'debts': []}
        def pending_leaf(source, child_log_prefix, child_offset, child_source_ids):
            # Сериализует еще не оплаченный leaf, чтобы следующий ключ продолжил его без повторения completed siblings.
            return {
                'kind': 'pending_leaf',
                'source_html': source,
                'job_id': self._coverage_job_id(chapter_path, child_log_prefix),
                'log_prefix': child_log_prefix,
                'source_unit_ids': list(child_source_ids) if child_source_ids is not None else None,
                'source_unit_offset': int(child_offset),
                'apply_prettify': bool(apply_prettify),
            }
        async def run_child(source, child_log_prefix, child_offset, child_source_ids):
            # Возвращает serializable node; debt одного leaf не отменяет sibling, а RPD сохраняет pending state.
            provenance_start = len(provenance_sink) if provenance_sink is not None else 0
            try:
                translated = await self.translate_complete_content(
                    source, chapter_path, child_log_prefix, use_stream, depth=child_depth,
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=child_offset,
                    apply_prettify=apply_prettify, source_unit_ids=child_source_ids,
                    coverage_job_id=self._coverage_job_id(chapter_path, child_log_prefix),
                )
                leaf_provenance = list(provenance_sink[provenance_start:]) if provenance_sink is not None else []
                return {
                    'kind': 'complete_leaf', 'source_html': source, 'translated_html': translated,
                    'log_prefix': child_log_prefix, 'source_unit_ids': list(child_source_ids) if child_source_ids is not None else None,
                    'source_unit_offset': int(child_offset), 'apply_prettify': bool(apply_prettify),
                    'provenance': normalize_coverage_provenance(leaf_provenance, document_id), 'provenance_version': 2,
                }, None
            except TranslationDebtDeferredError as exc:
                if isinstance(getattr(exc, 'split_tree', None), dict):
                    return exc.split_tree, exc
                if isinstance(getattr(exc, 'leaf_state', None), dict):
                    return exc.leaf_state, exc
                return {'kind': 'opaque_deferred', 'log_prefix': child_log_prefix}, exc
            except RequestBudgetExceededError as exc:
                checkpoint = getattr(exc, 'recovery_checkpoint', None)
                if isinstance(checkpoint, dict) and checkpoint.get('mode') == 'split_v2' and isinstance(checkpoint.get('tree'), dict):
                    return checkpoint['tree'], exc
                return pending_leaf(source, child_log_prefix, child_offset, child_source_ids), exc
        first_deferred_exc = None
        first_budget_exc = None
        try:
            left_ids = source_unit_ids[:left_units] if source_unit_ids is not None else None
            right_ids = source_unit_ids[left_units:left_units + right_units] if source_unit_ids is not None else None
            left_log_prefix = f"{log_prefix}.L1"
            right_log_prefix = f"{log_prefix}.R1"
            left_node, left_exc = await run_child(left_source, left_log_prefix, source_unit_offset, left_ids)
            if isinstance(left_exc, TranslationDebtDeferredError):
                first_deferred_exc = left_exc
            elif isinstance(left_exc, RequestBudgetExceededError):
                first_budget_exc = left_exc
            # После локального RPD refusal новый provider start бессмысленен; sibling фиксируется pending без расхода.
            if first_budget_exc is not None and first_deferred_exc is None:
                right_node = pending_leaf(right_source, right_log_prefix, source_unit_offset + left_units, right_ids)
                right_exc = None
            else:
                right_node, right_exc = await run_child(
                    right_source, right_log_prefix, source_unit_offset + left_units, right_ids
                )
                if first_deferred_exc is None and isinstance(right_exc, TranslationDebtDeferredError):
                    first_deferred_exc = right_exc
                if first_budget_exc is None and isinstance(right_exc, RequestBudgetExceededError):
                    first_budget_exc = right_exc
            tree = {
                'kind': 'branch', 'merge_path': list(merge_path or ()),
                'left': left_node, 'right': right_node, 'log_prefix': log_prefix,
            }
            if first_deferred_exc is None and first_budget_exc is None:
                try:
                    return merge_retry_translations(left_node['translated_html'], right_node['translated_html'], merge_path)
                except ValueError as merge_exc:
                    raise ValidationFailedError(f"Не удалось безопасно собрать split chunk: {merge_exc}") from merge_exc
            # Leaf debt имеет приоритет: parent становится held только после фиксации completed/pending siblings.
            if first_deferred_exc is not None:
                if owns_context:
                    if self._split_tree_has_deferred(tree) and self._persist_split_debt_tree(tree, chapter_path):
                        raise TranslationDebtDeferredError(split_tree=tree)
                    # Test/legacy probe или отсутствие durable authority: siblings уже обработаны, возвращаем исходный сигнал.
                    raise first_deferred_exc
                raise TranslationDebtDeferredError(split_tree=tree)
            # Без debt сохраняем paid split progress прямо в RPD handoff checkpoint.
            first_budget_exc.recovery_checkpoint = {'mode': 'split_v2', 'schema_version': 2, 'tree': tree}
            raise first_budget_exc
        finally:
            if owns_context:
                self._active_split_context = None

