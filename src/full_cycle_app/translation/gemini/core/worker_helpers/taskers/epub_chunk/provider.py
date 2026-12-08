from __future__ import annotations

from .errors import DeterministicGateRepairRequiredError

from full_cycle_app.translation.gemini.api.errors import ContentFilterError
from full_cycle_app.translation.gemini.api.errors import PartialGenerationError
from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError
from full_cycle_app.translation.gemini.api.errors import RequestBudgetExceededError
from full_cycle_app.translation.gemini.api.errors import TranslationDebtDeferredError
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import analyze_translation_unit_alignment
from full_cycle_app.translation.gemini.core.translation_units import assert_coverage_scope
from full_cycle_app.translation.gemini.utils.translation_gates import blocking_gate_message
from full_cycle_app.translation.gemini.core.translation_units import build_coverage_provenance
from full_cycle_app.translation.gemini.core.translation_units import build_render_plan
from full_cycle_app.translation.gemini.core.translation_units import build_source_atoms
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import build_translation_provenance
from full_cycle_app.translation.gemini.utils.text import clean_html_content
from full_cycle_app.translation.gemini.utils.text import clean_translation_output_artifacts
from full_cycle_app.translation.gemini.core.translation_units import coverage_matches_render_domain_contract, coverage_to_json
from full_cycle_app.translation.gemini.utils.text import is_content_effectively_empty
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk
from full_cycle_app.translation.gemini.utils.text import prettify_html, prettify_translation_html
import re
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import rebuild_source_dom_from_complete_tsegs
from full_cycle_app.translation.gemini.core.translation_units import reconcile_coverage_response
from full_cycle_app.translation.gemini.utils.targeted_repair import run_deterministic_targeted_repair_if_needed
from full_cycle_app.translation.gemini.utils.translation_gates import run_translation_gates
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_translation_unit_markers
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import validate_chunk_completeness
from full_cycle_app.translation.gemini.utils.text import validate_html_structure
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import validate_translation_completeness


class ProviderOperations:
    async def _translate_once(self, source_html, chapter_path, log_prefix, use_stream, restore_source_html=None, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None, request_role='translation', coverage_job_id=None):
        # Выполняет один API-вызов и связывает его raw response с точным validation/recovery решением.
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        translation_call_id = None
        provider_prepared = prepare_provider_chunk(source_html, self.worker.prompt_builder)
        marked_segmented_text = provider_prepared.marked_source_html
        content_with_placeholders = provider_prepared.content_with_placeholders
        if is_content_effectively_empty(content_with_placeholders):
            return source_html
        unit_mode = self._unit_json_mode_enabled()
        unit_prompt_builder = getattr(self.worker.prompt_builder, 'prepare_translation_units_for_api', None) if unit_mode else None
        source_units = [dict(item) for item in provider_prepared.provider_units] if unit_mode else []
        coverage_atoms = []
        coverage_map = None
        if unit_mode and len(source_units) != provider_prepared.unit_count:
            raise ValidationFailedError('Не удалось построить полный deterministic source-unit payload.')
        if unit_mode and source_unit_ids is not None and len(source_unit_ids) != len(source_units):
            raise ValidationFailedError('source_unit_ids coverage не совпадает с deterministic source atoms до provider call.')
        translation_coordinator = getattr(self.worker, 'translation_pack_coordinator', None) if unit_mode and request_role == 'translation' else None
        job_id = str(coverage_job_id or self._coverage_job_id(chapter_path, log_prefix))
        if unit_mode:
            coverage_atoms = build_source_atoms(source_units, job_id=job_id, chapter_id=chapter_path, source_unit_ids=source_unit_ids)
            user_prompt = None
            if translation_coordinator is None:
                user_prompt, _, _ = unit_prompt_builder(source_html, source_units, current_chapters_list=[chapter_path], job_id=job_id)
        else:
            user_prompt, _, _ = self.worker.prompt_builder.prepare_for_api(
                text_content=source_html,
                system_instruction_text=self.worker.system_instruction,
                completion_data=None,
                current_chapters_list=[chapter_path],
                prepared_text_content=marked_segmented_text,
            )
        try:
            if translation_coordinator is not None:
                coverage_map, translation_call_id = await translation_coordinator.submit(
                    source_html=source_html, source_units=source_units, chapter_path=chapter_path,
                    source_unit_ids=source_unit_ids, log_prefix=log_prefix, use_stream=use_stream, job_id=job_id,
                )
                raw_response = ''
            else:
                request_kwargs = {'use_stream': use_stream}
                if request_role not in {'translation', 'translation_recovery'}:
                    request_kwargs['request_role'] = request_role
                raw_response = await self.worker.api_handler_instance.execute_api_call(user_prompt, log_prefix, **request_kwargs)
                translation_call_id = diagnostics.current_api_call_id() if diagnostics else None
            for warning in getattr(self.worker.prompt_builder, 'last_context_warnings', []):
                self.worker._post_event('log_message', {'message': warning})
        except PartialGenerationError as exc:
            translation_call_id = getattr(exc, 'diagnostic_call_id', None) or (diagnostics.current_api_call_id() if diagnostics else None)
            if diagnostics:
                diagnostics.annotate_api_call(
                    translation_call_id,
                    stage='translation_transport',
                    status='partial',
                    reason=f'{type(exc).__name__}: {exc}',
                    decision='partial_recovery',
                    details={'partial_reason': getattr(exc, 'reason', None)},
                )
            setattr(exc, 'diagnostic_call_id', translation_call_id)
            if exc.partial_text:
                exc.partial_text = (exc.partial_text or '').strip() if unit_mode else clean_html_content(exc.partial_text, is_html=False)
                if unit_mode:
                    partial_coverage = reconcile_coverage_response(
                        exc.partial_text,
                        coverage_atoms,
                        default_job_id=job_id,
                        enforce_render_domain_contract=True,
                    )
                    if partial_coverage.segments:
                        exc.recovery_checkpoint = {'mode': 'coverage_v2', 'coverage': coverage_to_json(partial_coverage), 'root_request_id': translation_call_id}
                    exc.partial_text = ''
                if diagnostics and exc.partial_text:
                    diagnostics.record_text_artifact('response.cleaned.txt', exc.partial_text, translation_call_id)
            raise
        except (ContentFilterError, ValidationFailedError) as exc:
            translation_call_id = getattr(exc, 'diagnostic_call_id', None) or (diagnostics.current_api_call_id() if diagnostics else None)
            setattr(exc, 'diagnostic_call_id', translation_call_id)
            raise
        cleaned_response = '' if unit_mode and coverage_map is not None else ((raw_response or '').strip() if unit_mode else clean_html_content(raw_response, is_html=False))
        if diagnostics and cleaned_response:
            diagnostics.record_text_artifact('response.cleaned.txt', cleaned_response, translation_call_id)
        repaired_unit_ids = set()
        if unit_mode:
            if coverage_map is None:
                coverage_map = reconcile_coverage_response(
                    cleaned_response,
                    coverage_atoms,
                    default_job_id=job_id,
                    enforce_render_domain_contract=True,
                )
            try:
                assert_coverage_scope(coverage_map, coverage_atoms)
            except ProvenanceConflictError as exc:
                if diagnostics:
                    diagnostics.annotate_api_call(
                        translation_call_id, stage='scope_validation', status='rejected', reason=str(exc),
                        decision='fail_closed_scope_mismatch', details={'chapter': chapter_path, 'local_job_id': job_id},
                    )
                raise
            if diagnostics:
                diagnostics.annotate_api_call(
                    translation_call_id, stage='coverage_reconciliation',
                    status='complete' if coverage_map.complete else 'debt',
                    decision='explicit_coverage',
                    details={
                        'source_atoms': len(coverage_atoms), 'target_segments': len(coverage_map.segments),
                        'missing_atoms': list(coverage_map.missing_atom_ids), 'legacy_empty_atoms': list(coverage_map.legacy_empty_atom_ids),
                        'invalid_segment_count': len(coverage_map.invalid_segments),
                    },
                )
            render_plan = build_render_plan(content_with_placeholders, coverage_map)
            debts = self._coverage_debt_jobs(coverage_map, render_plan.debts, chapter_path, root_request_id=translation_call_id)
            if debts:
                if self._defer_coverage_debts(
                    coverage_map, debts, chapter_path, root_request_id=translation_call_id, source_html=source_html,
                    log_prefix=log_prefix, source_unit_ids=source_unit_ids, source_unit_offset=source_unit_offset,
                    apply_prettify=apply_prettify,
                ):
                    raise TranslationDebtDeferredError()
                raise ValidationFailedError(f'Coverage-v2 требует recovery debt jobs={len(debts)}, но durable debt authority недоступен.')
            if render_plan.rendered_html is None:
                raise ValidationFailedError('Coverage-v2 не смог построить source-owned render plan.')
            cleaned_response = render_plan.rendered_html
        try:
            final_html = self._finalize_response(
                source_html,
                cleaned_response,
                log_prefix,
                marked_segmented_text=marked_segmented_text,
                chapter_path=chapter_path,
                restore_source_html=restore_source_html,
                provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                repaired_unit_ids=repaired_unit_ids, tseg_diagnostic=not unit_mode, coverage_map=coverage_map,
            )
        except DeterministicGateRepairRequiredError as repair_required:
            if diagnostics:
                diagnostics.annotate_api_call(
                    translation_call_id,
                    stage='deterministic_qa',
                    status='rejected',
                    reason=str(repair_required),
                    decision='deterministic_repair',
                    details={'findings': repair_required.gate_findings},
                )
            repair_outcome = await run_deterministic_targeted_repair_if_needed(
                self.worker,
                strip_translation_unit_markers(self.worker.prompt_builder._replace_media_with_placeholders(marked_segmented_text)),
                repair_required.translated_html,
                repair_required.gate_findings,
                log_prefix=log_prefix,
                current_chapters_list=[chapter_path],
                marked_translated_html=repair_required.marked_translated_html,
                alignment_proven=(coverage_matches_render_domain_contract(coverage_map) if coverage_map is not None else None),
            )
            if not repair_outcome.get('succeeded'):
                if repair_outcome.get('attempted'):
                    self.worker._post_event('log_message', {
                        'message': f"[DETERMINISTIC-REPAIR] {log_prefix}: локальный repair не подтвержден ({repair_outcome.get('error')}); продолжаю bounded recovery."
                    })
                if diagnostics:
                    diagnostics.annotate_api_call(
                        translation_call_id,
                        stage='translation_recovery',
                        status='rejected',
                        reason=repair_outcome.get('error') or str(repair_required),
                        decision='bounded_recovery',
                    )
                error = ValidationFailedError(str(repair_required))
                setattr(error, 'diagnostic_call_id', translation_call_id)
                raise error from repair_required
            try:
                final_html = self._finalize_response(
                    source_html,
                    repair_outcome.get('marked_final_html') or repair_outcome['final_html'],
                    log_prefix,
                    marked_segmented_text=marked_segmented_text,
                    chapter_path=chapter_path,
                    restore_source_html=restore_source_html,
                    tseg_diagnostic=False,
                    provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                    repaired_unit_ids=repaired_unit_ids, coverage_map=coverage_map,
                )
            except ValidationFailedError as exc:
                if diagnostics:
                    diagnostics.annotate_api_call(
                        translation_call_id,
                        stage='translation_validation',
                        status='rejected',
                        reason=str(exc),
                        decision='bounded_recovery',
                    )
                setattr(exc, 'diagnostic_call_id', translation_call_id)
                raise
            if diagnostics:
                diagnostics.record_text_artifact('response.accepted.txt', final_html, translation_call_id)
                diagnostics.annotate_api_call(
                    translation_call_id,
                    stage='translation_validation',
                    status='accepted_after_repair',
                    decision='accept_after_repair',
                    details={'target_slot_ids': repair_outcome.get('target_slot_ids', [])},
                )
            return final_html
        except ValidationFailedError as exc:
            repaired_html = None
            if not unit_mode:
                try:
                    repaired_html = await self._repair_missing_translation_units(
                        source_html,
                        marked_segmented_text,
                        cleaned_response,
                        chapter_path,
                        log_prefix,
                        restore_source_html=restore_source_html,
                        provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                    )
                except RequestBudgetExceededError as budget_exc:
                    budget_exc.recovery_checkpoint = {'mode': 'local_repair', 'partial_translation': cleaned_response}
                    raise
            if repaired_html is not None:
                if diagnostics:
                    diagnostics.record_text_artifact('response.accepted.txt', repaired_html, translation_call_id)
                    diagnostics.annotate_api_call(
                        translation_call_id,
                        stage='translation_validation',
                        status='accepted_after_missing_unit_repair',
                        reason=str(exc),
                        decision='accept_after_missing_unit_repair',
                    )
                return repaired_html
            if diagnostics:
                diagnostics.annotate_api_call(
                    translation_call_id,
                    stage='translation_validation',
                    status='rejected',
                    reason=str(exc),
                    decision='bounded_recovery',
                )
            setattr(exc, 'diagnostic_call_id', translation_call_id)
            raise
        if diagnostics:
            diagnostics.record_text_artifact('response.accepted.txt', final_html, translation_call_id)
            diagnostics.annotate_api_call(
                translation_call_id,
                stage='translation_validation',
                status='accepted',
                decision='accept',
            )
        return final_html


    def _finalize_response(self, source_html, translated_html, log_prefix, marked_segmented_text=None, chapter_path=None, restore_source_html=None, tseg_diagnostic=True, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None, repaired_unit_ids=None, coverage_map=None):
        # Требует доказанный TSEG mapping, затем валидирует source-owned DOM и deterministic gates перед публикацией.
        provider_prepared = prepare_provider_chunk(source_html, self.worker.prompt_builder)
        if marked_segmented_text is None:
            marked_segmented_text = provider_prepared.marked_source_html
        original_with_placeholders = provider_prepared.content_with_placeholders
        accumulated_text = clean_html_content(translated_html, is_html=True)
        marker_alignment = analyze_translation_unit_alignment(original_with_placeholders, accumulated_text)
        if marker_alignment['marker_repair'].get('changed'):
            self.worker._post_event('log_message', {
                'message': f"[TSEG-SALVAGE] {log_prefix}: marker IDs восстановлены Python-ом ({marker_alignment['marker_repair']['kind']}); новый API-запрос не нужен."
            })
        source_without_tseg = strip_translation_unit_markers(original_with_placeholders)
        translated_without_tseg = strip_translation_unit_markers(accumulated_text)
        if tseg_diagnostic:
            tseg_complete, tseg_reason = validate_translation_completeness(original_with_placeholders, accumulated_text)
            if not tseg_complete:
                rebuilt = rebuild_source_dom_from_complete_tsegs(original_with_placeholders, accumulated_text)
                if rebuilt is not None:
                    accumulated_text = rebuilt
                    translated_without_tseg = strip_translation_unit_markers(rebuilt)
                    self.worker._post_event('log_message', {
                        'message': f"[TSEG-SALVAGE] {log_prefix}: {tseg_reason}; raw anchors доказаны, перевод наложен на исходный DOM без нового API-запроса."
                    })
                else:
                    provisional_complete, _ = validate_chunk_completeness(source_without_tseg, translated_without_tseg)
                    if not provisional_complete or re.search(r'TSEG_\d{6}', translated_without_tseg):
                        raise ValidationFailedError(f"Неполный перевод chunk: {tseg_reason}")
                    self.worker._post_event('log_message', {
                        'message': f"[TSEG-WARN] {log_prefix}: {tseg_reason}; marker поврежден, но source/target DOM slots доказанно полны."
                    })
        is_complete, completeness_reason = validate_chunk_completeness(source_without_tseg, translated_without_tseg)
        if not is_complete:
            rebuilt = rebuild_source_dom_from_complete_tsegs(original_with_placeholders, accumulated_text)
            if rebuilt is None:
                raise ValidationFailedError(f"Неполный перевод chunk: {completeness_reason}")
            rebuilt_without_tseg = strip_translation_unit_markers(rebuilt)
            rebuilt_complete, rebuilt_reason = validate_chunk_completeness(source_without_tseg, rebuilt_without_tseg)
            if not rebuilt_complete:
                raise ValidationFailedError(f"DOM-salvage не доказал полноту chunk: {rebuilt_reason}")
            accumulated_text = rebuilt
            translated_without_tseg = rebuilt_without_tseg
            self.worker._post_event('log_message', {
                'message': f"[DOM-SALVAGE] {log_prefix}: {completeness_reason}; все TSEG доказаны, перевод наложен на исходный DOM без нового API-запроса."
            })
        gate_findings = run_translation_gates(
            source_without_tseg,
            translated_without_tseg,
            context_manager=getattr(self.worker, 'context_manager', None),
            current_chapters_list=[chapter_path] if chapter_path else None,
            alignment_proven=(coverage_matches_render_domain_contract(coverage_map) if coverage_map is not None else None),
        )
        self._emit_advisory_gate_findings(gate_findings, log_prefix)
        gate_error = blocking_gate_message(gate_findings)
        if gate_error:
            raise DeterministicGateRepairRequiredError(
                f"Детерминированный QA не пройден: {gate_error}",
                translated_without_tseg,
                gate_findings,
                marked_translated_html=accumulated_text,
            )
        if not getattr(self.worker, "force_accept", False):
            is_valid, reason, validated_chunk = validate_html_structure(source_without_tseg, translated_without_tseg)
            if not is_valid:
                raise ValidationFailedError(f"Финальный текст не прошел валидацию: {reason}")
            translated_without_tseg = validated_chunk
        marked_final_html = rebuild_source_dom_from_complete_tsegs(original_with_placeholders, accumulated_text) or accumulated_text
        marked_restored_html = self.worker.response_parser._restore_media_from_placeholders(
            translated_content=marked_final_html,
            original_content_for_map_building=restore_source_html or source_html,
            prepared_provider=provider_prepared,
        )
        source_owned_provenance = self._unit_json_mode_enabled()
        if apply_prettify and not source_owned_provenance:
            marked_restored_html = prettify_html(marked_restored_html)
        if provenance_sink is not None:
            provenance_source = original_with_placeholders if source_owned_provenance else marked_segmented_text
            provenance_target = marked_final_html if source_owned_provenance else marked_restored_html
            provenance = build_coverage_provenance(coverage_map, document_id, source_unit_ids=source_unit_ids) if coverage_map is not None else build_translation_provenance(
                provenance_source, provenance_target, document_id,
                source_unit_offset=source_unit_offset, source_unit_ids=source_unit_ids,
                marker_repair_report=marker_alignment['marker_repair'],
                repaired_unit_ids=set(repaired_unit_ids or ()),
                allow_positional_fallback=True,
            )
            if document_id:
                expected_source_ids = set(source_unit_ids) if source_unit_ids is not None else {
                    f'{document_id}:{source_unit_offset + index:06d}' for index in range(len(marker_alignment['expected_order']))
                }
                actual_source_ids = {item['source_unit_id'] for item in provenance}
                if actual_source_ids != expected_source_ids:
                    missing = sorted(expected_source_ids - actual_source_ids)
                    raise ValidationFailedError(f"Translation provenance неполон; отсутствуют source units: {missing[:8]}.")
            if isinstance(provenance_sink, list):
                provenance_sink.extend(provenance)
            else:
                for item in provenance:
                    key = item['source_unit_id'] if item['source_unit_id'] not in provenance_sink else f"{item['source_unit_id']}:{item['target_fragment_id']}"
                    provenance_sink[key] = item
        final_restored_html = clean_translation_output_artifacts(strip_translation_unit_markers(marked_restored_html))
        if apply_prettify and source_owned_provenance:
            final_restored_html = prettify_translation_html(final_restored_html, source_html=source_html)
        if not final_restored_html or not final_restored_html.strip():
            raise ValidationFailedError("API вернуло пустой chunk после очистки и восстановления.")
        return final_restored_html

