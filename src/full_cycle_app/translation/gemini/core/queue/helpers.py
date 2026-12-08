from __future__ import annotations

import json
import os
import uuid
from collections import Counter

def _payload_json_default(obj):
    # Сериализует только действительно не-JSON значение, допустимое в task payload.
    if isinstance(obj, uuid.UUID):
        return str(obj)
    raise TypeError(f'Object of type {obj.__class__.__name__} is not JSON serializable')

def _encode_payload(payload) -> str:
    # Кодирует task payload в канонический JSON array/object без фиктивного tuple-tagging.
    return json.dumps(payload, default=_payload_json_default)

def _decode_payload(payload_json: str):
    # Декодирует task payload в обычные JSON-типы, которые фактически использует queue runtime.
    return json.loads(payload_json)

def _task_type_from_payload(payload) -> str:
    # Материализует тип задачи отдельно от JSON payload для SQL hot-path агрегатов.
    values = payload if isinstance(payload, (list, tuple)) else ()
    return str(values[0]) if values and values[0] is not None else 'unknown'

def _payload_with_recovery_checkpoint(payload, checkpoint):
    # Возвращает task payload с единым recovery_checkpoint metadata без потери task-specific полей.
    values = list(payload)
    task_type = values[0] if values else None
    index = 8 if task_type == 'epub_chunk' else 3 if task_type == 'epub' else len(values)
    while len(values) <= index:
        values.append(None)
    existing = values[index] if isinstance(values[index], dict) else {}
    metadata = dict(existing)
    metadata['recovery_checkpoint'] = checkpoint
    values[index] = metadata
    return tuple(values)

def _fresh_retry_used(payload) -> bool:
    # Проверяет session-local marker единственного полного повтора после terminal targeted recovery.
    values = payload if isinstance(payload, (list, tuple)) else ()
    task_type = values[0] if values else None
    index = 3 if task_type == 'epub' else 8 if task_type == 'epub_chunk' else None
    if index is None or len(values) <= index or not isinstance(values[index], dict):
        return False
    return bool(values[index].get('fresh_retry_used'))

def _payload_for_fresh_translation_retry(payload, *, reason: str = 'terminal_targeted_recovery'):
    # Строит ровно один fresh EPUB retry: удаляет recovery checkpoint, но сохраняет прочие metadata/guard marker.
    values = list(payload) if isinstance(payload, (list, tuple)) else []
    if not values or values[0] != 'epub':
        return None
    index = 3
    while len(values) <= index:
        values.append(None)
    metadata = dict(values[index]) if isinstance(values[index], dict) else {}
    if metadata.get('fresh_retry_used'):
        return None
    metadata.pop('recovery_checkpoint', None)
    metadata.pop('partial_translation', None)
    metadata['fresh_retry_used'] = True
    metadata['fresh_retry_origin'] = str(reason or 'terminal_targeted_recovery')
    values[index] = metadata
    del values[index + 1:]
    return tuple(values)

def _translation_debt_source_chars(payload) -> int:
    # Считает materialized char-cost debt payload один раз на границе записи/миграции.
    if not isinstance(payload, dict):
        return 0
    source_texts = payload.get('source_texts') or ()
    return sum(len(str(value)) for value in source_texts) + len(str(payload.get('current_translation') or ''))

def _glossary_task_phase(payload) -> str | None:
    # Возвращает явную фазу двухстадийной glossary-задачи, не затрагивая legacy payload.
    if not payload or payload[0] != 'glossary_batch_task' or len(payload) < 4 or not isinstance(payload[3], dict):
        return None
    phase = payload[3].get('phase')
    return phase if phase in {'discovery', 'canonization'} else None

def _compact_task_state_diagnostic_data(full_state, previous_signatures: dict, revision: int) -> tuple[dict, dict]:
    # Строит диагностический diff очереди только из task id/status/errors без чтения тяжелого payload.
    status_counts = Counter()
    current_signatures = {}
    for item in full_state if isinstance(full_state, list) else ():
        if isinstance(item, dict):
            task_id = str(item.get('task_id') or '')
            if not task_id:
                continue
            status = str(item.get('status') or '')
            errors = item.get('errors', {}) if isinstance(item.get('errors'), dict) else {}
            signature = (status, tuple(sorted((str(key), str(value)) for key, value in errors.items())))
            current_signatures[task_id] = signature
            status_counts[status] += 1
            continue
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        task_info, status = item[0], str(item[1])
        if not isinstance(task_info, (list, tuple)) or not task_info:
            continue
        task_id = str(task_info[0])
        details = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
        errors = details.get('errors', {}) if isinstance(details.get('errors', {}), dict) else {}
        signature = (status, tuple(sorted((str(key), str(value)) for key, value in errors.items())))
        current_signatures[task_id] = signature
        status_counts[status] += 1
    changed_task_ids = sorted(task_id for task_id, signature in current_signatures.items() if previous_signatures.get(task_id) != signature)
    removed_task_ids = sorted(set(previous_signatures) - set(current_signatures))
    return {
        'revision': max(0, int(revision or 0)),
        'total_tasks': len(current_signatures),
        'status_counts': dict(sorted(status_counts.items())),
        'changed_task_ids': changed_task_ids,
        'removed_task_ids': removed_task_ids,
    }, current_signatures

def _task_ui_projection(task_id, payload, status: str, details: dict, sequence: int, priority: int = 0) -> dict:
    # Преобразует durable task payload в компактную UI-проекцию без source/recovery данных.
    values = payload if isinstance(payload, (list, tuple)) else ()
    task_type = _task_type_from_payload(values)
    chapter_paths = []
    chunk_index = None
    chunk_total = None
    original_filename = ''
    title = ''
    preview = ''
    glossary_phase = ''
    glossary_candidate_count = 0
    if task_type in {'epub', 'epub_chunk'}:
        original_filename = os.path.basename(str(values[1])) if len(values) > 1 else ''
        if len(values) > 2:
            chapter_paths = [str(values[2])]
        if task_type == 'epub_chunk':
            chunk_index = values[4] if len(values) > 4 else None
            chunk_total = values[5] if len(values) > 5 else None
    elif task_type in {'epub_batch', 'glossary_batch_task', 'chapter_context_task'}:
        original_filename = os.path.basename(str(values[1])) if len(values) > 1 else ''
        chapter_paths = [str(path) for path in (values[2] if len(values) > 2 and isinstance(values[2], (list, tuple)) else ())]
        if task_type == 'glossary_batch_task':
            metadata = values[3] if len(values) > 3 and isinstance(values[3], dict) else {}
            glossary_phase = str(metadata.get('phase') or '')
            candidates = metadata.get('candidates') if isinstance(metadata.get('candidates'), list) else []
            glossary_candidate_count = len(candidates)
    elif task_type == 'raw_text_translation':
        title = str(values[3] or 'Прямой перевод') if len(values) > 3 else 'Прямой перевод'
        preview = str(values[2] or '')[:100] if len(values) > 2 else ''
    ui_status = {'completed': 'success', 'failed': 'error'}.get(status, status)
    errors = details.get('errors', {}) if isinstance(details, dict) and isinstance(details.get('errors'), dict) else {}
    if task_type == 'glossary_batch_task' and ui_status == 'success':
        ui_status = 'glossary_success'
    return {
        'task_id': uuid.UUID(str(task_id)),
        'sequence': int(sequence or 0),
        'priority': int(priority or 0),
        'status': ui_status,
        'task_type': task_type,
        'chapter_paths': chapter_paths,
        'original_filename': original_filename,
        'chunk_index': chunk_index,
        'chunk_total': chunk_total,
        'title': title,
        'preview': preview,
        'glossary_phase': glossary_phase,
        'glossary_candidate_count': int(glossary_candidate_count),
        'errors': dict(errors),
    }
