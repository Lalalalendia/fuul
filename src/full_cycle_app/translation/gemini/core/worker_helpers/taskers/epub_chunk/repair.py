from __future__ import annotations

from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import build_translation_unit_repair_plan
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import is_translation_unit_meaningful
import json
import re
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import rebuild_source_dom_from_unit_translations
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_translation_unit_markers


class RepairOperations:
    def _parse_missing_unit_repair_response(self, raw_text, repair_units):
        # Принимает только полный JSON-map запрошенных unit IDs с непустым plain-text переводом.
        text = (raw_text or '').strip()
        if text.startswith('```'):
            text = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', text, flags=re.IGNORECASE).strip()
        parsed = json.loads(text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get('repairs'), list):
            raise ValueError('Missing-unit repair должен вернуть JSON object с массивом repairs.')
        source_by_id = {item['unit_id']: item['source_text'] for item in repair_units}
        replacements = {}
        for item in parsed['repairs']:
            if not isinstance(item, dict):
                raise ValueError('Каждый missing-unit repair должен быть JSON object.')
            unit_id = item.get('unit_id')
            translation = item.get('translation')
            if unit_id not in source_by_id or unit_id in replacements:
                raise ValueError(f'Недопустимый или повторный unit_id: {unit_id!r}.')
            if not isinstance(translation, str) or not is_translation_unit_meaningful(source_by_id[unit_id], translation):
                raise ValueError(f'Пустой или бессодержательный перевод для TSEG_{unit_id}.')
            if re.search(r'<[^>]+>', translation):
                raise ValueError(f'Перевод TSEG_{unit_id} содержит HTML; разрешен только plain text.')
            replacements[unit_id] = translation.strip()
        if set(replacements) != set(source_by_id):
            missing = sorted(set(source_by_id) - set(replacements))
            raise ValueError(f'Missing-unit repair не вернул все обязательные units: {missing}.')
        return replacements


    def _validate_local_repair_replacements(self, replacements, repair_units, safe_translations):
        # Запрещает repair создавать длинные точные дубли соседнего/другого source unit без fuzzy-удаления художественных повторов.
        source_by_id = {item['unit_id']: item['source_text'] for item in repair_units}
        normalized = {}
        for unit_id, text in replacements.items():
            key = re.sub(r'[^0-9A-Za-zА-Яа-яЁё]+', '', text).casefold()
            if len(key) >= 24:
                normalized.setdefault(key, []).append(unit_id)
        for key, unit_ids in normalized.items():
            if len(unit_ids) > 1 and len({source_by_id[unit_id] for unit_id in unit_ids}) > 1:
                raise ValueError(f'Local repair создал длинный duplicate translation для разных units: {unit_ids}.')
        for unit_id, text in replacements.items():
            index = int(unit_id)
            key = re.sub(r'[^0-9A-Za-zА-Яа-яЁё]+', '', text).casefold()
            if len(key) < 24:
                continue
            for neighbor_id in (f'{index - 1:06d}' if index > 0 else None, f'{index + 1:06d}'):
                neighbor_text = safe_translations.get(neighbor_id or '', '')
                neighbor_key = re.sub(r'[^0-9A-Za-zА-Яа-яЁё]+', '', neighbor_text).casefold()
                if neighbor_key == key and neighbor_key:
                    raise ValueError(f'Local repair дублирует уже сохраненный соседний TSEG_{neighbor_id}.')


    async def _repair_missing_translation_units(self, source_html, marked_segmented_text, translated_html, chapter_path, log_prefix, restore_source_html=None, allow_trailing_partial_salvage=False, provenance_sink=None, document_id=None, source_unit_offset=0, apply_prettify=False, source_unit_ids=None):
        # Ремонтирует budgeted local windows, не дублируя content, уже слитый моделью в соседний TSEG.
        plan = build_translation_unit_repair_plan(marked_segmented_text, translated_html, allow_trailing_partial_salvage=allow_trailing_partial_salvage)
        if plan is None:
            return None
        repair_units = []
        safe_translations = plan['safe_translations']
        for unit in plan['repair_units']:
            index = int(unit['unit_id'])
            repair_units.append({
                **unit,
                'left_translation': safe_translations.get(f'{index - 1:06d}', '') if index > 0 else '',
                'right_translation': safe_translations.get(f'{index + 1:06d}', ''),
            })
        source_noise_ids = set(plan.get('source_noise_ids') or [])
        effective_marked_source = marked_segmented_text
        effective_source_html = source_html
        if source_noise_ids:
            source_texts = plan.get('source_texts') or {}
            source_map = {unit_id: text for unit_id, text in source_texts.items() if unit_id not in source_noise_ids}
            effective_marked_source = rebuild_source_dom_from_unit_translations(marked_segmented_text, source_map, omitted_unit_ids=source_noise_ids)
            if effective_marked_source is None:
                return None
            effective_source_html = strip_translation_unit_markers(effective_marked_source)
        if not repair_units and source_noise_ids:
            rebuilt = rebuild_source_dom_from_unit_translations(effective_marked_source, safe_translations)
            if rebuilt is None:
                return None
            self.worker._post_event('log_message', {
                'message': f"[RECOVERY-PLAN] {log_prefix}: policy-skip source noise TSEG {', '.join(sorted(source_noise_ids))}; API repair не требуется."
            })
            return self._finalize_response(
                effective_source_html,
                rebuilt,
                log_prefix,
                marked_segmented_text=effective_marked_source,
                chapter_path=chapter_path,
                restore_source_html=restore_source_html,
                tseg_diagnostic=False,
                provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
            )
        if not repair_units:
            return None
        window_labels = [','.join(window['unit_ids']) for window in plan.get('repair_windows', [])]
        class_labels = [f"{item['unit_id']}={item['classification']}" for item in plan.get('classifications', [])]
        self.worker._post_event('log_message', {
            'message': f"[RECOVERY-PLAN] {log_prefix}: local windows [{'; '.join(window_labels)}], classes [{', '.join(class_labels)}], source_chars={plan.get('source_char_count', 0)}."
        })
        source_for_context = '\n'.join(item['source_text'] for item in repair_units)
        glossary_context = self.worker.prompt_builder._build_translation_context(source_for_context, [chapter_path]) if hasattr(self.worker.prompt_builder, '_build_translation_context') else ''
        prompt = (
            'You are a Chinese-to-Russian local alignment repair translator.\n'
            'Retranslate EVERY unit listed in REPAIR_WINDOWS independently from SOURCE_TEXT. Some CURRENT_TRANSLATION fields may already contain text belonging to adjacent source units; do not preserve merged duplication.\n'
            'Do not merge, split, reorder, summarize, or move text between units.\n'
            'Return plain Russian text for every requested unit; dates and quantities should be rendered naturally in Russian.\n'
            'LEFT/RIGHT translations are read-only style context. GLOSSARY_CONTEXT is authoritative terminology context.\n'
            'Return strict JSON only: {"repairs":[{"unit_id":"000000","translation":"..."}]}.\n'
            'Return every requested unit_id exactly once and no unrequested IDs.\n\n'
            'GLOSSARY_CONTEXT:\n' + glossary_context + '\n\n'
            'REPAIR_WINDOWS:\n' + json.dumps(plan.get('repair_windows', []), ensure_ascii=False, indent=2) + '\n\n'
            'UNIT_REPAIRS:\n' + json.dumps(repair_units, ensure_ascii=False, indent=2)
        )
        prompt_builder = getattr(self.worker, 'prompt_builder', None)
        previous_system_instruction = getattr(prompt_builder, 'system_instruction', None) if prompt_builder is not None else None
        if prompt_builder is not None:
            prompt_builder.system_instruction = None
        try:
            raw_response = await self.worker.api_handler_instance.execute_api_call(
                prompt,
                f'{log_prefix} [MISSING UNIT REPAIR]'.strip(),
                allow_incomplete=False,
                use_stream=False,
                max_output_tokens=2048,
                request_role='missing_unit_repair',
            )
        finally:
            if prompt_builder is not None:
                prompt_builder.system_instruction = previous_system_instruction
        try:
            replacements = self._parse_missing_unit_repair_response(raw_response, repair_units)
            self._validate_local_repair_replacements(replacements, repair_units, safe_translations)
            translations = dict(safe_translations)
            translations.update(replacements)
            rebuilt = rebuild_source_dom_from_unit_translations(effective_marked_source, translations)
            if rebuilt is None:
                raise ValueError('Не удалось наложить missing-unit repair на source-owned DOM.')
            final_html = self._finalize_response(
                effective_source_html,
                rebuilt,
                log_prefix,
                marked_segmented_text=effective_marked_source,
                chapter_path=chapter_path,
                restore_source_html=restore_source_html,
                tseg_diagnostic=False,
                provenance_sink=provenance_sink, document_id=document_id, source_unit_offset=source_unit_offset, apply_prettify=apply_prettify, source_unit_ids=source_unit_ids,
                repaired_unit_ids=set(replacements),
            )
        except (json.JSONDecodeError, ValueError, TypeError, ValidationFailedError) as error:
            self.worker._post_event('log_message', {
                'message': f"[MISSING-UNIT-REPAIR] {log_prefix}: локальный repair не подтвержден ({error}); продолжаю bounded recovery."
            })
            return None
        self.worker._post_event('log_message', {
            'message': f"[MISSING-UNIT-REPAIR] {log_prefix}: локально пересобраны TSEG {', '.join(item['unit_id'] for item in repair_units)} без полного retry."
        })
        return final_html

