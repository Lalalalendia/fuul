# -*- coding: utf-8 -*-
import zipfile
import json
import time
from bs4 import BeautifulSoup
from .base_processor import BaseTaskProcessor
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError, PartialGenerationError
from full_cycle_app.translation.gemini.utils.text import clean_html_content
from full_cycle_app.translation.gemini.utils.glossary_discovery import (
    build_canonization_target,
    partition_canonization_candidates,
    select_canonization_candidates,
    validate_canonization_result,
    validate_discovery_candidates,
)
from full_cycle_app.translation.gemini.api import config as api_config
class GlossaryBatchProcessor(BaseTaskProcessor):
    def _settings_for_prompt(self) -> dict:
        # Собирает единый glossary prompt context для legacy и двухфазного pipeline.
        return {
            'glossary_generation_prompt': getattr(self.worker, 'glossary_generation_prompt', api_config.default_glossary_prompt()),
            'send_notes_in_sequence': getattr(self.worker, 'send_notes_in_sequence', True),
            'glossary_merge_mode': getattr(self.worker, 'glossary_merge_mode', 'supplement'),
            'initial_glossary_list': getattr(self.worker, 'initial_glossary_list', []),
            'reference_glossary_list': getattr(self.worker, 'reference_glossary_list', getattr(self.worker, 'initial_glossary_list', [])),
            'effective_non_terms': getattr(self.worker, 'effective_non_terms', []),
            'system_instruction': getattr(self.worker, 'system_instruction', None)
        }
    def _extract_source_documents(self, epub_path, chapter_paths) -> list[dict]:
        # Извлекает видимый source каждой главы отдельно, чтобы evidence нельзя было склеить через границу документов.
        source_documents = []
        try:
            with open(epub_path, "rb") as epub_file:
                with zipfile.ZipFile(epub_file, "r") as zf:
                    for chapter_path in chapter_paths:
                        raw_html = zf.read(chapter_path).decode("utf-8", "ignore")
                        soup = BeautifulSoup(raw_html, 'html.parser')
                        body_tag = soup.body
                        visible_text = body_tag.get_text(separator='\n', strip=True) if body_tag else raw_html
                        source_documents.append({'chapter': chapter_path, 'text': visible_text})
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            raise RuntimeError(f"Не удалось извлечь и обработать данные для задачи глоссария: {exc}") from exc
        return source_documents
    def _salvage_complete_json_entries(self, json_text: str, phase_name: str) -> dict:
        # Извлекает только полностью декодируемые top-level JSON entries без дописывания незавершенных значений.
        text = (json_text or '').strip()
        if not text.startswith('{'):
            raise ValidationFailedError(f"{phase_name}: частичный ответ не начинается с JSON object.")
        decoder = json.JSONDecoder()
        result = {}
        index = 1
        while True:
            while index < len(text) and text[index].isspace():
                index += 1
            if index >= len(text) or text[index] == '}':
                break
            if result:
                if text[index] != ',':
                    break
                index += 1
                while index < len(text) and text[index].isspace():
                    index += 1
            try:
                key, index = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                break
            if not isinstance(key, str):
                break
            while index < len(text) and text[index].isspace():
                index += 1
            if index >= len(text) or text[index] != ':':
                break
            index += 1
            while index < len(text) and text[index].isspace():
                index += 1
            try:
                value, index = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                break
            result[key] = value
        if not result:
            raise ValidationFailedError(f"{phase_name}: в частичном JSON нет ни одной полностью завершенной записи.")
        return result
    async def _request_json_object(self, prompt, log_prefix, use_stream, phase_name) -> tuple[dict, bool]:
        # Возвращает полный JSON либо безопасно salvaged complete entries с явным partial-флагом.
        is_partial = False
        try:
            raw_response = await self.worker.api_handler_instance.execute_api_call(
                prompt,
                log_prefix,
                allow_incomplete=False,
                use_stream=use_stream,
                request_role='glossary',
            )
        except PartialGenerationError as exc:
            if bool(getattr(exc, 'is_network_partial', False)):
                raise
            raw_response = exc.partial_text
            is_partial = True
            if not raw_response:
                raise ValidationFailedError(f"{phase_name} оборван ({exc.reason}) без пригодной для salvage части.") from exc
        json_text = clean_html_content(raw_response)
        try:
            parsed = json.loads(json_text)
        except json.JSONDecodeError:
            parsed = self._salvage_complete_json_entries(json_text, phase_name)
            is_partial = True
        if not isinstance(parsed, dict):
            raise ValidationFailedError(f"{phase_name}: ответ от AI не является словарем JSON.")
        return parsed, is_partial
    async def _execute_canonization_phase(self, task_info, phase_data: dict, settings_for_prompt: dict, use_stream=False):
        # Канонизирует один globally deduplicated candidate batch без повторного discovery API-вызова.
        task_id, task_payload = task_info
        candidates_to_canonize = phase_data.get('candidates') or []
        if not isinstance(candidates_to_canonize, list):
            raise ValidationFailedError('Glossary canonization task: candidates должен быть списком.')
        if not candidates_to_canonize:
            return task_info, True, 'SUCCESS', "Canonization batch пуст."
        log_prefix = f"Глоссарий: канонизация {len(candidates_to_canonize)} терминов"
        canonization_target = build_canonization_target(candidates_to_canonize)
        canonization_settings = dict(settings_for_prompt)
        canonization_settings['glossary_runtime_mode'] = 'canonization'
        canonization_prompt, _, _, log_info, _ = self.worker.prompt_builder.prepare_for_glossary_generation(
            canonization_target,
            settings=canonization_settings,
            task_manager=self.worker.task_manager
        )
        if log_info:
            filtered_count = log_info.get('used_for_context', 0)
            total_count = log_info.get('total_in_db', 0)
            self.worker._post_event('log_message', {'message': f"[CANONIZATION] В reference context добавлено {filtered_count} релевантных canonical terms из {total_count}."})
        canonization_payload, canonization_partial = await self._request_json_object(
            canonization_prompt,
            f"{log_prefix} [CANONIZATION]",
            use_stream,
            'Glossary canonization'
        )
        if canonization_partial:
            self.worker._post_event('log_message', {'message': "[CANONIZATION PARTIAL] Сохраняются только полностью декодированные canonical решения; остальные candidates можно добрать повторным проходом."})
        force_accept = getattr(self.worker, "force_accept", False)
        try:
            validated_glossary_list, canonization_rejected = validate_canonization_result(
                canonization_payload,
                candidates_to_canonize,
                force_accept=force_accept
            )
        except ValueError as exc:
            raise ValidationFailedError(str(exc)) from exc
        if canonization_rejected:
            sample = '; '.join(f"{item['original']!r}: {item['reason']}" for item in canonization_rejected[:5])
            self.worker._post_event('log_message', {'message': f"[CANONIZATION] Отклонено {len(canonization_rejected)} решений. {sample}"})
        if not validated_glossary_list:
            return task_info, True, 'SUCCESS', "Canonizer не вернул безопасных фиксированных решений."
        stats = self.worker.task_manager.save_glossary_batch(
            task_id=str(task_id),
            timestamp=time.time(),
            chapters_json=json.dumps(task_payload[2] if len(task_payload) > 2 else []),
            glossary_list=validated_glossary_list
        )
        merge_mode = settings_for_prompt.get('glossary_merge_mode', 'supplement')
        wid_short = self.worker.worker_id[-4:]
        if merge_mode == 'update':
            final_msg = f"✅ …{wid_short}: Обработано {stats['total']}. Обновлено: {stats['updated']}, Новых: {stats['new']}."
        elif merge_mode == 'supplement':
            final_msg = f"✅ …{wid_short}: Найдено {stats['new']} новых evidence-backed терминов." if stats['new'] > 0 else f"✅ …{wid_short}: Новых терминов не найдено."
        else:
            final_msg = f"✅ …{wid_short}: Записано {stats['total']} терминов (уникальных: {stats['new']})."
        partial = bool(phase_data.get('discovery_partial')) or canonization_partial
        if partial:
            final_msg += " ⚠️ Проход частичный: сохранена только подтвержденная complete часть; повторный запуск доберет пропущенное."
        self.worker._post_event('log_message', {'message': final_msg})
        result_message = "Частичный glossary-result безопасно сохранен." if partial else "Canonization batch успешно завершен."
        return task_info, True, 'glossary_success', result_message
    async def execute(self, task_info, use_stream=False):
        # Выполняет evidence-backed discovery/canonization и сохраняет безопасную complete часть даже при partial response.
        task_id, task_payload = task_info
        try:
            epub_path_or_object = task_payload[1]
            chapter_paths = task_payload[2]
        except IndexError:
             raise ValueError(f"Некорректный формат задачи glossary_batch_task: {task_payload}")
        phase_data = task_payload[3] if len(task_payload) > 3 and isinstance(task_payload[3], dict) else {}
        phase = phase_data.get('phase')
        settings_for_prompt = self._settings_for_prompt()
        if phase == 'canonization':
            return await self._execute_canonization_phase(task_info, phase_data, settings_for_prompt, use_stream=use_stream)
        log_prefix = f"Глоссарий для пакета из {len(chapter_paths)} глав"
        source_documents = self._extract_source_documents(epub_path_or_object, chapter_paths)
        full_text_for_context = "\n\n-----\n\n".join(document['text'] for document in source_documents)
        if not full_text_for_context.strip():
            if phase == 'discovery':
                self.worker.task_manager.save_glossary_discovery_batch(str(task_id), [], [], partial=False)
            return task_info, True, 'SUCCESS', "Пакет для задачи пуст"
        discovery_prompt, _, _, discovery_log_info, full_context_glossary = self.worker.prompt_builder.prepare_for_glossary_discovery(
            source_documents,
            settings=settings_for_prompt,
            task_manager=self.worker.task_manager
        )
        if discovery_log_info:
            total_count = discovery_log_info.get('total_in_db', 0)
            known_term_count = discovery_log_info.get('known_terms', 0)
            non_term_count = discovery_log_info.get('known_non_terms', 0)
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Загружено {total_count} existing glossary terms; исключено exact известных source keys: {known_term_count}; релевантных exact non-terms: {non_term_count}."})
        discovery_payload, discovery_partial = await self._request_json_object(
            discovery_prompt,
            f"{log_prefix} [DISCOVERY]",
            use_stream,
            'Glossary discovery'
        )
        if discovery_partial:
            self.worker._post_event('log_message', {'message': "[DISCOVERY PARTIAL] Ответ оборван/поврежден; используются только полностью декодированные evidence entries. Остальное можно добрать повторным проходом."})
        try:
            discovered_candidates, discovery_rejected = validate_discovery_candidates(discovery_payload, source_documents)
        except ValueError as exc:
            raise ValidationFailedError(str(exc)) from exc
        if discovery_rejected:
            sample = '; '.join(f"{item['original']!r}: {item['reason']}" for item in discovery_rejected[:5])
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Отклонено {len(discovery_rejected)} недоказанных candidates. {sample}"})
        if not discovered_candidates:
            if phase == 'discovery':
                self.worker.task_manager.save_glossary_discovery_batch(str(task_id), [], [], partial=discovery_partial)
            return task_info, True, 'SUCCESS', "Discovery не нашел evidence-backed терминов."
        merge_mode = settings_for_prompt.get('glossary_merge_mode', 'supplement')
        if phase == 'discovery':
            existing_candidates, new_candidates, skipped_non_terms = partition_canonization_candidates(
                discovered_candidates,
                full_context_glossary,
                non_terms=settings_for_prompt.get('effective_non_terms', []),
            )
            existing_to_save = [] if merge_mode == 'supplement' else existing_candidates
            save_stats = self.worker.task_manager.save_glossary_discovery_batch(
                str(task_id), existing_to_save, new_candidates, partial=discovery_partial
            )
            if merge_mode == 'supplement' and existing_candidates:
                self.worker._post_event('log_message', {'message': f"[DISCOVERY] Supplement: пропущено {len(existing_candidates)} уже известных terms до global merge."})
            if skipped_non_terms:
                self.worker._post_event('log_message', {'message': f"[DISCOVERY] Пропущено {len(skipped_non_terms)} exact candidates из known non-terms до global merge."})
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Сохранено для global dedupe: existing={save_stats['existing']}, new={save_stats['new']}."})
            message = "Discovery завершен; candidates сохранены для global dedupe."
            if discovery_partial:
                message += " Проход частичный."
            return task_info, True, 'glossary_success', message
        new_terms_limit = getattr(self.worker, 'new_terms_limit', 0)
        candidates_to_canonize, selection_stats = select_canonization_candidates(
            discovered_candidates,
            full_context_glossary,
            merge_mode,
            new_terms_limit,
            non_terms=settings_for_prompt.get('effective_non_terms', []),
        )
        if selection_stats['skipped_existing']:
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Supplement: пропущено {selection_stats['skipped_existing']} уже известных terms до canonization API."})
        if selection_stats['skipped_non_terms']:
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Пропущено {selection_stats['skipped_non_terms']} exact candidates из known non-terms до canonization API."})
        if selection_stats['truncated_new']:
            self.worker._post_event('log_message', {'message': f"[DISCOVERY] Лимит новых терминов: до canonization отброшено {selection_stats['truncated_new']}."})
        if not candidates_to_canonize:
            message = "Новых evidence-backed терминов для canonization нет."
            if discovery_partial:
                message += " Discovery был частичным; повторный проход может найти остальные."
            return task_info, True, 'glossary_success', message
        return await self._execute_canonization_phase(
            task_info,
            {'candidates': candidates_to_canonize, 'discovery_partial': discovery_partial},
            settings_for_prompt,
            use_stream=use_stream
        )