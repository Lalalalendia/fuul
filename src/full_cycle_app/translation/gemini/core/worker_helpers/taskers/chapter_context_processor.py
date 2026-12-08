from __future__ import annotations

import json
import zipfile

from .base_processor import BaseTaskProcessor
from full_cycle_app.translation.gemini.api.errors import PartialGenerationError, ValidationFailedError
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter
from full_cycle_app.translation.gemini.utils.chapter_context import (
    build_chapter_context_prompt,
    context_conflict_fingerprint,
    context_is_current,
    detect_glossary_context_conflicts,
    describe_context_response_shape,
    glossary_fingerprint,
    make_snapshot,
    normalize_predecessor_dependency,
    validate_context_response,
)
from full_cycle_app.translation.gemini.utils.text import clean_html_content


class ChapterContextProcessor(BaseTaskProcessor):
    def _effective_glossary_for_chapter(self, chapter_path: str):
        base = getattr(self.worker, 'full_glossary_data', {}) or {}
        context_manager = getattr(self.worker, 'context_manager', None)
        apply_versioning = getattr(context_manager, '_apply_versioning', None)
        if callable(apply_versioning):
            try:
                return apply_versioning(base, [chapter_path])
            except (KeyError, TypeError, ValueError):
                return base
        return base

    def _extract_documents(self, epub_path: str, chapter_paths, predecessors=None) -> tuple[list[dict], dict[str, str]]:
        documents = []
        raw_by_path: dict[str, str] = {}
        predecessor_map = predecessors if isinstance(predecessors, dict) else {}
        try:
            with zipfile.ZipFile(epub_path, 'r') as archive:
                for index, chapter_path in enumerate(chapter_paths):
                    normalized = str(chapter_path or '').replace('\\', '/')
                    raw_html = archive.read(chapter_path).decode('utf-8', 'ignore')
                    prepared = prepare_source_chapter(raw_html, original_path=normalized)
                    documents.append({
                        'id': f'c{index}',
                        'chapter_path': normalized,
                        'source_hash': prepared.source_hash,
                        'text': '\n'.join(prepared.visible_text_nodes),
                        'predecessor': normalize_predecessor_dependency(predecessor_map.get(normalized)),
                    })
                    raw_by_path[normalized] = raw_html
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            raise RuntimeError(f'chapter context source read failed: {exc}') from exc
        return documents, raw_by_path

    @staticmethod
    def _salvage_complete_entries(json_text: str) -> dict:
        # Извлекает root entries независимо: один синтаксически поврежденный cN не должен
        # скрывать последующие полностью валидные cN+1/cN+2 и заставлять повторять их API-вызовом.
        text = (json_text or '').strip()
        if not text.startswith('{'):
            raise ValidationFailedError('chapter context partial response is not a JSON object')
        decoder = json.JSONDecoder()
        result = {}
        index = 1

        def value_end(start: int) -> int | None:
            while start < len(text) and text[start].isspace():
                start += 1
            if start >= len(text):
                return None
            if text[start] not in '[{':
                try:
                    _, end = decoder.raw_decode(text, start)
                    return end
                except json.JSONDecodeError:
                    return None
            stack = []
            in_string = False
            escaped = False
            pairs = {'{': '}', '[': ']'}
            for pos in range(start, len(text)):
                char = text[pos]
                if in_string:
                    if escaped:
                        escaped = False
                    elif char == '\\':
                        escaped = True
                    elif char == '"':
                        in_string = False
                    continue
                if char == '"':
                    in_string = True
                    continue
                if char in pairs:
                    stack.append(pairs[char])
                    continue
                if char in '}]':
                    if not stack or char != stack[-1]:
                        return None
                    stack.pop()
                    if not stack:
                        return pos + 1
            return None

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
            end = value_end(index)
            if end is None:
                break
            candidate = text[index:end]
            try:
                value = json.loads(candidate)
            except json.JSONDecodeError:
                # Value boundary is still known, so skip only this broken root entry.
                index = end
                continue
            result[key] = value
            index = end
        if not result:
            raise ValidationFailedError('chapter context partial JSON has no complete entries')
        return result

    def _persist_conflicts(self, project_manager, chapter_path: str, snapshot: dict, glossary_hash: str) -> list[dict]:
        conflicts = detect_glossary_context_conflicts(
            snapshot,
            self._effective_glossary_for_chapter(chapter_path),
            chapter_path=chapter_path,
        )
        project_manager.save_chapter_context_conflicts(
            chapter_path,
            context_fingerprint=str(snapshot.get('context_fingerprint') or ''),
            glossary_fingerprint=glossary_hash,
            conflict_fingerprint=context_conflict_fingerprint(conflicts),
            conflicts=conflicts,
        )
        return conflicts

    async def _request_context(self, prompt: str, log_prefix: str, use_stream: bool) -> tuple[dict, bool]:
        partial = False
        try:
            raw_response = await self.worker.api_handler_instance.execute_api_call(
                prompt,
                log_prefix,
                allow_incomplete=False,
                use_stream=use_stream,
                request_role='semantic_preflight',
            )
        except PartialGenerationError as exc:
            if bool(getattr(exc, 'is_network_partial', False)):
                raise
            raw_response = exc.partial_text
            partial = True
            if not raw_response:
                raise ValidationFailedError('chapter context response ended before a usable JSON entry') from exc
        json_text = clean_html_content(raw_response)
        try:
            payload = json.loads(json_text)
        except json.JSONDecodeError:
            payload = self._salvage_complete_entries(json_text)
            partial = True
        if not isinstance(payload, (dict, list)):
            raise ValidationFailedError('chapter context response must be a JSON object or array with explicit chapter ids')
        return payload, partial

    async def execute(self, task_info, use_stream=True):
        task_id, task_payload = task_info
        if len(task_payload) < 3:
            raise ValueError(f'invalid chapter_context_task payload: {task_payload}')
        epub_path = str(task_payload[1] or '')
        chapter_paths = list(task_payload[2] or ())
        project_manager = getattr(self.worker, 'project_manager', None)
        if project_manager is None:
            raise RuntimeError('chapter context task requires project_manager')
        glossary_hash = glossary_fingerprint(getattr(self.worker, 'full_glossary_data', {}) or {})
        metadata = task_payload[3] if len(task_payload) > 3 and isinstance(task_payload[3], dict) else {}
        predecessors = metadata.get('predecessors') if isinstance(metadata.get('predecessors'), dict) else {}
        documents, raw_by_path = self._extract_documents(epub_path, chapter_paths, predecessors)
        suspicious_source_chars = sum(
            1 for document in documents for char in str(document.get('text') or '') if '\uac00' <= char <= '\ud7af'
        )
        if suspicious_source_chars:
            self.worker._post_event('log_message', {
                'message': (
                    f'[SEMANTIC-PREFLIGHT-WARN] source contains {suspicious_source_chars} Hangul codepoint(s). '
                    'They remain source evidence for context, but any semantic term containing them is excluded from SESSION_CANONICAL.'
                )
            })
        pending = []
        cached = 0
        conflict_count = 0
        conflict_chapters = 0
        for document in documents:
            snapshot = project_manager.load_chapter_context(document['chapter_path'])
            if context_is_current(
                snapshot,
                source_hash=document['source_hash'],
                glossary_hash=glossary_hash,
                predecessor=document.get('predecessor'),
            ):
                cached += 1
                conflicts = self._persist_conflicts(project_manager, document['chapter_path'], snapshot, glossary_hash)
                if conflicts:
                    conflict_chapters += 1
                    conflict_count += len(conflicts)
            else:
                pending.append(document)
        if not pending:
            self.worker._post_event('log_message', {'message': f'[CHAPTER-CONTEXT] cache hit: {cached}/{len(documents)} chapters.'})
            if conflict_count:
                self.worker._post_event('log_message', {
                    'message': (
                        f'[CHAPTER-CONTEXT-CONFLICT] unresolved={conflict_count} across={conflict_chapters} chapter(s); '
                        'glossary unchanged; registry=chapter_context_conflicts.json.'
                    )
                })
            return task_info, True, 'context_success', 'Chapter context already current.'

        pending_paths = [doc['chapter_path'] for doc in pending]
        pending_html = {path: raw_by_path[path] for path in pending_paths}
        fallback_text = '\n\n-----\n\n'.join(doc['text'] for doc in pending)
        glossary_context = self.worker.prompt_builder._build_batch_translation_context(
            pending_html,
            pending_paths,
            fallback_text,
        )
        first_pending = pending[0]
        first_dependency = normalize_predecessor_dependency(first_pending.get('predecessor'))
        predecessor_anchor = {}
        predecessor_path = first_dependency.get('chapter_path') or ''
        if predecessor_path:
            source_by_path = {str(doc.get('chapter_path') or ''): str(doc.get('text') or '') for doc in documents}
            configured_anchor = metadata.get('predecessor_anchor') if isinstance(metadata.get('predecessor_anchor'), dict) else {}
            anchor_source = source_by_path.get(predecessor_path, '')
            if not anchor_source and str(configured_anchor.get('chapter_path') or '').replace('\\', '/') == predecessor_path:
                anchor_source = str(configured_anchor.get('source') or '')
            predecessor_anchor = {
                'chapter_path': predecessor_path,
                'source': anchor_source,
                'translation_tail': first_dependency.get('translation_tail') or '',
            }
        prompt = build_chapter_context_prompt(
            pending,
            glossary_context,
            predecessor_anchor=predecessor_anchor,
        )
        payload, partial = await self._request_context(
            prompt,
            f'Chapter context: {len(pending)} chapter(s)',
            use_stream,
        )
        valid_rows, invalid_ids = validate_context_response(payload, pending)
        for row in valid_rows:
            snapshot = make_snapshot(
                chapter_path=row['chapter_path'],
                source_hash=row['source_hash'],
                glossary_hash=glossary_hash,
                context=row['context'],
                predecessor=row.get('predecessor'),
                semantic_terms=row.get('semantic_terms'),
            )
            project_manager.save_chapter_context(row['chapter_path'], snapshot)
            conflicts = self._persist_conflicts(project_manager, row['chapter_path'], snapshot, glossary_hash)
            if conflicts:
                conflict_chapters += 1
                conflict_count += len(conflicts)
        if valid_rows:
            self.worker._post_event('log_message', {'message': f'[SEMANTIC-PREFLIGHT] saved={len(valid_rows)}, cached={cached}, requested={len(pending)}, terms={sum(len(row.get("semantic_terms") or []) for row in valid_rows)}.'})
            if conflict_count:
                self.worker._post_event('log_message', {
                    'message': (
                        f'[CHAPTER-CONTEXT-CONFLICT] unresolved={conflict_count} across={conflict_chapters} chapter(s); '
                        'glossary unchanged; registry=chapter_context_conflicts.json.'
                    )
                })
        if invalid_ids:
            missing = ', '.join(invalid_ids[:8])
            shape = describe_context_response_shape(payload)
            self.worker._post_event('log_message', {
                'message': (
                    f'[CHAPTER-CONTEXT] response-shape={shape}; valid={len(valid_rows)}/{len(pending)}; '
                    f'missing={missing}.'
                )
            })
            raise ValidationFailedError(
                f'chapter context batch incomplete ({missing}); saved={len(valid_rows)}; retry will request only missing chapters'
            )
        if partial:
            self.worker._post_event('log_message', {
                'message': f'[CHAPTER-CONTEXT] partial response salvaged completely: saved={len(valid_rows)}/{len(pending)}.'
            })
        return task_info, True, 'context_success', f'Semantic preflight saved for {len(valid_rows)} chapter(s).'
