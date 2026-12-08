from __future__ import annotations

from .constants import TERM_FORM_DECISIONS
from .review_helpers import _normalize_review_text
from .review_helpers import _review_form_candidate
from .review_helpers import _review_is_entity_note
from .review_helpers import _review_note_allows_inflection
from .review_helpers import _review_phrase_candidate
from contextlib import closing
import time
import unicodedata


class TerminologyOperations:
    def set_project_term_form_decision(self, source_term: str, canonical_target: str, target_form: str, accepted: bool) -> dict:
        # Запоминает project-local решение по форме перевода, не изменяя canonical glossary entry.
        clean_source_term = unicodedata.normalize('NFKC', str(source_term or '')).strip()
        clean_canonical_target = unicodedata.normalize('NFKC', str(canonical_target or '')).strip()
        clean_target_form = unicodedata.normalize('NFKC', str(target_form or '')).strip()
        source_term_key = _normalize_review_text(clean_source_term)
        canonical_target_key = _normalize_review_text(clean_canonical_target)
        target_form_key = _normalize_review_text(clean_target_form)
        if not source_term_key or not canonical_target_key or not target_form_key:
            raise ValueError('Term-form memory требует непустые source term, canonical target и target form.')
        if target_form_key == canonical_target_key:
            raise ValueError('Канонический перевод уже является допустимой формой и не хранится в review-memory.')
        decision = 'accepted' if bool(accepted) else 'rejected'
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    '''INSERT INTO project_term_form_memory
                       (source_term, source_term_key, canonical_target, canonical_target_key,
                        target_form, target_form_key, decision, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(source_term_key, canonical_target_key, target_form_key) DO UPDATE SET
                           source_term = excluded.source_term,
                           canonical_target = excluded.canonical_target,
                           target_form = excluded.target_form,
                           decision = excluded.decision,
                           updated_at = excluded.updated_at''',
                    (
                        clean_source_term, source_term_key, clean_canonical_target, canonical_target_key,
                        clean_target_form, target_form_key, decision, now, now,
                    ),
                )
                row = conn.execute(
                    '''SELECT * FROM project_term_form_memory
                       WHERE source_term_key = ? AND canonical_target_key = ? AND target_form_key = ?''',
                    (source_term_key, canonical_target_key, target_form_key),
                ).fetchone()
        return dict(row)


    def list_project_term_form_memory(self, source_term: str | None = None, canonical_target: str | None = None, decision: str | None = None) -> list[dict]:
        # Возвращает project-local glossary review-memory с optional canonical scope и decision filter.
        if decision is not None and decision not in TERM_FORM_DECISIONS:
            raise ValueError(f'Неизвестное term-form decision: {decision}')
        where = []
        params = []
        if source_term is not None:
            source_term_key = _normalize_review_text(source_term)
            if not source_term_key:
                return []
            where.append('source_term_key = ?')
            params.append(source_term_key)
        if canonical_target is not None:
            canonical_target_key = _normalize_review_text(canonical_target)
            if not canonical_target_key:
                return []
            where.append('canonical_target_key = ?')
            params.append(canonical_target_key)
        if decision is not None:
            where.append('decision = ?')
            params.append(decision)
        sql = 'SELECT * FROM project_term_form_memory'
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY source_term_key, canonical_target_key, target_form_key, term_form_id'
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]


    def get_project_term_forms(self, source_term: str, canonical_target: str) -> dict:
        # Возвращает canonical target и подтвержденные/отклоненные learned forms для будущего term QC.
        canonical_display = unicodedata.normalize('NFKC', str(canonical_target or '')).strip()
        rows = self.list_project_term_form_memory(source_term=source_term, canonical_target=canonical_target)
        return {
            'canonical': canonical_display,
            'accepted': [row['target_form'] for row in rows if row['decision'] == 'accepted'],
            'rejected': [row['target_form'] for row in rows if row['decision'] == 'rejected'],
        }


    def build_alignment_term_qc(self, revision_id: int, glossary: list[dict]) -> dict:
        # Проверяет glossary terms только внутри effective alignment graph с учётом project-local learned forms.
        snapshot = self.build_alignment_review_snapshot(int(revision_id))
        entries = []
        seen_scopes = set()
        for raw in glossary or []:
            source_term = unicodedata.normalize('NFKC', str(raw.get('original') or '')).strip()
            canonical_target = unicodedata.normalize('NFKC', str(raw.get('rus') or raw.get('translation') or '')).strip()
            scope = (_normalize_review_text(source_term), _normalize_review_text(canonical_target))
            if not all(scope) or scope in seen_scopes:
                continue
            seen_scopes.add(scope)
            entries.append({
                'source_term': source_term, 'source_term_key': scope[0],
                'canonical_target': canonical_target, 'canonical_target_key': scope[1],
                'note': str(raw.get('note') or ''),
            })
        if not entries:
            return {'revision_id': int(revision_id), 'issues': [], 'summary': {'total': 0, 'candidate_form': 0, 'missing_term': 0, 'wrong_link': 0, 'unexpected_term': 0}}
        from ..language_tools import GlossaryRegexService
        source_matcher = GlossaryRegexService({entry['source_term']: {} for entry in entries})
        source_terms_by_unit = {
            str(unit['source_unit_id']): source_matcher.find_exact_matches_in_nodes([str(unit.get('source_text') or '')])
            for unit in snapshot.get('source_units', [])
        }
        memory_by_scope = {}
        for row in self.list_project_term_form_memory():
            scope = (row['source_term_key'], row['canonical_target_key'])
            memory_by_scope.setdefault(scope, {'accepted': [], 'rejected': []})[row['decision']].append(row['target_form'])
        entry_by_source = {entry['source_term']: entry for entry in entries}
        form_to_entries = {}
        for entry in entries:
            memory = memory_by_scope.get((entry['source_term_key'], entry['canonical_target_key']), {'accepted': [], 'rejected': []})
            entry['accepted_forms'] = list(memory['accepted'])
            entry['rejected_forms'] = list(memory['rejected'])
            entry['expected_forms'] = [entry['canonical_target'], *entry['accepted_forms']]
            for form in entry['expected_forms']:
                form_to_entries.setdefault(form, []).append(entry)
        target_matcher = GlossaryRegexService({form: {} for form in form_to_entries})
        target_by_id = {str(item['target_fragment_id']): item for item in snapshot.get('target_fragments', [])}
        target_hits = {
            target_id: target_matcher.find_exact_matches_in_nodes([str(item.get('translated_text') or '')])
            for target_id, item in target_by_id.items()
        }
        from ..translation_gates import _contains_canonical_target
        targets_by_source = {}
        sources_by_target = {}
        for edge in snapshot.get('effective_edges', []):
            source_id = str(edge['source_unit_id'])
            target_id = str(edge['target_fragment_id'])
            targets_by_source.setdefault(source_id, set()).add(target_id)
            sources_by_target.setdefault(target_id, set()).add(source_id)
        issues = []
        wrong_link_targets = set()
        for source_id, found_terms in source_terms_by_unit.items():
            if not found_terms:
                continue
            connected_targets = sorted(targets_by_source.get(source_id, set()))
            connected_texts = [str(target_by_id[target_id].get('translated_text') or '') for target_id in connected_targets if target_id in target_by_id]
            connected_hits = set().union(*(target_hits.get(target_id, set()) for target_id in connected_targets)) if connected_targets else set()
            for source_term in sorted(found_terms):
                entry = entry_by_source.get(source_term)
                if entry is None:
                    continue
                expected_forms = set(entry['expected_forms'])
                if connected_hits.intersection(expected_forms):
                    continue
                if _review_note_allows_inflection(entry['note']) and any(
                    _contains_canonical_target(text, entry['canonical_target'], allow_plural='персонаж' not in _normalize_review_text(entry['note']))
                    for text in connected_texts
                ):
                    continue
                blocked = {_normalize_review_text(form) for form in [*entry['expected_forms'], *entry['rejected_forms']]}
                candidate = _review_form_candidate(entry['canonical_target'], connected_texts, blocked)
                if candidate:
                    issues.append({
                        'kind': 'candidate_form', 'severity': 'warning', 'source_term': entry['source_term'],
                        'canonical_target': entry['canonical_target'], 'source_unit_ids': [source_id],
                        'target_fragment_ids': connected_targets, 'candidate_form': candidate,
                        'message': f"Вместо «{entry['canonical_target']}» найдено похожее «{candidate}». Подтвердите форму или отклоните её.",
                    })
                    continue
                elsewhere = sorted(
                    target_id for target_id, hits in target_hits.items()
                    if target_id not in connected_targets and hits.intersection(expected_forms)
                )
                if elsewhere:
                    wrong_link_targets.update((entry['source_term_key'], entry['canonical_target_key'], target_id) for target_id in elsewhere)
                    issues.append({
                        'kind': 'wrong_link', 'severity': 'error', 'source_term': entry['source_term'],
                        'canonical_target': entry['canonical_target'], 'source_unit_ids': [source_id],
                        'target_fragment_ids': elsewhere, 'candidate_form': '',
                        'message': f"Термин «{entry['source_term']}» найден в source, но «{entry['canonical_target']}» находится в другом target fragment.",
                    })
                    continue
                issues.append({
                    'kind': 'missing_term', 'severity': 'error', 'source_term': entry['source_term'],
                    'canonical_target': entry['canonical_target'], 'source_unit_ids': [source_id],
                    'target_fragment_ids': connected_targets, 'candidate_form': '',
                    'message': f"Для source term «{entry['source_term']}» в связанных target fragments не найдено «{entry['canonical_target']}» или подтверждённой формы.",
                })
        for target_id, hits in target_hits.items():
            connected_sources = sorted(sources_by_target.get(target_id, set()))
            for form in sorted(hits):
                for entry in form_to_entries.get(form, []):
                    if (entry['source_term_key'], entry['canonical_target_key'], target_id) in wrong_link_targets:
                        continue
                    if any(entry['source_term'] in source_terms_by_unit.get(source_id, set()) for source_id in connected_sources):
                        continue
                    issues.append({
                        'kind': 'unexpected_term', 'severity': 'error', 'source_term': entry['source_term'],
                        'canonical_target': entry['canonical_target'], 'source_unit_ids': connected_sources,
                        'target_fragment_ids': [target_id], 'candidate_form': form,
                        'message': f"Target содержит «{form}», но связанные source units не содержат glossary term «{entry['source_term']}».",
                    })
        kind_order = {'wrong_link': 0, 'missing_term': 1, 'unexpected_term': 2, 'candidate_form': 3}
        issues.sort(key=lambda item: (kind_order.get(item['kind'], 99), item['source_term'], item['target_fragment_ids']))
        summary = {'total': len(issues), 'candidate_form': 0, 'missing_term': 0, 'wrong_link': 0, 'unexpected_term': 0}
        for issue in issues:
            summary[issue['kind']] += 1
        return {'revision_id': int(revision_id), 'issues': issues, 'summary': summary}


    def build_project_term_consistency(self, revision_ids: list[int], glossary: list[dict], stop_check=None) -> dict:
        # Агрегирует morphology/coreference-aware glossary consistency по текущим revision всей книги с paired evidence.
        clean_revision_ids = list(dict.fromkeys(int(value) for value in revision_ids or [] if int(value or 0) > 0))
        entries = []
        seen_scopes = set()
        for raw in glossary or []:
            if not isinstance(raw, dict):
                continue
            source_term = unicodedata.normalize('NFKC', str(raw.get('original') or '')).strip()
            canonical_target = unicodedata.normalize('NFKC', str(raw.get('rus') or raw.get('translation') or '')).strip()
            scope = (_normalize_review_text(source_term), _normalize_review_text(canonical_target))
            if not all(scope) or scope in seen_scopes:
                continue
            seen_scopes.add(scope)
            note = str(raw.get('note') or '')
            entries.append({
                'source_term': source_term, 'source_term_key': scope[0],
                'canonical_target': canonical_target, 'canonical_target_key': scope[1],
                'note': note, 'is_entity': _review_is_entity_note(note),
                'allows_inflection': _review_note_allows_inflection(note),
            })
        empty_summary = {
            'glossary_terms': len(entries), 'used_terms': 0, 'clean_terms': 0, 'issue_terms': 0,
            'candidate_terms': 0, 'unused_terms': len(entries), 'total_occurrences': 0,
            'matched_occurrences': 0, 'coreference_occurrences': 0, 'candidate_occurrences': 0,
            'entity_unverified_occurrences': 0, 'entity_substitution_occurrences': 0,
            'missing_occurrences': 0, 'wrong_link_occurrences': 0, 'unexpected_occurrences': 0,
            'consistency_pct': 100.0, 'chapters_analyzed': 0, 'chapters_unavailable': 0,
        }
        if not entries or not clean_revision_ids:
            return {
                'summary': empty_summary,
                'terms': [],
                'revision_ids': clean_revision_ids,
                'unavailable_revision_ids': [],
            }

        from ..language_tools import GlossaryRegexService
        from ..translation_gates import _find_canonical_target_surface
        source_matcher = GlossaryRegexService({entry['source_term']: {} for entry in entries})
        memory_by_scope = {}
        for row in self.list_project_term_form_memory():
            scope = (row['source_term_key'], row['canonical_target_key'])
            memory_by_scope.setdefault(scope, {'accepted': [], 'rejected': []})[row['decision']].append(row['target_form'])
        entry_by_source = {entry['source_term']: entry for entry in entries}
        form_to_entries = {}
        stats = {}
        for entry in entries:
            memory = memory_by_scope.get((entry['source_term_key'], entry['canonical_target_key']), {'accepted': [], 'rejected': []})
            entry['accepted_forms'] = list(dict.fromkeys(memory['accepted']))
            entry['rejected_forms'] = list(dict.fromkeys(memory['rejected']))
            entry['expected_forms'] = [entry['canonical_target'], *entry['accepted_forms']]
            entry['expected_forms_set'] = frozenset(entry['expected_forms'])
            entry['blocked_form_keys'] = frozenset(
                _normalize_review_text(form)
                for form in [*entry['expected_forms'], *entry['rejected_forms']]
            )
            for form in entry['expected_forms']:
                form_to_entries.setdefault(form, []).append(entry)
            stats[entry['source_term_key']] = {
                'source_term': entry['source_term'], 'canonical_target': entry['canonical_target'], 'note': entry['note'],
                'is_entity': entry['is_entity'], 'accepted_forms': list(entry['accepted_forms']),
                'rejected_forms': list(entry['rejected_forms']), 'total_occurrences': 0, 'matched_occurrences': 0,
                'coreference_occurrences': 0, 'candidate_occurrences': 0, 'entity_unverified_occurrences': 0,
                'entity_substitution_occurrences': 0, 'missing_occurrences': 0, 'wrong_link_occurrences': 0,
                'unexpected_occurrences': 0, 'chapters': set(), 'used_forms': {}, 'candidate_forms': {}, 'evidence': [],
            }
        target_matcher = GlossaryRegexService({form: {} for form in form_to_entries})
        unavailable_revision_ids = []
        chapters_analyzed = 0
        snapshots_by_revision = self.build_alignment_review_snapshots(clean_revision_ids)

        cancelled = False
        for revision_id in clean_revision_ids:
            if callable(stop_check) and bool(stop_check()):
                cancelled = True
                break
            snapshot = snapshots_by_revision.get(revision_id)
            if snapshot is None:
                unavailable_revision_ids.append(revision_id)
                continue
            chapters_analyzed += 1
            revision = dict(snapshot.get('revision') or {})
            original_path = str(revision.get('original_path') or '')
            source_units = list(snapshot.get('source_units') or [])
            target_fragments = list(snapshot.get('target_fragments') or [])
            target_by_id = {str(item['target_fragment_id']): item for item in target_fragments}
            source_by_id = {str(item['source_unit_id']): item for item in source_units}
            source_ids = [str(unit['source_unit_id']) for unit in source_units]
            source_texts = [str(unit.get('source_text') or '') for unit in source_units]
            source_terms_by_unit = {}
            source_term_counts = {}
            for node_index, _start, _end, source_term in source_matcher.find_exact_matches_with_spans_in_nodes(source_texts):
                source_id = source_ids[node_index]
                source_terms_by_unit.setdefault(source_id, set()).add(source_term)
                count_key = (source_id, source_term)
                source_term_counts[count_key] = source_term_counts.get(count_key, 0) + 1
            revision_source_terms = set().union(*source_terms_by_unit.values()) if source_terms_by_unit else set()
            target_ids = [str(item['target_fragment_id']) for item in target_fragments]
            target_texts = [str(item.get('translated_text') or '') for item in target_fragments]
            target_hits = {}
            target_form_counts = {}
            target_ids_by_form = {}
            for node_index, _start, _end, target_form in target_matcher.find_exact_matches_with_spans_in_nodes(target_texts):
                target_id = target_ids[node_index]
                target_hits.setdefault(target_id, set()).add(target_form)
                count_key = (target_id, target_form)
                target_form_counts[count_key] = target_form_counts.get(count_key, 0) + 1
                target_ids_by_form.setdefault(target_form, set()).add(target_id)
            revision_target_text = '\n'.join(target_texts)
            entity_present_in_revision = {}

            def entity_is_present(entry: dict) -> bool:
                # Chapter-wide coreference detection is expensive, so compute it only for an entity
                # that actually reached the unresolved local-occurrence branch in this revision.
                key = entry['source_term_key']
                if key not in entity_present_in_revision:
                    entity_present_in_revision[key] = bool(_find_canonical_target_surface(
                        revision_target_text, entry['canonical_target'], allow_plural=False
                    ))
                return bool(entity_present_in_revision[key])
            targets_by_source = {}
            sources_by_target = {}
            for edge in snapshot.get('effective_edges', []):
                source_id = str(edge['source_unit_id'])
                target_id = str(edge['target_fragment_id'])
                targets_by_source.setdefault(source_id, set()).add(target_id)
                sources_by_target.setdefault(target_id, set()).add(source_id)

            for source_id, found_terms in source_terms_by_unit.items():
                if not found_terms:
                    continue
                source_item = source_by_id.get(source_id) or {}
                source_text = str(source_item.get('source_text') or '')
                connected_targets = sorted(targets_by_source.get(source_id, set()))
                connected_texts = [
                    str(target_by_id[target_id].get('translated_text') or '')
                    for target_id in connected_targets if target_id in target_by_id
                ]
                connected_hits = set().union(*(target_hits.get(target_id, set()) for target_id in connected_targets)) if connected_targets else set()
                for source_term in sorted(found_terms):
                    entry = entry_by_source.get(source_term)
                    if entry is None:
                        continue
                    term_stats = stats[entry['source_term_key']]
                    occurrence_count = max(1, int(source_term_counts.get((source_id, source_term), 0)))
                    term_stats['total_occurrences'] += occurrence_count
                    term_stats['chapters'].add(revision_id)
                    expected_forms = entry['expected_forms_set']
                    matched_forms = sorted(connected_hits.intersection(expected_forms))
                    if matched_forms:
                        term_stats['matched_occurrences'] += occurrence_count
                        for form in matched_forms:
                            form_hits = sum(int(target_form_counts.get((target_id, form), 0)) for target_id in connected_targets)
                            term_stats['used_forms'][form] = term_stats['used_forms'].get(form, 0) + max(1, form_hits)
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'matched',
                            'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                            'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                            'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': matched_forms,
                            'message': 'Использован канонический перевод или подтверждённая форма.',
                        })
                        continue

                    if entry['allows_inflection']:
                        surface = ''
                        for text in connected_texts:
                            surface = _find_canonical_target_surface(
                                text, entry['canonical_target'], allow_plural=not entry['is_entity']
                            )
                            if surface:
                                break
                        if surface:
                            term_stats['matched_occurrences'] += occurrence_count
                            term_stats['used_forms'][surface] = term_stats['used_forms'].get(surface, 0) + occurrence_count
                            term_stats['evidence'].append({
                                'revision_id': revision_id, 'original_path': original_path, 'status': 'matched',
                                'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                                'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                                'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': [surface],
                                'message': 'Использована допустимая грамматическая форма канонического термина.',
                            })
                            continue

                    if entry['is_entity']:
                        substitution = None
                        for form in sorted(connected_hits):
                            for other in form_to_entries.get(form, []):
                                if other['is_entity'] and other['source_term_key'] != entry['source_term_key']:
                                    substitution = (form, other)
                                    break
                            if substitution:
                                break
                        if substitution:
                            form, other = substitution
                            term_stats['entity_substitution_occurrences'] += occurrence_count
                            term_stats['evidence'].append({
                                'revision_id': revision_id, 'original_path': original_path, 'status': 'entity_substitution',
                                'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                                'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                                'occurrence_count': occurrence_count, 'candidate_form': form, 'matched_forms': [],
                                'message': (
                                    f'Ожидалось имя «{entry["canonical_target"]}», но найден canonical другого entity: '
                                    f'«{other["canonical_target"]}» ({other["source_term"]}).'
                                ),
                            })
                            continue
                        if entity_is_present(entry):
                            term_stats['coreference_occurrences'] += occurrence_count
                            term_stats['evidence'].append({
                                'revision_id': revision_id, 'original_path': original_path, 'status': 'coreference',
                                'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                                'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                                'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': [],
                                'message': 'Имя уже установлено в этой главе; текущая позиция допускается как местоименная/coreference замена.',
                            })
                            continue
                        term_stats['candidate_occurrences'] += occurrence_count
                        term_stats['entity_unverified_occurrences'] += occurrence_count
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'entity_unverified',
                            'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                            'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                            'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': [],
                            'message': f'В главе не найдено canonical имя «{entry["canonical_target"]}»; требуется ручная проверка coreference.',
                        })
                        continue

                    blocked = entry['blocked_form_keys']
                    candidate = _review_form_candidate(entry['canonical_target'], connected_texts, blocked)
                    if not candidate:
                        candidate = _review_phrase_candidate(entry['canonical_target'], connected_texts, blocked)
                    if candidate:
                        term_stats['candidate_occurrences'] += occurrence_count
                        term_stats['candidate_forms'][candidate] = term_stats['candidate_forms'].get(candidate, 0) + occurrence_count
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'candidate',
                            'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                            'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                            'occurrence_count': occurrence_count, 'candidate_form': candidate, 'matched_forms': [],
                            'message': f'Вместо «{entry["canonical_target"]}» найден возможный вариант «{candidate}».',
                        })
                        continue
                    elsewhere_ids = set()
                    for form in expected_forms:
                        elsewhere_ids.update(target_ids_by_form.get(form, ()))
                    elsewhere = sorted(elsewhere_ids.difference(connected_targets))
                    if elsewhere:
                        term_stats['wrong_link_occurrences'] += occurrence_count
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'wrong_link',
                            'source_unit_id': source_id, 'target_fragment_ids': elsewhere,
                            'source_text': source_text,
                            'translated_text': '\n'.join(str(target_by_id[target_id].get('translated_text') or '') for target_id in elsewhere if target_id in target_by_id),
                            'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': [],
                            'message': 'Канонический перевод найден в другом target fragment; вероятна ошибка alignment.',
                        })
                    else:
                        term_stats['missing_occurrences'] += occurrence_count
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'missing',
                            'source_unit_id': source_id, 'target_fragment_ids': connected_targets,
                            'source_text': source_text, 'translated_text': '\n'.join(connected_texts),
                            'occurrence_count': occurrence_count, 'candidate_form': '', 'matched_forms': [],
                            'message': f'В связанных фрагментах не найдено «{entry["canonical_target"]}» или подтверждённой формы.',
                        })

            for target_id, hits in target_hits.items():
                if not hits:
                    continue
                connected_sources = sorted(sources_by_target.get(target_id, set()))
                connected_source_text = '\n'.join(str(source_by_id[source_id].get('source_text') or '') for source_id in connected_sources if source_id in source_by_id)
                for form in sorted(hits):
                    for entry in form_to_entries.get(form, []):
                        if any(entry['source_term'] in source_terms_by_unit.get(source_id, set()) for source_id in connected_sources):
                            continue
                        if entry['is_entity'] and entry['source_term'] in revision_source_terms:
                            continue
                        term_stats = stats[entry['source_term_key']]
                        term_stats['unexpected_occurrences'] += 1
                        term_stats['evidence'].append({
                            'revision_id': revision_id, 'original_path': original_path, 'status': 'unexpected',
                            'source_unit_id': '', 'target_fragment_ids': [target_id],
                            'source_text': connected_source_text,
                            'translated_text': str(target_by_id.get(target_id, {}).get('translated_text') or ''),
                            'occurrence_count': 0, 'candidate_form': form, 'matched_forms': [form],
                            'message': f'Target содержит «{form}», но связанные source units не содержат «{entry["source_term"]}».',
                        })

            if callable(stop_check):
                # QThread does not remove Python's GIL. Yield explicitly between chapters so the GUI
                # can repaint/respond even during a long CPU-heavy book audit.
                time.sleep(0)

        terms = []
        for entry in entries:
            item = stats[entry['source_term_key']]
            total = int(item['total_occurrences'])
            matched = int(item['matched_occurrences'])
            coreference = int(item['coreference_occurrences'])
            hard_issues = (
                int(item['missing_occurrences']) + int(item['wrong_link_occurrences'])
                + int(item['unexpected_occurrences']) + int(item['entity_substitution_occurrences'])
            )
            candidates = int(item['candidate_occurrences'])
            if total <= 0 and int(item['unexpected_occurrences']) <= 0:
                status = 'unused'
            elif hard_issues > 0:
                status = 'conflict'
            elif candidates > 0:
                status = 'candidate'
            else:
                status = 'clean'
            item['status'] = status
            item['chapters_count'] = len(item['chapters'])
            item['chapters'] = sorted(item['chapters'])
            item['consistency_pct'] = ((matched + coreference) / total * 100.0) if total > 0 else 100.0
            item['issue_count'] = hard_issues + candidates
            item['used_forms'] = [
                {'form': form, 'count': count}
                for form, count in sorted(item['used_forms'].items(), key=lambda pair: (-pair[1], pair[0].casefold()))
            ]
            item['candidate_forms'] = [
                {'form': form, 'count': count}
                for form, count in sorted(item['candidate_forms'].items(), key=lambda pair: (-pair[1], pair[0].casefold()))
            ]
            terms.append(item)
        status_order = {'conflict': 0, 'candidate': 1, 'clean': 2, 'unused': 3}
        terms.sort(key=lambda item: (status_order.get(item['status'], 9), -int(item['issue_count']), -int(item['total_occurrences']), item['source_term'].casefold()))

        used_terms = sum(1 for item in terms if int(item['total_occurrences']) > 0)
        clean_terms = sum(1 for item in terms if item['status'] == 'clean')
        issue_terms = sum(1 for item in terms if item['status'] in {'conflict', 'candidate'})
        candidate_terms = sum(1 for item in terms if item['status'] == 'candidate')
        total_occurrences = sum(int(item['total_occurrences']) for item in terms)
        matched_occurrences = sum(int(item['matched_occurrences']) for item in terms)
        coreference_occurrences = sum(int(item['coreference_occurrences']) for item in terms)
        summary = {
            'glossary_terms': len(terms), 'used_terms': used_terms, 'clean_terms': clean_terms,
            'issue_terms': issue_terms, 'candidate_terms': candidate_terms, 'unused_terms': len(terms) - used_terms,
            'total_occurrences': total_occurrences, 'matched_occurrences': matched_occurrences,
            'coreference_occurrences': coreference_occurrences,
            'candidate_occurrences': sum(int(item['candidate_occurrences']) for item in terms),
            'entity_unverified_occurrences': sum(int(item['entity_unverified_occurrences']) for item in terms),
            'entity_substitution_occurrences': sum(int(item['entity_substitution_occurrences']) for item in terms),
            'missing_occurrences': sum(int(item['missing_occurrences']) for item in terms),
            'wrong_link_occurrences': sum(int(item['wrong_link_occurrences']) for item in terms),
            'unexpected_occurrences': sum(int(item['unexpected_occurrences']) for item in terms),
            'consistency_pct': ((matched_occurrences + coreference_occurrences) / total_occurrences * 100.0) if total_occurrences > 0 else 100.0,
            'chapters_analyzed': chapters_analyzed, 'chapters_unavailable': len(unavailable_revision_ids),
        }
        return {
            'summary': summary, 'terms': terms, 'revision_ids': clean_revision_ids,
            'unavailable_revision_ids': unavailable_revision_ids, 'cancelled': cancelled,
        }

