from __future__ import annotations

from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import MIN_CHUNK_SLOT_RATIO_SOURCE_CHARS
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import MIN_CHUNK_SLOT_TRANSLATION_RATIO
from full_cycle_app.translation.gemini.core.translation_units import RenderDebt
from full_cycle_app.translation.gemini.api.errors import RequestBudgetExceededError
from full_cycle_app.translation.gemini.api.errors import TranslationDebtDeferredError
from full_cycle_app.translation.gemini.api.errors import TranslationValidationRecoveryExhaustedError
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.core.translation_units import apply_debt_segments
from full_cycle_app.translation.gemini.core.translation_units import build_missing_debts
from full_cycle_app.translation.gemini.core.translation_units import build_render_plan
from full_cycle_app.translation.gemini.core.translation_units import build_source_atoms
from full_cycle_app.translation.gemini.core.translation_units import coverage_from_json
from full_cycle_app.translation.gemini.core.translation_units import coverage_to_json
import hashlib
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import is_translation_unit_meaningful
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import merge_retry_translations
from full_cycle_app.translation.gemini.core.translation_units import normalize_coverage_provenance
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk


_COMPLETENESS_STABILIZATION_MAX_ATOMS = 12
_COMPLETENESS_STABILIZATION_MAX_SOURCE_CHARS = 2400
_STRUCTURAL_PHASE_SHIFT_MAX_ATOMS = 12
_STRUCTURAL_PHASE_SHIFT_MAX_SOURCE_CHARS = 2400
_STRUCTURAL_PHASE_SHIFT_MAX_GAP_ATOMS = 1


class CoverageOperations:
    def _legacy_alignment_debts(self, coverage) -> list[RenderDebt]:
        # Переклассифицирует legacy empty-after-neighbor pattern в alignment debt вместо дублирующего missing translation.
        if not coverage.legacy_empty_atom_ids:
            return []
        expected = [atom.atom_id for atom in coverage.atoms]
        atom_by_id = {atom.atom_id: atom for atom in coverage.atoms}
        segment_by_atom = coverage.segment_by_atom()
        empty_set = set(coverage.legacy_empty_atom_ids)
        debts = []
        consumed = set()
        for atom_id in expected:
            if atom_id not in empty_set or atom_id in consumed:
                continue
            index = expected.index(atom_id)
            run = []
            while index < len(expected) and expected[index] in empty_set:
                run.append(expected[index])
                consumed.add(expected[index])
                index += 1
            left_index = expected.index(run[0]) - 1
            left_id = expected[left_index] if left_index >= 0 else None
            left_segment = segment_by_atom.get(left_id) if left_id else None
            if left_segment and len(left_segment.covers) == 1:
                atom_ids = (left_id, *run)
                debts.append(RenderDebt(
                    'alignment', coverage.job_id, tuple(atom_ids), tuple(atom_by_id[value].source_text for value in atom_ids),
                    left_segment.translation, 'legacy_empty_after_translated_neighbor_realign',
                ))
        return debts


    def _coverage_completeness_debts(self, coverage) -> list[RenderDebt]:
        # Переводит доказанно плохой уже покрытый DOM-slot в targeted debt вместо full/chunk retry.
        if not coverage.atoms or coverage.missing_atom_ids:
            return []
        segment_by_atom = coverage.segment_by_atom()
        domains = []
        current_domain = None
        current_atoms = []
        for atom in coverage.atoms:
            domain_id = atom.render_domain_id or f'atom:{atom.atom_id}'
            if current_atoms and domain_id != current_domain:
                domains.append(tuple(current_atoms))
                current_atoms = []
            current_domain = domain_id
            current_atoms.append(atom)
        if current_atoms:
            domains.append(tuple(current_atoms))
        debts = []
        for atoms in domains:
            atom_ids = tuple(atom.atom_id for atom in atoms)
            atom_id_set = set(atom_ids)
            segments = []
            seen_segments = set()
            valid_scope = True
            for atom in atoms:
                segment = segment_by_atom.get(atom.atom_id)
                if segment is None or any(covered not in atom_id_set for covered in segment.covers):
                    valid_scope = False
                    break
                segment_key = (segment.segment_id, tuple(segment.covers))
                if segment_key not in seen_segments:
                    seen_segments.add(segment_key)
                    segments.append(segment)
            if not valid_scope or not segments:
                continue
            source_text = ''.join(atom.source_text for atom in atoms).strip()
            translated_text = ''.join(segment.translation for segment in segments).strip()
            reason = None
            if source_text and not is_translation_unit_meaningful(source_text, translated_text):
                reason = 'covered_render_domain_has_no_meaningful_translation'
            elif (
                len(source_text) >= MIN_CHUNK_SLOT_RATIO_SOURCE_CHARS
                and len(translated_text) < len(source_text) * MIN_CHUNK_SLOT_TRANSLATION_RATIO
            ):
                reason = f'covered_render_domain_too_short:{len(translated_text)}/{len(source_text)}'
            if reason is None:
                continue
            debts.append(RenderDebt(
                'completeness', coverage.job_id, atom_ids, tuple(atom.source_text for atom in atoms),
                translated_text, reason,
            ))
        return debts


    def _coverage_debt_jobs(self, coverage, render_debts: list[RenderDebt], chapter_path: str, root_request_id: str | None = None) -> list[dict]:
        # Собирает non-overlapping MissingDebt/AlignmentDebt jobs с локальным context и provider-lineage для глобального batch queue.
        atom_by_id = {atom.atom_id: atom for atom in coverage.atoms}
        expected = [atom.atom_id for atom in coverage.atoms]
        legacy_alignment = self._legacy_alignment_debts(coverage)
        alignment_atom_ids = {atom_id for debt in legacy_alignment for atom_id in debt.atom_ids}
        debts = list(render_debts) + legacy_alignment
        for debt in build_missing_debts(coverage):
            if debt.atom_ids[0] not in alignment_atom_ids:
                debts.append(debt)
        # Completeness repair запускается только после структурного debt, чтобы не создавать перекрывающиеся repairs.
        if not debts:
            debts.extend(self._coverage_completeness_debts(coverage))
        dedup = []
        seen = set()
        segment_by_atom = coverage.segment_by_atom()
        expected_index = {atom_id: index for index, atom_id in enumerate(expected)}
        phase_shift_windows = {}

        def target_for_atom_window(atom_ids: list[str]) -> str:
            # Собирает текущий target окна ровно один раз на segment; missing atoms просто не добавляют text.
            parts = []
            seen_segments = set()
            for atom_id in atom_ids:
                segment = segment_by_atom.get(atom_id)
                if segment is None:
                    continue
                key = (segment.segment_id, tuple(segment.covers), segment.translation)
                if key in seen_segments:
                    continue
                seen_segments.add(key)
                text = str(segment.translation or '').strip()
                if text:
                    parts.append(text)
            return '\n'.join(parts)

        def coalesce_structural_phase_shift_debts(items: list[RenderDebt]) -> list[RenderDebt]:
            # Близкие alignment/missing debts делают одним editable window. Это лечит observed phase shift,
            # где независимый repair одного DOM atom повторяет смысл, уже унесенный в соседний atom.
            structural = [item for item in items if item.debt_kind in {'alignment', 'missing'}]
            others = [item for item in items if item.debt_kind not in {'alignment', 'missing'}]
            if len(structural) < 2:
                return items
            structural.sort(key=lambda item: min(expected_index.get(atom_id, 10**9) for atom_id in item.atom_ids))
            output = []
            cluster = []

            def cluster_bounds(values: list[RenderDebt]):
                positions = [expected_index[atom_id] for item in values for atom_id in item.atom_ids if atom_id in expected_index]
                return min(positions), max(positions)

            def cluster_fits(values: list[RenderDebt]) -> bool:
                left, right = cluster_bounds(values)
                atom_ids = expected[left:right + 1]
                if len(atom_ids) > _STRUCTURAL_PHASE_SHIFT_MAX_ATOMS:
                    return False
                source_chars = sum(len(atom_by_id[atom_id].source_text) for atom_id in atom_ids)
                return source_chars <= _STRUCTURAL_PHASE_SHIFT_MAX_SOURCE_CHARS

            def flush(values: list[RenderDebt]):
                if not values:
                    return
                if len(values) == 1:
                    output.append(values[0])
                    return
                left, right = cluster_bounds(values)
                atom_ids = list(expected[left:right + 1])
                original_ids = {atom_id for item in values for atom_id in item.atom_ids}
                current_translation = target_for_atom_window(atom_ids)
                if not current_translation:
                    current_translation = '\n'.join(
                        str(item.current_translation or '').strip() for item in values if str(item.current_translation or '').strip()
                    )
                merged = RenderDebt(
                    'alignment', coverage.job_id, tuple(atom_ids),
                    tuple(atom_by_id[atom_id].source_text for atom_id in atom_ids),
                    current_translation, 'clustered_structural_phase_shift_window',
                )
                output.append(merged)
                phase_shift_windows[('alignment', tuple(atom_ids))] = {
                    'strategy': 'bounded_structural_phase_shift_window',
                    'source_debts': [
                        {
                            'debt_kind': item.debt_kind,
                            'atom_ids': [str(atom_id) for atom_id in item.atom_ids],
                            'reason': str(item.reason or ''),
                        }
                        for item in values
                    ],
                    'added_atom_ids': [atom_id for atom_id in atom_ids if atom_id not in original_ids],
                    'max_gap_atoms': _STRUCTURAL_PHASE_SHIFT_MAX_GAP_ATOMS,
                    'max_atoms': _STRUCTURAL_PHASE_SHIFT_MAX_ATOMS,
                    'max_source_chars': _STRUCTURAL_PHASE_SHIFT_MAX_SOURCE_CHARS,
                }

            for item in structural:
                if not cluster:
                    cluster = [item]
                    continue
                _, current_right = cluster_bounds(cluster)
                next_left, _ = cluster_bounds([item])
                gap = next_left - current_right - 1
                candidate = [*cluster, item]
                if gap <= _STRUCTURAL_PHASE_SHIFT_MAX_GAP_ATOMS and cluster_fits(candidate):
                    cluster = candidate
                else:
                    flush(cluster)
                    cluster = [item]
            flush(cluster)
            combined = [*others, *output]
            combined.sort(key=lambda item: min(expected_index.get(atom_id, 10**9) for atom_id in item.atom_ids))
            return combined

        debts = coalesce_structural_phase_shift_debts(debts)
        debt_scopes = [set(item.atom_ids) for item in debts]

        def segment_context_at(index: int, forbidden_scope: set[str]):
            # Материализует полный соседний target segment, чтобы adaptive alignment никогда не отрезал половину many-to-one scope.
            if index < 0 or index >= len(expected):
                return None
            neighbor_id = expected[index]
            segment = segment_by_atom.get(neighbor_id)
            if segment is None or forbidden_scope.intersection(segment.covers):
                return None
            segment_cover_set = set(segment.covers)
            segment_ids = [atom_id for atom_id in expected if atom_id in segment_cover_set]
            if not segment_ids or len(segment_ids) != len(segment_cover_set):
                return None
            if any(atom_id not in atom_by_id for atom_id in segment_ids):
                return None
            target = str(segment.translation or '')
            if not target.strip():
                return None
            return {
                'atom_ids': segment_ids,
                'source_texts': [atom_by_id[atom_id].source_text for atom_id in segment_ids],
                'target_translation': target,
            }

        def current_target_for_scope(atom_ids: list[str]) -> str:
            # Собирает target ровно один раз на segment, даже если segment покрывает несколько atoms.
            ordered_segments = []
            seen_segments = set()
            for atom_id in atom_ids:
                segment = segment_by_atom.get(atom_id)
                if segment is None:
                    continue
                segment_key = (segment.segment_id, tuple(segment.covers), segment.translation)
                if segment_key in seen_segments:
                    continue
                seen_segments.add(segment_key)
                ordered_segments.append(segment)
            return '\n'.join(str(segment.translation or '').strip() for segment in ordered_segments if str(segment.translation or '').strip())

        def completeness_stabilization_candidates(debt: RenderDebt, repair_scope: set[str], left_index: int, right_index: int):
            # После доказанного completeness failure перепереводит узкий neighbor window целиком.
            # Это предотвращает наблюдавшуюся цепочку shift -> repair -> новый соседний shift (глава 135),
            # не превращая обычный успешный translation в дополнительный rewrite.
            reason = str(debt.reason or '')
            if debt.debt_kind != 'completeness' or len(debts) != 1:
                return None, None
            if not (
                reason == 'adjacent_target_contamination_suspected'
                or reason.startswith('covered_render_domain_too_short:')
                or reason == 'covered_render_domain_has_no_meaningful_translation'
            ):
                return None, None
            left = segment_context_at(left_index, repair_scope)
            right = segment_context_at(right_index, repair_scope)
            base_ids = list(debt.atom_ids)

            def fits(extra_candidates) -> bool:
                ids = list(base_ids)
                for candidate in extra_candidates:
                    if candidate:
                        ids.extend(candidate['atom_ids'])
                if len(ids) != len(set(ids)) or len(ids) > _COMPLETENESS_STABILIZATION_MAX_ATOMS:
                    return False
                source_chars = sum(len(atom_by_id[atom_id].source_text) for atom_id in ids if atom_id in atom_by_id)
                return source_chars <= _COMPLETENESS_STABILIZATION_MAX_SOURCE_CHARS

            if left and right and fits((left, right)):
                return left, right
            # При cap сначала сохраняем правую границу: forward semantic shift после many-to-one
            # в реальном run проявлялся именно в следующем target segment.
            if right and fits((right,)):
                return None, right
            if left and fits((left,)):
                return left, None
            return None, None

        for debt_index, debt in enumerate(debts):
            signature = (debt.debt_kind, tuple(debt.atom_ids))
            if signature in seen:
                continue
            seen.add(signature)
            original_atom_ids = [str(atom_id) for atom_id in debt.atom_ids]
            original_scope = set(original_atom_ids)
            positions = [expected_index[atom_id] for atom_id in original_atom_ids]
            left_index = min(positions) - 1
            right_index = max(positions) + 1
            effective_atom_ids = list(original_atom_ids)
            stabilization_window = None

            stabilization_left, stabilization_right = completeness_stabilization_candidates(
                debt, original_scope, left_index, right_index
            )
            if stabilization_left or stabilization_right:
                effective_atom_ids = []
                if stabilization_left:
                    effective_atom_ids.extend(stabilization_left['atom_ids'])
                effective_atom_ids.extend(original_atom_ids)
                if stabilization_right:
                    effective_atom_ids.extend(stabilization_right['atom_ids'])
                added_atom_ids = [atom_id for atom_id in effective_atom_ids if atom_id not in original_scope]
                stabilization_window = {
                    'strategy': 'bounded_neighbor_retranslation',
                    'trigger_reason': str(debt.reason or ''),
                    'original_atom_ids': original_atom_ids,
                    'added_atom_ids': added_atom_ids,
                    'max_atoms': _COMPLETENESS_STABILIZATION_MAX_ATOMS,
                    'max_source_chars': _COMPLETENESS_STABILIZATION_MAX_SOURCE_CHARS,
                }

            positions = [expected_index[atom_id] for atom_id in effective_atom_ids]
            left_index = min(positions) - 1
            right_index = max(positions) + 1
            repair_scope = set(effective_atom_ids)

            def target_context_at(index):
                if index < 0 or index >= len(expected):
                    return ''
                neighbor_id = expected[index]
                segment = segment_by_atom.get(neighbor_id)
                # Контекст должен быть read-only и строго вне repair scope. Many-to-one, пересекающий debt, не показываем.
                if segment is None or repair_scope.intersection(segment.covers):
                    return ''
                return str(segment.translation or '')

            left_source_context = atom_by_id[expected[left_index]].source_text if left_index >= 0 else ''
            right_source_context = atom_by_id[expected[right_index]].source_text if right_index < len(expected) else ''
            effective_source_texts = [atom_by_id[atom_id].source_text for atom_id in effective_atom_ids]
            effective_translation = (
                current_target_for_scope(effective_atom_ids)
                if stabilization_window is not None
                else debt.current_translation
            )
            segment_origins = []
            for atom_id in effective_atom_ids:
                segment = segment_by_atom.get(atom_id)
                segment_origins.append(str(segment.origin) if segment is not None else 'missing')
            payload = {
                'debt_kind': debt.debt_kind,
                'atom_ids': effective_atom_ids,
                'source_texts': effective_source_texts,
                'render_domain_ids': [atom_by_id[atom_id].render_domain_id for atom_id in effective_atom_ids],
                'source_lengths': [len(value) for value in effective_source_texts],
                'current_translation': effective_translation,
                'current_translation_length': len(str(effective_translation or '')),
                'segment_origins': segment_origins,
                'reason': debt.reason,
                # Legacy names оставлены для совместимости snapshot; новые поля дают bilingual neighbor context.
                'left_context': left_source_context,
                'right_context': right_source_context,
                'left_source_context': left_source_context,
                'left_target_context': target_context_at(left_index),
                'right_source_context': right_source_context,
                'right_target_context': target_context_at(right_index),
                'root_request_id': root_request_id,
            }
            if stabilization_window is not None:
                payload['completeness_stabilization'] = stabilization_window
            phase_shift_window = phase_shift_windows.get((debt.debt_kind, tuple(original_atom_ids)))
            if phase_shift_window is not None:
                payload['phase_shift_window'] = phase_shift_window

            if debt.debt_kind in {'alignment', 'missing'}:
                # CONTEXT_ECHO означает, что нужный target физически лежит за текущей editable-границей.
                # Сохраняем точные соседние segment scopes заранее; по числовым atom_id на retry ничего не угадываем.
                # Для missing это позволяет не гонять тот же узкий repair, а один раз сделать соседний segment editable.
                occupied_by_other_debts = set().union(*(scope for index, scope in enumerate(debt_scopes) if index != debt_index)) if len(debt_scopes) > 1 else set()
                left_candidate = segment_context_at(left_index, repair_scope)
                right_candidate = segment_context_at(right_index, repair_scope)
                if left_candidate and occupied_by_other_debts.intersection(left_candidate['atom_ids']):
                    left_candidate = None
                if right_candidate and occupied_by_other_debts.intersection(right_candidate['atom_ids']):
                    right_candidate = None
                if left_candidate and right_candidate and set(left_candidate['atom_ids']).intersection(right_candidate['atom_ids']):
                    # Один и тот же many-to-one segment с двух сторон нельзя безопасно включить как две независимые границы.
                    right_candidate = None

                expanded_scope = set(repair_scope)
                for candidate in (left_candidate, right_candidate):
                    if candidate:
                        expanded_scope.update(candidate['atom_ids'])
                if expanded_scope != repair_scope:
                    expanded_positions = [expected_index[atom_id] for atom_id in expanded_scope]
                    outer_left = segment_context_at(min(expanded_positions) - 1, expanded_scope)
                    outer_right = segment_context_at(max(expanded_positions) + 1, expanded_scope)
                    expansion = {
                        'left': left_candidate,
                        'right': right_candidate,
                        'outer_left_source_context': ''.join(outer_left['source_texts']) if outer_left else '',
                        'outer_left_target_context': outer_left['target_translation'] if outer_left else '',
                        'outer_right_source_context': ''.join(outer_right['source_texts']) if outer_right else '',
                        'outer_right_target_context': outer_right['target_translation'] if outer_right else '',
                    }
                    payload['alignment_expansion' if debt.debt_kind == 'alignment' else 'missing_expansion'] = expansion

            dedup.append({
                'debt_kind': debt.debt_kind,
                'job_id': coverage.job_id,
                'chapter_path': chapter_path,
                'payload': payload,
            })
        return dedup


    def _defer_coverage_debts(
        self, coverage, debts: list[dict], chapter_path: str, root_request_id: str | None = None,
        *, source_html: str | None = None, log_prefix: str = '', source_unit_ids=None,
        source_unit_offset: int = 0, apply_prettify: bool = False,
    ):
        # Внутри split только возвращает leaf-owned state; parent task переводится в held один раз после обхода siblings.
        if not debts:
            return False
        split_context = getattr(self, '_active_split_context', None)
        if split_context is not None:
            split_context['debts'].extend(debts)
            leaf_state = {
                'kind': 'deferred_leaf',
                'source_html': source_html or '',
                'coverage': coverage_to_json(coverage),
                'job_id': coverage.job_id,
                'log_prefix': log_prefix,
                'source_unit_ids': list(source_unit_ids) if source_unit_ids is not None else None,
                'source_unit_offset': int(source_unit_offset or 0),
                'apply_prettify': bool(apply_prettify),
                'root_request_id': root_request_id,
            }
            raise TranslationDebtDeferredError(leaf_state=leaf_state)
        task_info = getattr(self, '_task_info', None)
        task_manager = getattr(self.worker, 'task_manager', None)
        defer = getattr(task_manager, 'defer_task_for_translation_debt', None)
        if not task_info or not callable(defer):
            return False
        checkpoint = {'mode': 'coverage_v2', 'coverage': coverage_to_json(coverage), 'root_request_id': root_request_id}
        debt_ids = defer(str(getattr(self.worker, 'worker_id', 'worker')), task_info, checkpoint, debts)
        if not debt_ids:
            return False
        reason_counts = {}
        for item in debts:
            payload = item.get('payload') or {}
            label = f"{item.get('debt_kind') or 'unknown'}:{payload.get('reason') or 'unknown'}"
            reason_counts[label] = reason_counts.get(label, 0) + 1
        reason_summary = ', '.join(f'{key}={value}' for key, value in sorted(reason_counts.items()))
        self.worker._post_event('log_message', {
            'message': (
                f"[COVERAGE-DEBT] {chapter_path}: deferred jobs={len(debt_ids)}; reasons={reason_summary or 'n/a'}; "
                'новый repair запрос сейчас не расходуется.'
            )
        })
        raise TranslationDebtDeferredError()


    def _resume_coverage_v2(self, source_html, chapter_path, log_prefix, checkpoint, restore_source_html=None, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None):
        # Восстанавливает coverage checkpoint + batched debt results и финализирует главу полностью локально без нового translation call.
        provider_prepared = prepare_provider_chunk(source_html, self.worker.prompt_builder)
        marked_segmented_text = provider_prepared.marked_source_html
        content_with_placeholders = provider_prepared.content_with_placeholders
        source_units = [dict(item) for item in provider_prepared.provider_units]
        if len(source_units) != provider_prepared.unit_count:
            raise ValidationFailedError('Coverage-v2 checkpoint не смог восстановить canonical source atoms.')
        if source_unit_ids is not None and len(source_unit_ids) != len(source_units):
            raise ValidationFailedError('Coverage-v2 checkpoint source_unit_ids не покрывают canonical source atoms.')
        atoms = build_source_atoms(source_units, job_id=str((checkpoint.get('coverage') or {}).get('job_id') or 'j0'), chapter_id=chapter_path, source_unit_ids=source_unit_ids)
        coverage = coverage_from_json(checkpoint.get('coverage') or {}, atoms)
        task_info = getattr(self, '_task_info', None)
        debt_results = {'completed': [], 'failed': [], 'total': 0}
        getter = getattr(getattr(self.worker, 'task_manager', None), 'get_translation_debt_results', None)
        if task_info and callable(getter):
            debt_results = getter(task_info[0])
        failed_for_job = [item for item in debt_results.get('failed', []) if str(item.get('job_id') or coverage.job_id) == coverage.job_id]
        if failed_for_job:
            sample = ', '.join(item['debt_id'] for item in failed_for_job[:4])
            raise TranslationValidationRecoveryExhaustedError(f'Coverage debt исчерпал bounded repair: {sample}.')
        completed_for_job = [item for item in debt_results.get('completed', []) if str(item.get('job_id') or coverage.job_id) == coverage.job_id]
        if completed_for_job:
            coverage = apply_debt_segments(coverage, completed_for_job)
        render_plan = build_render_plan(content_with_placeholders, coverage)
        root_request_id = checkpoint.get('root_request_id')
        debts = self._coverage_debt_jobs(coverage, render_plan.debts, chapter_path, root_request_id=root_request_id)
        if debts:
            completed_completeness_scopes = {
                tuple(str(value) for value in (item.get('payload') or {}).get('atom_ids') or ())
                for item in completed_for_job
                if str((item.get('payload') or {}).get('debt_kind') or '') == 'completeness'
            }
            repeated = [
                debt for debt in debts
                if debt.get('debt_kind') == 'completeness'
                and tuple(str(value) for value in (debt.get('payload') or {}).get('atom_ids') or ()) in completed_completeness_scopes
            ]
            if repeated:
                sample = ', '.join('/'.join((item.get('payload') or {}).get('atom_ids') or ()) for item in repeated[:4])
                raise TranslationValidationRecoveryExhaustedError(
                    f'Completeness debt остался неполным после targeted repair: {sample}.'
                )
            self._defer_coverage_debts(coverage, debts, chapter_path, root_request_id=root_request_id)
            raise ValidationFailedError('Coverage-v2 resume содержит unresolved debt без task defer authority.')
        if render_plan.rendered_html is None:
            raise ValidationFailedError('Coverage-v2 resume не построил renderable source-owned DOM.')
        return self._finalize_response(
            source_html, render_plan.rendered_html, log_prefix, marked_segmented_text=marked_segmented_text,
            chapter_path=chapter_path, restore_source_html=restore_source_html, tseg_diagnostic=False,
            provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset,
            apply_prettify=apply_prettify, source_unit_ids=source_unit_ids, coverage_map=coverage,
        )


    def _coverage_job_id(self, chapter_path: str, log_prefix: str) -> str:
        # Дает каждому split leaf стабильный job_id; обычный unsplit вызов сохраняет legacy j0.
        if '.L1' not in log_prefix and '.R1' not in log_prefix:
            return 'j0'
        digest = hashlib.sha256(f'{chapter_path}|{log_prefix}'.encode('utf-8')).hexdigest()[:16]
        return f'leaf-{digest}'


    def _split_tree_has_deferred(self, node: dict | None) -> bool:
        # Проверяет наличие leaf debt в serializable split tree.
        if not isinstance(node, dict):
            return False
        if node.get('kind') in {'deferred_leaf', 'opaque_deferred'}:
            return True
        return self._split_tree_has_deferred(node.get('left')) or self._split_tree_has_deferred(node.get('right'))


    def _persist_split_debt_tree(self, tree: dict, chapter_path: str) -> bool:
        # Атомарно сохраняет один parent-level split checkpoint после того, как все независимые siblings уже обработаны.
        context = getattr(self, '_active_split_context', None) or {}
        debts = list(context.get('debts') or ())
        task_info = getattr(self, '_task_info', None)
        task_manager = getattr(self.worker, 'task_manager', None)
        defer = getattr(task_manager, 'defer_task_for_translation_debt', None)
        if not debts or not task_info or not callable(defer):
            return False
        checkpoint = {'mode': 'split_v2', 'schema_version': 2, 'tree': tree}
        debt_ids = defer(str(getattr(self.worker, 'worker_id', 'worker')), task_info, checkpoint, debts)
        if not debt_ids:
            return False
        self.worker._post_event('log_message', {
            'message': f'[SPLIT-DEBT] {chapter_path}: siblings завершены/зафиксированы; durable leaf jobs={len(debt_ids)}.'
        })
        return True


    async def _resume_split_v2(
        self, source_html, chapter_path, log_prefix, checkpoint, *, restore_source_html=None, provenance_sink=None,
        document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None, use_stream=False,
    ):
        # Восстанавливает каждый leaf в exact scope и сохраняет обновленный tree при новом debt/RPD внутри pending sibling.
        task_info = getattr(self, '_task_info', None)
        getter = getattr(getattr(self.worker, 'task_manager', None), 'get_translation_debt_results', None)
        debt_results = getter(task_info[0]) if task_info and callable(getter) else {'completed': [], 'failed': [], 'total': 0}
        owns_context = getattr(self, '_active_split_context', None) is None
        if owns_context:
            self._active_split_context = {'debts': []}
        def complete_node(node: dict, translated_html: str, provenance: list[dict]) -> None:
            # Заменяет pending/deferred leaf на immutable paid result для следующего resume без повторного provider call.
            preserved = {
                'source_html': str(node.get('source_html') or ''),
                'log_prefix': str(node.get('log_prefix') or log_prefix),
                'source_unit_ids': node.get('source_unit_ids'),
                'source_unit_offset': int(node.get('source_unit_offset') or 0),
                'apply_prettify': bool(node.get('apply_prettify')),
            }
            node.clear()
            node.update({
                'kind': 'complete_leaf', 'translated_html': translated_html,
                'provenance': normalize_coverage_provenance(provenance, document_id), 'provenance_version': 2, **preserved,
            })
        async def resume_node(node: dict):
            # Возвращает (html, deferred_error, budget_error), продолжая независимый sibling после leaf debt.
            kind = node.get('kind') if isinstance(node, dict) else None
            if kind == 'complete_leaf':
                normalized_provenance = normalize_coverage_provenance(node.get('provenance'), document_id)
                node['provenance'] = normalized_provenance
                node['provenance_version'] = 2
                if provenance_sink is not None:
                    provenance_sink.extend(normalized_provenance)
                return str(node.get('translated_html') or ''), None, None
            if kind == 'pending_leaf':
                provenance_start = len(provenance_sink) if provenance_sink is not None else 0
                try:
                    translated = await self.translate_complete_content(
                        str(node.get('source_html') or ''), chapter_path, str(node.get('log_prefix') or log_prefix), use_stream,
                        provenance_sink=provenance_sink, document_id=document_id,
                        source_unit_offset=int(node.get('source_unit_offset') or 0), apply_prettify=bool(node.get('apply_prettify')),
                        source_unit_ids=node.get('source_unit_ids'), coverage_job_id=str(node.get('job_id') or 'j0'),
                    )
                    leaf_provenance = list(provenance_sink[provenance_start:]) if provenance_sink is not None else []
                    complete_node(node, translated, leaf_provenance)
                    return translated, None, None
                except TranslationDebtDeferredError as exc:
                    replacement = getattr(exc, 'split_tree', None) or getattr(exc, 'leaf_state', None)
                    if not isinstance(replacement, dict):
                        replacement = {'kind': 'opaque_deferred', 'log_prefix': str(node.get('log_prefix') or log_prefix)}
                    node.clear()
                    node.update(replacement)
                    return None, exc, None
                except RequestBudgetExceededError as exc:
                    nested = getattr(exc, 'recovery_checkpoint', None)
                    if isinstance(nested, dict) and nested.get('mode') == 'split_v2' and isinstance(nested.get('tree'), dict):
                        node.clear()
                        node.update(nested['tree'])
                    return None, None, exc
            if kind == 'deferred_leaf':
                leaf_source = str(node.get('source_html') or '')
                provider_prepared = prepare_provider_chunk(leaf_source, self.worker.prompt_builder)
                marked = provider_prepared.marked_source_html
                placeholders = provider_prepared.content_with_placeholders
                units = [dict(item) for item in provider_prepared.provider_units]
                leaf_source_ids = node.get('source_unit_ids')
                if leaf_source_ids is not None and len(leaf_source_ids) != len(units):
                    raise ValidationFailedError('Split checkpoint source_unit_ids не совпадают с leaf atoms.')
                job_id = str(node.get('job_id') or (node.get('coverage') or {}).get('job_id') or 'j0')
                atoms = build_source_atoms(units, job_id=job_id, chapter_id=chapter_path, source_unit_ids=leaf_source_ids)
                coverage = coverage_from_json(node.get('coverage') or {}, atoms)
                failed = [item for item in debt_results.get('failed', []) if str(item.get('job_id') or '') == job_id]
                if failed:
                    sample = ', '.join(str(item.get('debt_id')) for item in failed[:4])
                    raise ValidationFailedError(f'Split leaf debt исчерпал bounded repair: {sample}.')
                completed = [item for item in debt_results.get('completed', []) if str(item.get('job_id') or '') == job_id]
                if completed:
                    coverage = apply_debt_segments(coverage, completed)
                render_plan = build_render_plan(placeholders, coverage)
                if render_plan.debts or coverage.missing_atom_ids or render_plan.rendered_html is None:
                    raise ValidationFailedError(f'Split leaf {job_id} остается неполным после terminal debt results.')
                provenance_start = len(provenance_sink) if provenance_sink is not None else 0
                translated = self._finalize_response(
                    leaf_source, render_plan.rendered_html, str(node.get('log_prefix') or log_prefix),
                    marked_segmented_text=marked, chapter_path=chapter_path, restore_source_html=restore_source_html,
                    tseg_diagnostic=False, provenance_sink=provenance_sink, document_id=document_id,
                    source_unit_offset=int(node.get('source_unit_offset') or 0),
                    apply_prettify=bool(node.get('apply_prettify')), source_unit_ids=leaf_source_ids, coverage_map=coverage,
                )
                leaf_provenance = list(provenance_sink[provenance_start:]) if provenance_sink is not None else []
                complete_node(node, translated, leaf_provenance)
                return translated, None, None
            if kind == 'branch':
                left_node = node.get('left') or {}
                right_node = node.get('right') or {}
                left_html, left_deferred, left_budget = await resume_node(left_node)
                if left_budget is not None and left_deferred is None:
                    right_html, right_deferred, right_budget = None, None, None
                else:
                    right_html, right_deferred, right_budget = await resume_node(right_node)
                deferred = left_deferred or right_deferred
                budget = left_budget or right_budget
                if left_html is not None and right_html is not None and deferred is None and budget is None:
                    try:
                        return merge_retry_translations(left_html, right_html, tuple(node.get('merge_path') or ())), None, None
                    except ValueError as exc:
                        raise ValidationFailedError(f'Не удалось собрать split_v2 checkpoint: {exc}') from exc
                return None, deferred, budget
            raise ValidationFailedError(f'Неизвестный split checkpoint node: {kind!r}.')
        tree = checkpoint.get('tree') if isinstance(checkpoint, dict) else None
        if not isinstance(tree, dict):
            raise ValidationFailedError('Split-v2 checkpoint не содержит tree.')
        try:
            translated, deferred_error, budget_error = await resume_node(tree)
            if deferred_error is not None:
                if owns_context and self._split_tree_has_deferred(tree):
                    self._persist_split_debt_tree(tree, chapter_path)
                # Всегда переносит полный parent tree; leaf-local exception больше не может потерять completed sibling.
                raise TranslationDebtDeferredError(split_tree=tree)
            if budget_error is not None:
                budget_error.recovery_checkpoint = {'mode': 'split_v2', 'schema_version': 2, 'tree': tree}
                raise budget_error
            if translated is None:
                raise ValidationFailedError('Split-v2 resume завершился без результата и без terminal handoff.')
            return translated
        finally:
            if owns_context:
                self._active_split_context = None

