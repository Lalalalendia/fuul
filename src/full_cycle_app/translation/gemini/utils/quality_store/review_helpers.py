from __future__ import annotations

import hashlib
import os
import re
import unicodedata

from ..similarity import similarity_ratio

def _normalize_internal_path(path: str) -> str:
    # Нормализует EPUB internal path для стабильной project-level identity.
    return str(path).replace('\\', '/').lstrip('/')
def _sha256_text(text: str) -> str:
    # Возвращает детерминированный SHA-256 точного UTF-8 содержимого.
    return hashlib.sha256(text.encode('utf-8')).hexdigest()
def _build_document_id(original_path: str, source_hash: str) -> str:
    # Строит identity конкретной версии source-документа из пути и точного source hash.
    return hashlib.sha256(f'{original_path}\0{source_hash}'.encode('utf-8')).hexdigest()
def _normalize_review_text(text: str) -> str:
    # Нормализует review-memory текст для project-local dedup без изменения display-формы.
    return unicodedata.normalize('NFKC', str(text or '')).strip().casefold()
def _review_note_allows_inflection(note: str) -> bool:
    # Разрешает автоматическое морфологическое принятие только когда glossary явно описывает склонение/грамматику.
    normalized = _normalize_review_text(note)
    return any(marker in normalized for marker in ('скл', 'грамматик', 'род', 'мн.число', 'мн. число'))
def _review_is_entity_note(note: str) -> bool:
    # Определяет person/entity glossary entries, для которых местоименная coreference не считается нарушением единообразия.
    normalized = _normalize_review_text(note)
    return any(marker in normalized for marker in ('персонаж', 'псевдоним', 'имя;', 'божество'))
def _review_word_tokens(text: str) -> list[str]:
    # Возвращает Unicode word tokens для поиска ещё не подтверждённых морфологических форм target term.
    normalized = unicodedata.normalize('NFKC', str(text or ''))
    return re.findall(r"[^\W_]+(?:[-’'][^\W_]+)*", normalized, flags=re.UNICODE)
def _review_form_candidate(canonical_target: str, target_texts: list[str], blocked_forms: set[str]) -> str:
    # Выбирает близкую single-word форму в правильном target, включая безопасные prefix-derived варианты для ручного обучения.
    canonical = unicodedata.normalize('NFKC', str(canonical_target or '')).strip()
    canonical_key = _normalize_review_text(canonical)
    if not canonical_key or len(canonical_key) < 4 or any(char.isspace() for char in canonical_key):
        return ''
    best_form = ''
    best_score = 0.0
    for target_text in target_texts:
        for token in _review_word_tokens(target_text):
            token_key = _normalize_review_text(token)
            if not token_key or token_key == canonical_key or token_key in blocked_forms:
                continue
            prefix = os.path.commonprefix([canonical_key, token_key])
            full_prefix = token_key.startswith(canonical_key) and len(token_key) <= len(canonical_key) + 5
            if not full_prefix and len(prefix) < min(4, len(canonical_key)):
                continue
            score = similarity_ratio(canonical_key, token_key)
            threshold = 0.70 if full_prefix else 0.84
            if score >= threshold and score > best_score:
                best_form = token
                best_score = score
    return best_form
def _strict_term_occurrence_count(text: str, term: str) -> int:
    # Считает strict NFKC-вхождения термина теми же word-boundary правилами, что glossary matcher.
    normalized_text = unicodedata.normalize('NFKC', str(text or ''))
    normalized_term = unicodedata.normalize('NFKC', str(term or '')).strip()
    if not normalized_text or not normalized_term:
        return 0
    left_boundary = bool(re.match(r'\w', normalized_term[0], re.UNICODE))
    right_boundary = bool(re.match(r'\w', normalized_term[-1], re.UNICODE))
    prefix = r'(?<!\w)' if left_boundary else ''
    suffix = r'(?!\w)' if right_boundary else ''
    try:
        pattern = re.compile(prefix + re.escape(normalized_term) + suffix, re.IGNORECASE)
        return sum(1 for _ in pattern.finditer(normalized_text))
    except re.error:
        return normalized_text.casefold().count(normalized_term.casefold())
def _review_phrase_candidate(canonical_target: str, target_texts: list[str], blocked_forms: set[str]) -> str:
    # Ищет консервативный multi-word вариант: окно той же длины должно сохранять большую часть слов термина.
    canonical = unicodedata.normalize('NFKC', str(canonical_target or '')).strip()
    canonical_tokens = _review_word_tokens(canonical)
    if len(canonical_tokens) < 2 or len(canonical_tokens) > 6:
        return ''
    canonical_keys = [_normalize_review_text(token) for token in canonical_tokens]
    best_form = ''
    best_score = 0.0
    for target_text in target_texts:
        tokens = _review_word_tokens(target_text)
        if len(tokens) < len(canonical_tokens):
            continue
        width = len(canonical_tokens)
        for start in range(0, len(tokens) - width + 1):
            window = tokens[start:start + width]
            candidate = ' '.join(window)
            candidate_key = _normalize_review_text(candidate)
            if not candidate_key or candidate_key in blocked_forms or candidate_key == _normalize_review_text(canonical):
                continue
            candidate_keys = [_normalize_review_text(token) for token in window]
            scores = []
            strong = 0
            for source_key in canonical_keys:
                score = max((similarity_ratio(source_key, target_key) for target_key in candidate_keys), default=0.0)
                scores.append(score)
                if score >= 0.82:
                    strong += 1
            average = sum(scores) / max(1, len(scores))
            min_strong = max(2, (len(canonical_tokens) + 1) // 2)
            if strong < min_strong or average < 0.72:
                continue
            order_bonus = sum(
                similarity_ratio(source_key, target_key)
                for source_key, target_key in zip(canonical_keys, candidate_keys)
            ) / max(1, len(canonical_keys))
            final_score = average * 0.75 + order_bonus * 0.25
            if final_score > best_score:
                best_form = candidate
                best_score = final_score
    return best_form
