from __future__ import annotations

from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import LOCAL_REPAIR_RATIO_MIN_UNITS
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import MAX_LOCAL_REPAIR_SOURCE_CHARS
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import MAX_LOCAL_REPAIR_SOURCE_RATIO
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.core.request_packing import adaptive_translation_target
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import estimate_translation_request_count
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import is_translation_unit_meaningful
import json
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk
import re
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import rebuild_source_dom_from_unit_translations
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import split_html_for_retry
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import split_html_for_unit_target
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_source_boilerplate


class UnitsOperations:
    def _unit_json_mode_enabled(self):
        # Включает source-owned unit JSON contract только для явно opt-in provider configuration.
        provider_config = getattr(self.worker, 'provider_config', None) or {}
        prompt_builder = getattr(self.worker, 'prompt_builder', None)
        return bool(provider_config.get('translation_unit_json') and callable(getattr(prompt_builder, 'prepare_translation_units_for_api', None)))


    def _proactive_split_enabled(self):
        # Разрешает proactive unit split только при явном provider opt-in.
        provider_config = getattr(self.worker, 'provider_config', None) or {}
        return bool(self._unit_json_mode_enabled() and provider_config.get('proactive_translation_split', False))


    def _translation_soft_target_units(self) -> int:
        # Выбирает soft translation size из текущей session telemetry, никогда не ослабляя hard API limits.
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        telemetry_getter = getattr(diagnostics, 'packing_telemetry_snapshot', None)
        telemetry = telemetry_getter() if callable(telemetry_getter) else None
        return adaptive_translation_target(telemetry, default_target=self.MAX_PROACTIVE_TRANSLATION_UNITS, minimum=32, maximum=self.MAX_PROACTIVE_TRANSLATION_UNITS)


    def estimate_initial_request_count(self, source_html):
        # Считает minimum provider leaves тем же soft target, который использует runtime proactive splitter.
        if not self._proactive_split_enabled():
            return 1
        source_html = strip_source_boilerplate(source_html)
        return estimate_translation_request_count(source_html, self._translation_soft_target_units())


    def _build_proactive_split_plan(self, source_html):
        # Строит balanced split из минимального числа leaves и не доверяет recursive tiny-tail границе visible-length splitter-а.
        unit_count = prepare_provider_chunk(source_html, self.worker.prompt_builder).unit_count
        soft_target = self._translation_soft_target_units()
        if unit_count <= soft_target:
            return None
        minimum_leaves = max(2, (unit_count + soft_target - 1) // soft_target)
        target_left_units = max(1, min(soft_target, round(unit_count / minimum_leaves)))
        split_plan = split_html_for_unit_target(source_html, target_left_units)
        if split_plan is None:
            split_plan = split_html_for_retry(source_html, target_ratio=target_left_units / unit_count)
        if split_plan is None:
            return None
        left_source, right_source, _ = split_plan
        left_units = prepare_provider_chunk(left_source, self.worker.prompt_builder).unit_count
        right_units = prepare_provider_chunk(right_source, self.worker.prompt_builder).unit_count
        if not left_units or not right_units or max(left_units, right_units) >= unit_count:
            return None
        return split_plan


    def _decode_unit_json_candidate(self, candidate):
        # Декодирует один JSON object и допускает только безопасный хвост из структурной пунктуации.
        candidate = (candidate or '').strip().rstrip(',')
        if candidate in {'', '[', ']', '{', '}'}:
            return None
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
        try:
            item, end = json.JSONDecoder().raw_decode(candidate)
        except json.JSONDecodeError:
            return None
        remainder = candidate[end:].strip()
        if remainder and re.search(r'[0-9A-Za-zА-Яа-яЁё\u3400-\u9fff]', remainder):
            return None
        if remainder and not re.fullmatch(r"[\s,\]\}\"']+", remainder):
            return None
        return item


    def _parse_translation_unit_response(self, raw_text, source_units, allow_trailing_partial=False):
        # Сохраняет strict parser contract для тестов/явных проверок, не применяя runtime salvage автоматически.
        text = (raw_text or '').strip()
        if text.startswith('```'):
            text = re.sub(r'^\s*```(?:json|jsonl)?\s*|\s*```\s*$', '', text, flags=re.IGNORECASE).strip()
        expected_order = [item['unit_id'] for item in source_units]
        expected_index = {unit_id: index for index, unit_id in enumerate(expected_order)}
        source_by_id = {item['unit_id']: item['source_text'] for item in source_units}
        items = None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get('translations'), list):
            items = parsed['translations']
        elif isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict) and 'unit_id' in parsed:
            items = [parsed]
        if items is None:
            lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith('```')]
            items = []
            for line_index, line in enumerate(lines):
                candidate = line.rstrip(',')
                if candidate in {'[', ']'}:
                    continue
                try:
                    item = json.loads(candidate)
                except json.JSONDecodeError:
                    if allow_trailing_partial and line_index == len(lines) - 1:
                        break
                    raise ValueError(f'Unit JSONL содержит невалидную строку #{line_index + 1}.')
                items.append(item)
        replacements = {}
        observed_order = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('Каждая unit translation должна быть JSON object.')
            unit_id = item.get('unit_id')
            translation = item.get('translation')
            if unit_id not in expected_index or unit_id in replacements:
                raise ValueError(f'Недопустимый или повторный unit_id: {unit_id!r}.')
            if not isinstance(translation, str) or not is_translation_unit_meaningful(source_by_id[unit_id], translation):
                raise ValueError(f'Пустой или бессодержательный перевод для unit_id={unit_id}.')
            if re.search(r'<[^>]+>', translation) or re.search(r'\b(?:TSEG|TSRC)_', translation, flags=re.IGNORECASE):
                raise ValueError(f'Перевод unit_id={unit_id} содержит запрещенную service/HTML структуру.')
            replacements[unit_id] = translation.strip()
            observed_order.append(unit_id)
        if not replacements and expected_order:
            raise ValueError('Unit JSONL не содержит ни одного доказанного перевода.')
        positions = [expected_index[unit_id] for unit_id in observed_order]
        if positions != sorted(positions):
            raise ValueError('Unit JSONL нарушил порядок unit_id.')
        missing = [unit_id for unit_id in expected_order if unit_id not in replacements]
        return replacements, missing


    def _salvage_translation_unit_response(self, raw_text, source_units):
        # Принимает только доказанные записи по unit_id, оставляя любую неоднозначность для локального repair.
        text = (raw_text or '').strip()
        if text.startswith('```'):
            text = re.sub(r'^\s*```(?:json|jsonl)?\s*|\s*```\s*$', '', text, flags=re.IGNORECASE).strip()
        expected_order = [item['unit_id'] for item in source_units]
        expected_index = {unit_id: index for index, unit_id in enumerate(expected_order)}
        source_by_id = {item['unit_id']: item['source_text'] for item in source_units}
        items = None
        malformed_lines = []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get('translations'), list):
            items = parsed['translations']
        elif isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict) and 'unit_id' in parsed:
            items = [parsed]
        if items is None:
            lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith('```')]
            items = []
            for line_index, line in enumerate(lines):
                item = self._decode_unit_json_candidate(line)
                if item is None:
                    malformed_lines.append(line_index + 1)
                    continue
                items.append(item)
        replacements = {}
        seen_expected_ids = set()
        blocked_ids = set()
        unknown_ids = []
        invalid_ids = []
        observed_order = []
        for item in items:
            if not isinstance(item, dict):
                continue
            unit_id = item.get('unit_id')
            if unit_id not in expected_index:
                unknown_ids.append(str(unit_id))
                continue
            duplicate = unit_id in seen_expected_ids
            seen_expected_ids.add(unit_id)
            if duplicate:
                blocked_ids.add(unit_id)
                replacements.pop(unit_id, None)
                if unit_id not in invalid_ids:
                    invalid_ids.append(unit_id)
                continue
            translation = item.get('translation')
            invalid_translation = not isinstance(translation, str) or not is_translation_unit_meaningful(source_by_id[unit_id], translation)
            forbidden_structure = isinstance(translation, str) and (
                re.search(r'<[^>]+>', translation) is not None
                or re.search(r'\b(?:TSEG|TSRC)_', translation, flags=re.IGNORECASE) is not None
            )
            if invalid_translation or forbidden_structure:
                blocked_ids.add(unit_id)
                invalid_ids.append(unit_id)
                continue
            replacements[unit_id] = translation.strip()
            observed_order.append(unit_id)
        for unit_id in blocked_ids:
            replacements.pop(unit_id, None)
        missing = [unit_id for unit_id in expected_order if unit_id not in replacements]
        positions = [expected_index[unit_id] for unit_id in observed_order if unit_id in replacements]
        report = {
            'expected_count': len(expected_order),
            'accepted_count': len(replacements),
            'missing_unit_ids': missing,
            'invalid_unit_ids': list(dict.fromkeys(invalid_ids)),
            'unknown_unit_ids': list(dict.fromkeys(unknown_ids)),
            'malformed_lines': malformed_lines,
            'out_of_order': positions != sorted(positions),
        }
        return replacements, missing, report


    def _build_unit_json_repair_units(self, source_units, translations):
        # Планирует только реально отсутствующие JSON units без retranslation уже доказанных соседей.
        expected_order = [item['unit_id'] for item in source_units]
        source_by_id = {item['unit_id']: item['source_text'] for item in source_units}
        missing = [unit_id for unit_id in expected_order if unit_id not in translations]
        if not missing:
            return []
        missing_indexes = [expected_order.index(unit_id) for unit_id in missing]
        source_chars = sum(len(source_by_id[unit_id]) for unit_id in missing)
        total_source_chars = sum(len(source_by_id[unit_id]) for unit_id in expected_order)
        if source_chars > MAX_LOCAL_REPAIR_SOURCE_CHARS:
            return None
        if len(expected_order) >= LOCAL_REPAIR_RATIO_MIN_UNITS and total_source_chars and source_chars / total_source_chars > MAX_LOCAL_REPAIR_SOURCE_RATIO:
            return None
        repair_units = []
        for unit_id in missing:
            index = expected_order.index(unit_id)
            left_id = expected_order[index - 1] if index > 0 else None
            right_id = expected_order[index + 1] if index + 1 < len(expected_order) else None
            repair_units.append({
                'unit_id': unit_id,
                'source_text': source_by_id[unit_id],
                'current_translation': '',
                'repair_reason': 'realignment_or_missing_json_unit' if left_id and translations.get(left_id) else 'missing_json_unit',
                'left_source': source_by_id.get(left_id, ''),
                'right_source': source_by_id.get(right_id, ''),
                'left_translation': translations.get(left_id, ''),
                'right_translation': translations.get(right_id, ''),
            })
        return repair_units


    async def _repair_unit_json_missing(self, source_units, translations, chapter_path, log_prefix):
        # Дозапрашивает только отсутствующие JSON units и возвращает полный map либо None.
        repair_units = self._build_unit_json_repair_units(source_units, translations)
        if not repair_units:
            return None
        source_for_context = '\n'.join(item['source_text'] for item in repair_units)
        glossary_context = self.worker.prompt_builder._build_translation_context(source_for_context, [chapter_path]) if hasattr(self.worker.prompt_builder, '_build_translation_context') else ''
        prompt = (
            'You are a source-language-to-Russian missing-unit repair translator.\n'
            'Translate ONLY the requested units independently from SOURCE_TEXT. Do not merge, split, reorder, summarize, or move text between units.\n'
            'Return strict JSON only: {"repairs":[{"unit_id":"000000","translation":"..."}]}.\n'
            'Return every requested unit_id exactly once and no unrequested IDs. Translation values must be plain Russian text without HTML or CJK residue.\n\n'
            'GLOSSARY_CONTEXT:\n' + glossary_context + '\n\n'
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
            self._validate_local_repair_replacements(replacements, repair_units, translations)
        except (json.JSONDecodeError, ValueError, TypeError) as error:
            self.worker._post_event('log_message', {
                'message': f"[MISSING-UNIT-REPAIR] {log_prefix}: unit JSON repair не подтвержден ({error})."
            })
            return None
        result = dict(translations)
        result.update(replacements)
        self.worker._post_event('log_message', {
            'message': f"[MISSING-UNIT-REPAIR] {log_prefix}: дозаполнены unit_id {', '.join(item['unit_id'] for item in repair_units)} без full retry."
        })
        return result


    async def _rebuild_unit_json_response(self, raw_text, source_units, marked_with_placeholders, chapter_path, log_prefix, allow_repair=True):
        # Собирает salvage-map обратно в source-owned DOM и локально ремонтирует только недоказанные units.
        translations, missing, salvage_report = self._salvage_translation_unit_response(raw_text, source_units)
        if salvage_report['malformed_lines'] or salvage_report['invalid_unit_ids'] or salvage_report['unknown_unit_ids'] or salvage_report['out_of_order']:
            details = []
            if salvage_report['malformed_lines']:
                details.append(f"битые строки={salvage_report['malformed_lines'][:8]}")
            if salvage_report['invalid_unit_ids']:
                details.append(f"invalid IDs={salvage_report['invalid_unit_ids'][:8]}")
            if salvage_report['unknown_unit_ids']:
                details.append(f"unknown IDs={salvage_report['unknown_unit_ids'][:8]}")
            if salvage_report['out_of_order']:
                details.append('порядок строк изменен; принят mapping по unit_id')
            self.worker._post_event('log_message', {
                'message': f"[UNIT-JSON-SALVAGE] {log_prefix}: принято {salvage_report['accepted_count']}/{salvage_report['expected_count']} units; {'; '.join(details)}."
            })
        repaired_unit_ids = set()
        if missing and allow_repair:
            missing_before_repair = set(missing)
            repaired = await self._repair_unit_json_missing(source_units, translations, chapter_path, log_prefix)
            if repaired is not None:
                translations = repaired
                missing = [item['unit_id'] for item in source_units if item['unit_id'] not in translations]
                repaired_unit_ids = missing_before_repair - set(missing)
        if missing:
            raise ValidationFailedError(f"Unit JSONL не вернул обязательные units: {', '.join(missing[:8])}.")
        rebuilt = rebuild_source_dom_from_unit_translations(marked_with_placeholders, translations)
        if rebuilt is None:
            raise ValidationFailedError('Не удалось наложить unit JSONL translation map на source-owned DOM.')
        return rebuilt, repaired_unit_ids

