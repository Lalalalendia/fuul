from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import defaultdict
from typing import Any

from .glossary_enforcement import infer_enforcement, semantic_promotion_eligible

SEMANTIC_PREFLIGHT_SCHEMA_VERSION = 1
SESSION_CANONICAL_AUTHORITY = 'session_canonical'
SESSION_SCOPE = 'session'

_HANGUL_RE = re.compile(r'[\uac00-\ud7af]')
_CJK_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')
_CONTROL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')
_ALLOWED_KINDS = {
    'person', 'alias', 'place', 'organization', 'event', 'technique', 'title',
    'item', 'rank', 'concept', 'other',
}
_KIND_ALIASES = {
    'character': 'person',
    'name': 'person',
    '人物': 'person',
    'location': 'place',
    'org': 'organization',
    'organisation': 'organization',
    'skill': 'technique',
    'ability': 'technique',
    'move': 'technique',
}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))



def _sha256_text(value: str) -> str:
    return hashlib.sha256((value or '').encode('utf-8')).hexdigest()


def _glossary_fingerprint(glossary: Any) -> str:
    normalized = _normalize_project_glossary(glossary)
    rows = []
    for source, data in normalized.items():
        rows.append({
            'original': source,
            'rus': str(data.get('rus') or data.get('translation') or '').strip(),
            'note': str(data.get('note') or '').strip(),
            'authority': str(data.get('authority') or 'required'),
            'scope': str(data.get('scope') or 'project'),
        })
    rows.sort(key=lambda row: (row['original'].casefold(), row['original']))
    return _sha256_text(_canonical_json(rows))

def _clean_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.75
    if math.isnan(number) or math.isinf(number):
        number = 0.75
    if number > 1.0 and number <= 100.0:
        number /= 100.0
    return max(0.0, min(1.0, number))


def _raw_term_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ('semantic_terms', 'terms', 'glossary_candidates', 'candidates'):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        # Compatibility with {"source": {"suggested_ru": ...}} maps.
        mapped = []
        for source, value in raw.items():
            if isinstance(value, dict):
                mapped.append({'source': source, **value})
            elif value is not None:
                mapped.append({'source': source, 'suggested_ru': str(value)})
        return mapped
    return []


def normalize_semantic_terms(raw: Any, *, source_text: str = '') -> list[dict]:
    """Normalize model observations without promoting them to permanent glossary state.

    Every accepted source key must be directly evidenced by the current chapter text when
    ``source_text`` is supplied. Suspicious Hangul/replacement-codepoint keys are preserved
    as observations for diagnostics but are explicitly excluded from session canonization.
    """
    result: list[dict] = []
    seen: set[tuple[str, str]] = set()
    source_blob = str(source_text or '')
    for raw_item in _raw_term_list(raw):
        if not isinstance(raw_item, dict):
            continue
        source = str(
            raw_item.get('source')
            or raw_item.get('original')
            or raw_item.get('source_name')
            or raw_item.get('term')
            or ''
        ).strip()
        target = str(
            raw_item.get('suggested_ru')
            or raw_item.get('rus')
            or raw_item.get('translation')
            or raw_item.get('target')
            or ''
        ).strip()
        if not source or not target or len(source) > 120 or len(target) > 180:
            continue
        if _HANGUL_RE.search(target) or _CJK_RE.search(target) or '\ufffd' in target:
            # A proposed Russian binding must itself be clean target-language text.
            # Letting source-script codepoints leak into SESSION_CANONICAL would spread
            # one bad preflight observation across every parallel translation worker.
            continue
        if '\n' in source or '\r' in source or _CONTROL_RE.search(source):
            continue
        if source_blob and source not in source_blob:
            # Semantic preflight is evidence-backed. A model-invented source spelling must
            # never become a lexical contract for all parallel workers.
            continue
        kind = str(raw_item.get('kind') or raw_item.get('type') or 'other').strip().casefold()
        kind = _KIND_ALIASES.get(kind, kind)
        if kind not in _ALLOWED_KINDS:
            kind = 'other'
        aliases_raw = raw_item.get('aliases')
        if isinstance(aliases_raw, str):
            aliases_raw = [aliases_raw]
        aliases: list[str] = []
        for alias in aliases_raw if isinstance(aliases_raw, (list, tuple)) else ():
            clean = str(alias or '').strip()
            if not clean or clean == source or clean in aliases or len(clean) > 120:
                continue
            if source_blob and clean not in source_blob:
                continue
            aliases.append(clean)
        suspicious_source = bool(_HANGUL_RE.search(source) or '\ufffd' in source)
        note = str(raw_item.get('note') or raw_item.get('role') or '').strip()
        key = (source, target)
        if key in seen:
            continue
        seen.add(key)
        result.append({
            'source': source,
            'suggested_ru': target,
            'kind': kind,
            'aliases': aliases,
            'note': note[:500],
            'confidence': _clean_confidence(raw_item.get('confidence')),
            'suspicious_source': suspicious_source,
        })
    return result


def _normalize_project_glossary(glossary: Any) -> dict[str, dict]:
    if isinstance(glossary, list):
        return {
            str(item.get('original') or '').strip(): dict(item)
            for item in glossary
            if isinstance(item, dict) and str(item.get('original') or '').strip()
        }
    if isinstance(glossary, dict):
        result: dict[str, dict] = {}
        for source, value in glossary.items():
            key = str(source or '').strip()
            if not key:
                continue
            if isinstance(value, dict):
                result[key] = {'original': key, **dict(value)}
            elif value is not None:
                result[key] = {'original': key, 'rus': str(value), 'note': ''}
        return result
    return {}


def build_session_canonical_ledger(
    snapshots: Any,
    project_glossary: Any,
    *,
    chapter_paths: list[str] | tuple[str, ...] | None = None,
    minimum_confidence: float = 0.65,
) -> dict:
    """Reduce chapter-level semantic observations into one immutable session ledger.

    Project/global glossary keys always win and are therefore omitted from the session
    bindings. For new terms, variants are scored by accumulated confidence and evidence
    count with deterministic tie-breaking. Suspicious source-codepoint observations stay
    in diagnostics and are never promoted into model-facing bindings.
    """
    project_map = _normalize_project_glossary(project_glossary)
    authoritative_keys = {
        source for source, data in project_map.items()
        if str(data.get('authority') or 'required') != 'advisory'
    }
    allowed_paths = {
        str(path or '').replace('\\', '/')
        for path in (chapter_paths or ())
        if str(path or '').strip()
    }
    if isinstance(snapshots, dict):
        rows = list(snapshots.values())
    else:
        rows = list(snapshots or ())

    votes: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {
        'score': 0.0,
        'count': 0,
        'chapters': set(),
        'kind_votes': defaultdict(float),
        'notes': [],
        'aliases': set(),
        'confidences': [],
    }))
    suspicious: list[dict] = []
    context_fingerprints: list[str] = []
    for snapshot in rows:
        if not isinstance(snapshot, dict):
            continue
        chapter_path = str(snapshot.get('chapter_path') or '').replace('\\', '/')
        if allowed_paths and chapter_path not in allowed_paths:
            continue
        context_fingerprints.append(str(snapshot.get('context_fingerprint') or ''))
        for item in snapshot.get('semantic_terms') or ():
            if not isinstance(item, dict):
                continue
            source = str(item.get('source') or '').strip()
            target = str(item.get('suggested_ru') or '').strip()
            if not source or not target or source in authoritative_keys:
                continue
            confidence = _clean_confidence(item.get('confidence'))
            if bool(item.get('suspicious_source')):
                suspicious.append({
                    'source': source,
                    'suggested_ru': target,
                    'chapter_path': chapter_path,
                    'reason': 'suspicious_source_codepoint',
                })
                continue
            bucket = votes[source][target]
            bucket['score'] += confidence
            bucket['count'] += 1
            bucket['chapters'].add(chapter_path)
            bucket['confidences'].append(confidence)
            kind = str(item.get('kind') or 'other')
            bucket['kind_votes'][kind] += confidence
            note = str(item.get('note') or '').strip()
            if note and note not in bucket['notes']:
                bucket['notes'].append(note)
            for alias in item.get('aliases') or ():
                clean_alias = str(alias or '').strip()
                if clean_alias:
                    bucket['aliases'].add(clean_alias)

    bindings: dict[str, dict] = {}
    conflicts: list[dict] = []
    for source in sorted(votes, key=lambda value: (value.casefold(), value)):
        variants = votes[source]
        ranked = sorted(
            variants.items(),
            key=lambda pair: (-pair[1]['score'], -pair[1]['count'], pair[0].casefold(), pair[0]),
        )
        target, winner = ranked[0]
        avg_confidence = sum(winner['confidences']) / max(1, len(winner['confidences']))
        if avg_confidence < float(minimum_confidence):
            continue
        kind = 'other'
        if winner['kind_votes']:
            kind = sorted(winner['kind_votes'].items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
        variants_public = [
            {
                'target': variant_target,
                'score': round(float(data['score']), 4),
                'count': int(data['count']),
                'chapters': sorted(path for path in data['chapters'] if path),
            }
            for variant_target, data in ranked
        ]
        if len(variants_public) > 1:
            conflicts.append({'source': source, 'winner': target, 'variants': variants_public})
        note_parts = []
        if kind and kind != 'other':
            note_parts.append(f'type={kind}')
        if winner['notes']:
            note_parts.append(winner['notes'][0])
        binding_note = '; '.join(note_parts)
        binding_provenance = {
            'source': 'semantic_preflight',
            'semantic_kind': kind,
            'chapters': sorted(path for path in winner['chapters'] if path),
            'evidence_count': int(winner['count']),
            'confidence': round(float(avg_confidence), 4),
            'aliases': sorted(winner['aliases']),
            'variants': variants_public,
        }
        bindings[source] = {
            'original': source,
            'rus': target,
            'note': binding_note,
            'authority': SESSION_CANONICAL_AUTHORITY,
            'scope': SESSION_SCOPE,
            'enforcement': infer_enforcement(source, target, binding_note, binding_provenance, kind=kind),
            'provenance': binding_provenance,
        }

    normalized_paths = sorted(allowed_paths) if allowed_paths else sorted({
        str(row.get('chapter_path') or '').replace('\\', '/')
        for row in rows if isinstance(row, dict) and str(row.get('chapter_path') or '').strip()
    })
    fingerprint_payload = {
        'schema_version': SEMANTIC_PREFLIGHT_SCHEMA_VERSION,
        'chapter_paths': normalized_paths,
        'context_fingerprints': sorted(context_fingerprints),
        'project_glossary_fingerprint': _glossary_fingerprint(project_glossary),
        'bindings': bindings,
    }
    return {
        'schema_version': SEMANTIC_PREFLIGHT_SCHEMA_VERSION,
        'created_at': time.time(),
        'chapter_paths': normalized_paths,
        'project_glossary_fingerprint': fingerprint_payload['project_glossary_fingerprint'],
        'ledger_fingerprint': _sha256_text(_canonical_json(fingerprint_payload)),
        'bindings': bindings,
        'conflicts': conflicts,
        'suspicious_observations': suspicious,
    }


def merge_session_ledger(glossary: Any, ledger: Any) -> dict[str, dict]:
    """Merge ephemeral session bindings below permanent project/global authority."""
    result = _normalize_project_glossary(glossary)
    bindings = ledger.get('bindings') if isinstance(ledger, dict) else None
    if not isinstance(bindings, dict):
        return result
    for source, value in bindings.items():
        key = str(source or '').strip()
        if not key or not isinstance(value, dict):
            continue
        existing = result.get(key)
        if isinstance(existing, dict) and str(existing.get('authority') or 'required') != 'advisory':
            continue
        target = str(value.get('rus') or value.get('translation') or '').strip()
        if not target:
            continue
        result[key] = {'original': key, **dict(value), 'authority': SESSION_CANONICAL_AUTHORITY, 'scope': SESSION_SCOPE}
    return result


def promote_session_ledger_to_project_glossary(
    project_glossary: Any,
    ledger: Any,
    *,
    new_terms_limit: int = 0,
) -> tuple[list[dict], dict]:
    """Promote safe session bindings into durable project glossary rows.

    The project glossary remains the higher authority: existing project keys are
    never overwritten by an automatic semantic preflight.  New bindings are ranked
    deterministically by evidence count/confidence, then source spelling.  This lets
    the explicit user action "create/update glossary" persist the exact same lexical
    decisions that were already extracted for chapter context, without a second LLM
    canonization request.
    """
    if isinstance(project_glossary, list):
        existing_rows = [
            dict(item) for item in project_glossary
            if isinstance(item, dict) and str(item.get('original') or '').strip()
        ]
    else:
        existing_map = _normalize_project_glossary(project_glossary)
        existing_rows = [dict(value) for value in existing_map.values()]

    existing_keys = {
        str(item.get('original') or '').strip()
        for item in existing_rows
        if str(item.get('original') or '').strip()
    }
    bindings = ledger.get('bindings') if isinstance(ledger, dict) else None
    if not isinstance(bindings, dict):
        return existing_rows, {
            'promoted': 0,
            'skipped_existing': 0,
            'skipped_invalid': 0,
            'withheld_session': 0,
            'truncated': 0,
            'total': len(existing_rows),
        }

    candidates: list[tuple[str, dict, int, float]] = []
    skipped_existing = 0
    skipped_invalid = 0
    for source, raw in bindings.items():
        key = str(source or '').strip()
        value = dict(raw) if isinstance(raw, dict) else {}
        value.setdefault('original', key)
        target = str(value.get('rus') or value.get('translation') or '').strip()
        if not key or not target:
            skipped_invalid += 1
            continue
        if key in existing_keys:
            skipped_existing += 1
            continue
        provenance = value.get('provenance') if isinstance(value.get('provenance'), dict) else {}
        try:
            evidence_count = max(0, int(provenance.get('evidence_count') or 0))
        except (TypeError, ValueError):
            evidence_count = 0
        confidence = _clean_confidence(provenance.get('confidence'))
        eligible, enforcement = semantic_promotion_eligible(value, evidence_count=evidence_count, confidence=confidence)
        value['enforcement'] = enforcement
        if isinstance(value.get('provenance'), dict):
            value['provenance'] = {**value['provenance'], 'enforcement_class': enforcement}
        candidates.append((key, value, evidence_count, confidence, bool(eligible)))

    candidates.sort(key=lambda row: (-row[2], -row[3], row[0].casefold(), row[0]))
    eligible_candidates = [row for row in candidates if row[4]]
    withheld_session = len(candidates) - len(eligible_candidates)
    try:
        limit = max(0, int(new_terms_limit or 0))
    except (TypeError, ValueError):
        limit = 0
    selected = eligible_candidates[:limit] if limit > 0 else eligible_candidates
    truncated = max(0, len(eligible_candidates) - len(selected))

    promoted_rows: list[dict] = []
    for source, value, _evidence_count, _confidence, _eligible in selected:
        provenance = dict(value.get('provenance') or {}) if isinstance(value.get('provenance'), dict) else {}
        enforcement = str(value.get('enforcement') or infer_enforcement(
            source,
            str(value.get('rus') or value.get('translation') or '').strip(),
            str(value.get('note') or '').strip(),
            provenance,
        ))
        provenance.update({
            'source': 'semantic_preflight_glossary_promotion',
            'promoted_from': SESSION_CANONICAL_AUTHORITY,
            'enforcement_class': enforcement,
            'ledger_fingerprint': str((ledger or {}).get('ledger_fingerprint') or ''),
        })
        promoted_rows.append({
            'original': source,
            'rus': str(value.get('rus') or value.get('translation') or '').strip(),
            'note': str(value.get('note') or '').strip(),
            'authority': 'required',
            'scope': 'project',
            'enforcement': enforcement,
            'provenance': provenance,
        })

    result = existing_rows + promoted_rows
    return result, {
        'promoted': len(promoted_rows),
        'skipped_existing': skipped_existing,
        'skipped_invalid': skipped_invalid,
        'withheld_session': withheld_session,
        'truncated': truncated,
        'total': len(result),
    }
