import re
import os
from bs4 import BeautifulSoup, Comment, NavigableString
from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
from full_cycle_app.translation.gemini.utils.atomic_io import atomic_write_text
from full_cycle_app.translation.gemini.utils.translation_gates import blocking_gate_message, run_translation_gates
from full_cycle_app.translation.gemini.utils.targeted_repair import persist_translation_quality
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import finalize_publication_html, strip_source_boilerplate, strip_translation_unit_markers
from full_cycle_app.translation.gemini.utils.text import (
    prettify_html,
    clean_html_content,
    clean_translation_output_artifacts
)
class ResponseParser:
    def __init__(self, worker, log_callback, project_manager=None, task_manager=None, validator_func=None, prompt_builder=None):
        self.worker = worker # <-- ГЛАВНОЕ ИЗМЕНЕНИЕ
        self.log = log_callback
        self.project_manager = project_manager
        self.task_manager = task_manager
        self.validator_func = validator_func
        self.prompt_builder = prompt_builder # <-- Сохраняем ссылку
    def _get_text_length_before(self, element, soup):
        # Считает только видимый текст перед элементом, не включая HTML-комментарии placeholders.
        length = 0
        for prev_element in element.previous_elements:
            if isinstance(prev_element, NavigableString) and not isinstance(prev_element, Comment):
                length += len(str(prev_element))
        return length
    def _restore_missing_media(self, soup, soup_orig, original_marker, data):
        # Восстанавливает потерянный media-тег по исходному родителю и относительной позиции.
        if original_marker is None:
            return False
        expected_parent = data.get('parent_tag')
        rel_pos = data.get('rel_pos', 'MIDDLE')
        current_block = None
        best_anchor = None
        target_node = None
        total_orig_len = len(soup_orig.get_text())
        all_trans_text_nodes = [node for node in soup.find_all(string=True) if not isinstance(node, Comment)]
        total_trans_len = sum(len(str(node)) for node in all_trans_text_nodes)
        if total_orig_len > 0 and total_trans_len > 0:
            pos_ratio = self._get_text_length_before(original_marker, soup_orig) / total_orig_len
            target_char = int(total_trans_len * min(max(pos_ratio, 0.0), 1.0))
            curr_len = 0
            for node in all_trans_text_nodes:
                if curr_len + len(str(node)) >= target_char:
                    target_node = node
                    break
                curr_len += len(str(node))
        if target_node is not None:
            current_block = target_node.find_parent(['p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'blockquote'])
            best_anchor = target_node.find_parent(expected_parent) if expected_parent else current_block
            if best_anchor is None:
                best_anchor = current_block
            if current_block and expected_parent and current_block.name != expected_parent and best_anchor == current_block:
                prev_sib = current_block.find_previous_sibling()
                next_sib = current_block.find_next_sibling()
                if prev_sib and prev_sib.name == expected_parent:
                    best_anchor = prev_sib
                elif next_sib and next_sib.name == expected_parent:
                    best_anchor = next_sib
        if best_anchor is None and expected_parent:
            anchors = soup.find_all(expected_parent)
            if anchors:
                best_anchor = anchors[0] if rel_pos in ('START', 'SOLO', 'MIDDLE') else anchors[-1]
        if best_anchor is None:
            best_anchor = soup.body
        if best_anchor is None:
            return False
        restored_tag = BeautifulSoup(data['tag_str'], 'html.parser').find(['img', 'svg', 'picture'])
        if restored_tag is None:
            return False
        if rel_pos in ('START', 'SOLO'):
            best_anchor.insert(0, restored_tag)
            self.log(f"  -> Медиа восстановлено в НАЧАЛО <{best_anchor.name}>.")
        elif rel_pos == 'END':
            best_anchor.append(restored_tag)
            self.log(f"  -> Медиа восстановлено в КОНЕЦ <{best_anchor.name}>.")
        elif target_node is not None and best_anchor == current_block:
            insert_point = target_node.parent if target_node.parent != best_anchor else target_node
            try:
                insert_point.insert_before(restored_tag)
                self.log(f"  -> Медиа восстановлено ВНУТРИ <{best_anchor.name}>.")
            except ValueError:
                best_anchor.append(restored_tag)
        else:
            best_anchor.append(restored_tag)
        return True
    def _restore_media_from_placeholders(self, translated_content, original_content_for_map_building, prepared_provider=None):
        # Reuses the exact provider placeholder maps when available and falls back to legacy map reconstruction for batch/older callers.
        if not self.prompt_builder:
            return translated_content
        if prepared_provider is not None:
            media_map = dict(prepared_provider.media_map)
            link_map = dict(prepared_provider.link_map)
        else:
            media_map, link_map = self.prompt_builder._replace_media_with_placeholders(original_content_for_map_building, return_maps=True)
        restored_content = translated_content
        lost_media = []
        for placeholder, data in media_map.items():
            if placeholder in restored_content:
                restored_content = restored_content.replace(placeholder, data['tag_str'])
            else:
                lost_media.append((placeholder, data))
        if lost_media:
            self.log(f"[WARN] Обнаружено {len(lost_media)} потерянных медиа. Выполняется позиционное восстановление.")
        if not link_map and not lost_media:
            return restored_content
        soup = BeautifulSoup(restored_content, 'html.parser')
        restored_ids = set()
        placeholder_links = soup.find_all('a', id=lambda x: x and x.startswith('link_'))
        for tag in placeholder_links:
            pid = tag.get('id')
            if pid in link_map:
                data = link_map[pid]
                new_soup = BeautifulSoup(data['tag_str'], 'html.parser')
                if new_soup.a:
                    if tag.contents:
                        new_soup.a.clear()
                        new_soup.a.extend([child for child in tag.contents])
                    tag.replace_with(new_soup.a)
                    restored_ids.add(pid)
        lost_link_ids = set(link_map.keys()) - restored_ids
        if lost_link_ids:
            self.log(f"[WARN] Обнаружено {len(lost_link_ids)} потерянных ссылок. Автовосстановление пропущено, чтобы не дублировать исходный текст.")
        if lost_media:
            orig_with_ph = prepared_provider.content_with_placeholders if prepared_provider is not None else self.prompt_builder._replace_media_with_placeholders(original_content_for_map_building)
            soup_orig = BeautifulSoup(orig_with_ph, 'html.parser')
            for placeholder, data in lost_media:
                marker_text = placeholder.removeprefix('<!--').removesuffix('-->').strip()
                original_marker = soup_orig.find(string=lambda value: isinstance(value, Comment) and value.strip() == marker_text)
                self._restore_missing_media(soup, soup_orig, original_marker, data)
        return str(soup)
    def _validate_boundary_sequence(self, translated_full_text, expected_last_id):
        # Отклоняет ambiguous batch boundaries, сохраняя допустимую partial salvage при пропущенном маркере.
        marker_ids = [int(match.group(1)) for match in re.finditer(r'<!--\s*(\d+)\s*-->', translated_full_text)]
        if len(marker_ids) != len(set(marker_ids)):
            return False, 'обнаружены повторяющиеся маркеры'
        if marker_ids != sorted(marker_ids):
            return False, 'нарушен порядок маркеров'
        if any(marker_id > expected_last_id for marker_id in marker_ids):
            return False, 'обнаружен неожиданный номер маркера'
        return True, ''
    def unpack_and_validate_batch(self, translated_full_text, chapter_list, original_contents):
        # Разбирает batch fail-closed, изолирует ожидаемую рассинхронизацию chapter map и не маскирует programming errors.
        """
        Анализирует ответ API.
        Версия с ИСПРАВЛЕННЫМ ПОРЯДКОМ ОПЕРАЦИЙ.
        """
        report = {'successful': [], 'failed': []}
        sequence_valid, sequence_reason = self._validate_boundary_sequence(translated_full_text, len(chapter_list))
        if not sequence_valid:
            reason = f"Некорректная последовательность маркеров: {sequence_reason}"
            report['failed'] = [(chapter_path, reason) for chapter_path in chapter_list]
            return report
        markers_map = self._find_boundary_markers(translated_full_text)
        for i, chapter_path in enumerate(chapter_list):
            start_marker_info = markers_map.get(i)
            end_marker_info = markers_map.get(i + 1)
            if start_marker_info is None or end_marker_info is None:
                report['failed'].append((chapter_path, "Маркеры не найдены"))
                continue
            start_pos, end_pos = start_marker_info[1], end_marker_info[0]
            extracted_block_raw = translated_full_text[start_pos:end_pos].strip()
            raw_body_from_ai = clean_html_content(extracted_block_raw, is_html=True)
            if not raw_body_from_ai:
                report['failed'].append((chapter_path, "Пустой контент (body)"))
                continue
            try:
                original_content = original_contents[chapter_path]
            except KeyError as error:
                report['failed'].append((chapter_path, f"Ошибка обработки: {error}"))
                continue
            original_body = strip_source_boilerplate(clean_html_content(original_content, is_html=True), current_chapter_path=chapter_path)
            original_with_placeholders = self.prompt_builder._replace_media_with_placeholders(original_body)
            if self.validator_func:
                is_valid, reason, validated_html = self.validator_func(original_with_placeholders, raw_body_from_ai)
                if not is_valid:
                    report['failed'].append((chapter_path, f"Валидация: {reason}"))
                    continue
                raw_body_from_ai = validated_html
            gate_findings = run_translation_gates(
                original_body,
                raw_body_from_ai,
                context_manager=getattr(self.worker, 'context_manager', None),
                current_chapters_list=[chapter_path],
            )
            for finding in gate_findings:
                if not finding.get('blocking'):
                    self.log(f"[QA-WARN] {chapter_path}: {finding['code']}: {finding['message']}")
            gate_error = blocking_gate_message(gate_findings)
            if gate_error:
                report['failed'].append((chapter_path, f"Детерминированный QA: {gate_error}"))
                continue
            restored_body_str = self._restore_media_from_placeholders(raw_body_from_ai, original_content)
            final_html = ""
            soup_original_full = BeautifulSoup(original_content, 'html.parser')
            if soup_original_full.body:
                restored_body_soup = BeautifulSoup(restored_body_str, 'html.parser').body
                if not restored_body_soup:
                    report['failed'].append((chapter_path, "Ошибка парсинга body"))
                    continue
                soup_original_full.body.replace_with(restored_body_soup)
                final_html = str(soup_original_full)
            else:
                final_html = restored_body_str
            report['successful'].append({
                'original_path': chapter_path,
                'final_html': final_html
            })
        return report
    def process_and_save_single_file(self, translated_body_content, original_full_content, prefix_html, suffix_html, output_path, original_internal_path, version_suffix, semantic_audit_result=None, repair_outcome=None, document_id=None, content_prettified=False, provenance=None):
        # Проверяет provenance до замены файла и затем публикует exact quality-checked HTML.
        """
        Собирает финальный файл и сохраняет результат.
        НЕ занимается восстановлением медиа (оно происходит раньше).
        """
        final_html_to_write = clean_translation_output_artifacts(strip_translation_unit_markers(prefix_html + translated_body_content + suffix_html))
        use_prettify = getattr(self.worker, "use_prettify", False)
        if use_prettify and not content_prettified:
            final_html_to_write = prettify_html(final_html_to_write)
        try:
            final_html_to_write = finalize_publication_html(original_full_content, final_html_to_write, current_chapter_path=original_internal_path)
        except ValueError as exc:
            raise ValidationFailedError(str(exc)) from exc
        quality_store = getattr(self.project_manager, 'quality_store', None) if self.project_manager else None
        publication_provenance = provenance or []
        if repair_outcome and repair_outcome.get('pending_verify'):
            publication_provenance = repair_outcome.get('draft_provenance') or publication_provenance
        elif repair_outcome and repair_outcome.get('attempted') and repair_outcome.get('succeeded'):
            publication_provenance = repair_outcome.get('final_provenance') or publication_provenance
        if quality_store and publication_provenance:
            if document_id is None:
                document_id = quality_store.register_source_document(original_internal_path, original_full_content)
            quality_store.validate_translation_provenance(document_id, publication_provenance)
        atomic_write_text(output_path, final_html_to_write, encoding="utf-8")
        revision_id = None
        if self.project_manager:
            if quality_store:
                quality_repair_outcome = dict(repair_outcome) if repair_outcome else None
                if quality_repair_outcome and use_prettify and not content_prettified and quality_repair_outcome.get('draft_html'):
                    quality_repair_outcome['draft_html'] = prettify_html(quality_repair_outcome['draft_html'])
                revision_id = persist_translation_quality(
                    quality_store,
                    original_path=original_internal_path,
                    source_content=original_full_content,
                    translated_content=final_html_to_write,
                    version_suffix=version_suffix,
                    provider_id=getattr(self.worker, 'api_provider_name', None),
                    semantic_audit_result=semantic_audit_result,
                    repair_outcome=quality_repair_outcome,
                    document_id=document_id,
                    provenance=provenance,
                )
            relative_path = os.path.relpath(output_path, self.project_manager.project_folder)
            self.project_manager.register_translation(
                original_internal_path=original_internal_path,
                version_suffix=version_suffix,
                translated_relative_path=relative_path
            )
        return revision_id, final_html_to_write
    def _find_boundary_markers(self, text):
        """Находит все атомарные маркеры и возвращает их карту позиций."""
        markers_map = {}
        pattern = re.compile(r'<!--\s*(\d+)\s*-->')
        for match in pattern.finditer(text):
            marker_id = int(match.group(1))
            # Теперь сохраняем кортеж: (начало_маркера, конец_маркера)
            markers_map[marker_id] = (match.start(), match.end())
        return markers_map
