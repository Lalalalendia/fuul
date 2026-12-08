# -*- coding: utf-8 -*-
import hashlib
import json
import os
import re
import zipfile
from collections.abc import Iterable
from .text import process_body_tag
GLOSSARY_AUTHORITY_STATUSES = {'DISABLED', 'EMPTY_EXPECTED', 'NOT_GENERATED', 'LOAD_FAILED', 'READY', 'READY_WITH_WARNINGS', 'STALE'}
PROMPT_CONTEXT_STATUSES = {'COMPLETED', 'NOT_APPLICABLE', 'UNAVAILABLE'}
PROMPT_CONTEXT_RISKS = {'NONE', 'LOW', 'MEDIUM', 'HIGH'}
_CJK_ANCHOR_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]{2,16}')
_CJK_TARGET_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]')
def _stable_json_hash(value) -> str:
    # Возвращает короткий стабильный hash JSON-совместимого session snapshot.
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()
def _normalize_glossary_snapshot(raw_glossary) -> dict:
    # Нормализует runtime glossary к source-keyed dict без изменения пользовательских значений.
    if isinstance(raw_glossary, dict):
        return {str(key): value for key, value in raw_glossary.items() if str(key).strip()}
    if isinstance(raw_glossary, list):
        result = {}
        for item in raw_glossary:
            if not isinstance(item, dict):
                continue
            key = item.get('original') or item.get('source') or item.get('key')
            if key:
                result[str(key)] = dict(item)
        return result
    return {}
def build_glossary_authority(settings: dict) -> dict:
    # Кодирует фактический lifecycle glossary snapshot без вывода канона из dynamic-filter флага.
    settings = settings or {}
    load_error = settings.get('glossary_load_error')
    raw_present = 'full_glossary_data' in settings
    glossary = _normalize_glossary_snapshot(settings.get('full_glossary_data'))
    explicitly_disabled = settings.get('glossary_enabled') is False
    dynamic_enabled = bool(settings.get('dynamic_glossary', False))
    generation_expected = bool(
        settings.get('glossary_generation_requested')
        or settings.get('glossary_expected')
        or settings.get('require_generated_glossary')
    )
    empty_confirmed = bool(settings.get('glossary_empty_confirmed', False))
    stale = bool(settings.get('glossary_stale'))
    unresolved_target_keys = []
    required_entry_count = 0
    advisory_entry_count = 0
    session_entry_count = 0
    for source_key, data in glossary.items():
        target = data.get('rus', '') if isinstance(data, dict) else data
        authority_kind = str(data.get('authority') or '').strip().lower() if isinstance(data, dict) else ''
        if authority_kind == 'advisory':
            advisory_entry_count += 1
        elif authority_kind == 'session_canonical':
            session_entry_count += 1
        else:
            required_entry_count += 1
        if target is not None and _CJK_TARGET_RE.search(str(target)):
            unresolved_target_keys.append(source_key)
    if explicitly_disabled:
        status = 'DISABLED'
        reason = 'glossary explicitly disabled'
    elif load_error:
        status = 'LOAD_FAILED'
        reason = str(load_error)
    elif stale and glossary:
        status = 'STALE'
        reason = 'glossary snapshot marked stale'
    elif glossary and unresolved_target_keys:
        status = 'READY_WITH_WARNINGS'
        reason = f'glossary contains {len(unresolved_target_keys)} unresolved CJK target value(s)'
    elif glossary:
        status = 'READY'
        reason = 'non-empty runtime glossary snapshot'
    elif generation_expected and not empty_confirmed:
        status = 'NOT_GENERATED'
        reason = 'glossary was expected but no snapshot is available'
    elif raw_present or empty_confirmed:
        status = 'EMPTY_EXPECTED'
        reason = 'explicit empty glossary snapshot'
    else:
        status = 'DISABLED'
        reason = 'no glossary snapshot supplied'
    authority = {
        'status': status,
        'entry_count': len(glossary),
        'snapshot_hash': _stable_json_hash(glossary) if glossary else None,
        'source': str(settings.get('glossary_source') or 'session_settings'),
        'reason': reason,
        'dynamic_filter_enabled': dynamic_enabled,
        'valid_entry_count': max(0, len(glossary) - len(unresolved_target_keys)),
        'unresolved_target_count': len(unresolved_target_keys),
        'required_entry_count': required_entry_count,
        'advisory_entry_count': advisory_entry_count,
        'session_entry_count': session_entry_count,
    }
    if unresolved_target_keys:
        authority['unresolved_target_keys'] = unresolved_target_keys[:64]
        authority['warning'] = f'Canonical target contains CJK and is excluded from translation authority: {", ".join(unresolved_target_keys[:8])}'
    if load_error:
        authority['load_error'] = str(load_error)
    return authority
def extract_prompt_cjk_anchors(prompt: str) -> list[str]:
    # Извлекает редкие CJK anchors custom prompt для сравнения с текущей книгой и glossary.
    return sorted(set(_CJK_ANCHOR_RE.findall(prompt or '')), key=lambda item: (len(item), item))
def analyze_prompt_context(custom_prompt: str, source_text: str, glossary) -> dict:
    # Выполняет один session-level mismatch preflight и не меняет пользовательский prompt.
    anchors = extract_prompt_cjk_anchors(custom_prompt)
    if not anchors:
        return {'status': 'NOT_APPLICABLE', 'completed': True, 'risk': 'NONE', 'anchors': [], 'missing_anchors': [], 'warning': None}
    glossary_snapshot = _normalize_glossary_snapshot(glossary)
    evidence_text = f"{source_text or ''}\n{' '.join(glossary_snapshot)}"
    missing = [anchor for anchor in anchors if anchor not in evidence_text]
    if not source_text:
        return {
            'status': 'UNAVAILABLE', 'completed': False, 'risk': 'LOW', 'anchors': anchors,
            'missing_anchors': missing, 'warning': 'Не удалось получить source sample для проверки custom prompt.',
        }
    if not missing:
        return {'status': 'COMPLETED', 'completed': True, 'risk': 'NONE', 'anchors': anchors, 'missing_anchors': [], 'warning': None}
    risk = 'HIGH' if len(missing) / max(1, len(anchors)) >= 0.5 else 'MEDIUM'
    warning = (
        '[PROMPT-CONTEXT-WARN] Custom prompt содержит CJK anchors, которых нет в текущем '
        f'source/glossary: {", ".join(missing[:8])}. Prompt сохранен без автоматической замены.'
    )
    return {'status': 'COMPLETED', 'completed': True, 'risk': risk, 'anchors': anchors, 'missing_anchors': missing, 'warning': warning}
def _task_payloads(task_infos: Iterable) -> list[tuple]:
    # Извлекает tuple payloads из task-info либо принимает уже переданные payloads.
    payloads = []
    for item in task_infos or []:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], tuple):
            payloads.append(item[1])
        elif isinstance(item, tuple):
            payloads.append(item)
    return payloads
def collect_task_source_documents(task_infos: Iterable, max_chars: int = 160000, project_manager=None) -> dict:
    # Собирает bounded visible source sample текущих EPUB/repair-задач без provider-вызовов.
    documents = []
    errors = []
    used = 0
    zip_cache = {}
    try:
        for payload in _task_payloads(task_infos):
            if not payload or used >= max_chars:
                continue
            task_type = payload[0]
            chapter_paths = []
            if task_type == 'repair_verify_task':
                quality_store = getattr(project_manager, 'quality_store', None)
                try:
                    candidate = quality_store.get_repair_candidate(int(payload[1])) if quality_store else None
                    draft = quality_store.get_revision(int(candidate['draft_revision_id'])) if candidate else None
                except (KeyError, TypeError, ValueError):
                    draft = None
                if draft:
                    chapter_paths = [(draft['original_path'], draft['source_content'])]
            elif task_type == 'epub_chunk':
                chapter_paths = [(str(payload[2]), str(payload[3]))]
            elif task_type in {'epub', 'epub_batch', 'chapter_context_task'}:
                epub_path = os.fspath(payload[1])
                chapter_names = [payload[2]] if task_type == 'epub' else list(payload[2])
                if epub_path not in zip_cache:
                    try:
                        zip_cache[epub_path] = zipfile.ZipFile(epub_path, 'r')
                    except (OSError, zipfile.BadZipFile) as error:
                        errors.append(f'{epub_path}: {type(error).__name__}: {error}')
                        continue
                archive = zip_cache[epub_path]
                for chapter_path in chapter_names:
                    try:
                        chapter_paths.append((str(chapter_path), archive.read(chapter_path).decode('utf-8', 'ignore')))
                    except (KeyError, OSError, UnicodeError) as error:
                        errors.append(f'{chapter_path}: {type(error).__name__}: {error}')
            for chapter_path, raw_html in chapter_paths:
                try:
                    body = process_body_tag(raw_html, return_parts=False, body_content_only=True)
                except (TypeError, ValueError):
                    body = raw_html
                text = str(body)[:max_chars - used]
                documents.append({'chapter': chapter_path, 'text': text})
                used += len(text)
                if used >= max_chars:
                    break
    finally:
        for archive in zip_cache.values():
            archive.close()
    return {'documents': documents, 'errors': errors, 'truncated': used >= max_chars}
def build_session_preflight(settings: dict, task_infos: Iterable) -> dict:
    # Строит единый immutable session preflight для glossary authority и prompt mismatch.
    source_result = collect_task_source_documents(task_infos, project_manager=settings.get('project_manager'))
    source_text = '\n'.join(document['text'] for document in source_result['documents'])
    glossary_authority = build_glossary_authority(settings)
    prompt_context = analyze_prompt_context(settings.get('custom_prompt', ''), source_text, settings.get('full_glossary_data') or {})
    return {
        'glossary_authority': glossary_authority,
        'prompt_context': prompt_context,
        'source_document_count': len(source_result['documents']),
        'source_sample_hash': hashlib.sha256(source_text.encode('utf-8')).hexdigest() if source_text else None,
        'source_sample_truncated': source_result['truncated'],
        'source_errors': source_result['errors'],
    }