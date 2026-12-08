# -*- coding: utf-8 -*-
import re
import unicodedata
CYRILLIC_RE = re.compile(r'[а-яА-ЯёЁ]')
_WORD_CHAR_RE = re.compile(r'\w', re.UNICODE)
_CJK_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\u3040-\u30ff\uac00-\ud7a3]')
def normalize_source_key(value) -> str:
    # Нормализует source-term единообразно для glossary dedupe и exact knowledge lookup.
    term = str(value).strip() if value is not None else ''
    return unicodedata.normalize('NFKC', term).casefold() if term else ''
def _contains_exact_source_key(text: str, key: str) -> bool:
    # Проверяет exact source candidate без запрета более длинных строк, содержащих тот же non-term.
    if not text or not key:
        return False
    normalized_text = unicodedata.normalize('NFKC', text)
    normalized_key = unicodedata.normalize('NFKC', key)
    if _CJK_RE.search(normalized_key):
        return normalized_key in normalized_text
    escaped = re.escape(normalized_key)
    left = r'(?<!\w)' if _WORD_CHAR_RE.match(normalized_key[0]) else ''
    right = r'(?!\w)' if _WORD_CHAR_RE.match(normalized_key[-1]) else ''
    return re.search(left + escaped + right, normalized_text, re.IGNORECASE) is not None
def select_known_non_terms_for_source(non_terms: list[str], source_documents: list[dict]) -> list[str]:
    # Возвращает только known non-terms, которые exact-вхождением реально присутствуют в текущем source batch.
    source_text = '\n'.join(str(document.get('text', '')) for document in source_documents)
    seen = set()
    selected = []
    for value in non_terms or []:
        term = str(value).strip() if value is not None else ''
        normalized = normalize_source_key(term)
        if term and normalized not in seen and _contains_exact_source_key(source_text, term):
            seen.add(normalized)
            selected.append(term)
    return selected
def select_known_glossary_terms_for_source(full_context_glossary: list[dict], source_documents: list[dict]) -> list[str]:
    # Возвращает только локально authoritative known keys; cross-project advisory не блокирует discovery текущей книги.
    source_text = '\n'.join(str(document.get('text', '')) for document in source_documents)
    seen = set()
    selected = []
    for item in full_context_glossary or []:
        if not isinstance(item, dict):
            continue
        if str(item.get('authority') or '').strip().lower() == 'advisory':
            continue
        term = str(item.get('original') or '').strip()
        normalized = normalize_source_key(term)
        if term and normalized not in seen and _contains_exact_source_key(source_text, term):
            seen.add(normalized)
            selected.append(term)
    return selected
def validate_discovery_candidates(payload: dict, source_documents: list[dict]) -> tuple[list[dict], list[dict]]:
    # Оставляет только candidates с точным source key, типом и дословным evidence из одной главы.
    if not isinstance(payload, dict):
        raise ValueError('Discovery response должен быть JSON-объектом.')
    validated = []
    rejected = []
    for original, value in payload.items():
        if not isinstance(original, str) or not original or original != original.strip():
            rejected.append({'original': original, 'reason': 'некорректный exact source key'})
            continue
        if not isinstance(value, dict):
            rejected.append({'original': original, 'reason': 'candidate value не является объектом'})
            continue
        entity_type = value.get('type') or value.get('entity_type')
        evidence = value.get('evidence')
        if not isinstance(entity_type, str) or not entity_type.strip():
            rejected.append({'original': original, 'reason': 'отсутствует type'})
            continue
        if not isinstance(evidence, str) or not evidence:
            rejected.append({'original': original, 'reason': 'отсутствует evidence'})
            continue
        if original not in evidence:
            rejected.append({'original': original, 'reason': 'evidence не содержит exact source key'})
            continue
        matched = None
        for document in source_documents:
            chapter_text = document.get('text', '')
            evidence_start = chapter_text.find(evidence)
            if evidence_start >= 0:
                matched = (document.get('chapter', ''), evidence_start, evidence_start + len(evidence))
                break
        if matched is None:
            rejected.append({'original': original, 'reason': 'evidence отсутствует в source'})
            continue
        chapter_path, evidence_start, evidence_end = matched
        validated.append({
            'original': original,
            'type': entity_type.strip(),
            'evidence': evidence,
            'chapter_path': chapter_path,
            'evidence_start': evidence_start,
            'evidence_end': evidence_end,
        })
    return validated, rejected
def partition_canonization_candidates(candidates: list[dict], full_context_glossary: list[dict], non_terms: list[str] | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    # Делит candidates на existing/new/non-term, не считая cross-project advisory локально установленным каноном.
    existing = {
        normalize_source_key(item.get('original')) for item in full_context_glossary
        if item.get('original') and str(item.get('authority') or '').strip().lower() != 'advisory'
    }
    known_non_terms = {normalize_source_key(value) for value in (non_terms or []) if value is not None and str(value).strip()}
    existing_candidates = []
    new_candidates = []
    skipped_non_terms = []
    for candidate in candidates:
        normalized = normalize_source_key(candidate['original'])
        if normalized in existing:
            existing_candidates.append(candidate)
        elif normalized in known_non_terms:
            skipped_non_terms.append(candidate)
        else:
            new_candidates.append(candidate)
    return existing_candidates, new_candidates, skipped_non_terms
def select_canonization_candidates(candidates: list[dict], full_context_glossary: list[dict], merge_mode: str, new_terms_limit: int = 0, non_terms: list[str] | None = None) -> tuple[list[dict], dict]:
    # Применяет glossary/non-term knowledge, merge-mode и лимит до дорогого canonization API-вызова.
    existing_candidates, new_candidates, skipped_non_terms = partition_canonization_candidates(
        candidates, full_context_glossary, non_terms=non_terms
    )
    if new_terms_limit and new_terms_limit > 0:
        limited_new = new_candidates[:new_terms_limit]
    else:
        limited_new = new_candidates
    if merge_mode == 'supplement':
        selected = limited_new
    else:
        selected = existing_candidates + limited_new
    stats = {
        'existing_discovered': len(existing_candidates),
        'new_discovered': len(new_candidates),
        'skipped_existing': len(existing_candidates) if merge_mode == 'supplement' else 0,
        'skipped_non_terms': len(skipped_non_terms),
        'truncated_new': len(new_candidates) - len(limited_new),
    }
    return selected, stats
def build_canonization_target(candidates: list[dict]) -> str:
    # Сериализует evidence-backed candidates; primary evidence сохраняет старую схему,
    # а до двух дополнительных контекстов дают canonizer-у больше данных по книге.
    import json
    payload = {}
    for candidate in candidates:
        target = {
            'type': candidate['type'],
            'evidence': candidate['evidence'],
            'chapter': candidate['chapter_path'],
        }
        additional_contexts = []
        for context in candidate.get('additional_evidence', []):
            if not isinstance(context, dict):
                continue
            evidence = str(context.get('evidence') or '').strip()
            if not evidence:
                continue
            additional_contexts.append({
                'type': str(context.get('type') or ''),
                'evidence': evidence,
                'chapter': str(context.get('chapter_path') or ''),
            })
        if additional_contexts:
            target['additional_contexts'] = additional_contexts[:2]
        payload[candidate['original']] = target
    return json.dumps(payload, ensure_ascii=False, indent=2)
def validate_canonization_result(payload: dict, allowed_candidates: list[dict], force_accept: bool = False) -> tuple[list[dict], list[dict]]:
    # Принимает canonical decisions только для ранее подтвержденных discovery keys.
    if not isinstance(payload, dict):
        raise ValueError('Canonization response должен быть JSON-объектом.')
    allowed = {candidate['original'] for candidate in allowed_candidates}
    validated = []
    rejected = []
    for original, value in payload.items():
        if original not in allowed:
            rejected.append({'original': original, 'reason': 'ключ не прошел discovery'})
            continue
        if not isinstance(value, dict):
            rejected.append({'original': original, 'reason': 'canonization value не является объектом'})
            continue
        raw_rus = value.get('rus') if value.get('rus') is not None else value.get('translation')
        raw_note = value.get('note', '')
        if not isinstance(raw_rus, str) or not raw_rus.strip():
            rejected.append({'original': original, 'reason': 'rus должен быть непустой строкой'})
            continue
        if raw_note is None:
            raw_note = ''
        if not isinstance(raw_note, str):
            rejected.append({'original': original, 'reason': 'note должен быть строкой'})
            continue
        rus = raw_rus.strip().replace('—', '–')
        note = raw_note.strip().replace('—', '–')
        if not force_accept and not CYRILLIC_RE.search(rus) and not CYRILLIC_RE.search(note):
            rejected.append({'original': original, 'reason': 'нет русского canonical output'})
            continue
        validated.append({'original': original, 'rus': rus, 'note': note})
    return validated, rejected