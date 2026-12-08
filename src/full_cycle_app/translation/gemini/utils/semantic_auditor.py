# -*- coding: utf-8 -*-
import json
import re
import hashlib
from bs4 import BeautifulSoup, Comment
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter, prepare_target_snapshot
from full_cycle_app.translation.gemini.api.errors import (
    ContentFilterError,
    LocationBlockedError,
    ModelNotFoundError,
    NetworkError,
    PartialGenerationError,
    RateLimitExceededError,
    TemporaryRateLimitError,
    ValidationFailedError,
)
from .source_units import find_source_next_chapter_tail_start, is_source_boilerplate_text, select_translatable_source_units
from .translation_context import compile_translation_context
SEMANTIC_CATEGORIES = {
    'OMISSION', 'ADDITION', 'NEGATION', 'ROLE_SWAP', 'CAUSALITY', 'RELATION', 'REFERENCE', 'MEANING'
}
SEMANTIC_SEVERITIES = {'medium', 'high', 'critical'}
SEMANTIC_EVIDENCE_BASES = {'SOURCE_EXPLICIT', 'GLOSSARY_BINDING', 'BOOK_CONFIRMED', 'INFERENCE', 'EXTERNAL_KNOWLEDGE'}
REPAIRABLE_SEMANTIC_EVIDENCE_BASES = {'SOURCE_EXPLICIT', 'GLOSSARY_BINDING', 'BOOK_CONFIRMED'}
_SEMANTIC_API_ERRORS = (
    ContentFilterError, LocationBlockedError, ModelNotFoundError, NetworkError, PartialGenerationError,
    RateLimitExceededError, TemporaryRateLimitError, ValidationFailedError,
)
_CODE_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*$', re.IGNORECASE)
_GENDER_ASSERTION_RE = re.compile(r'(?:пол\b|\bрод\b|гендер|gender|мужчин|женщин|мужск|женск|\bmale\b|\bfemale\b|королев[аы]|корол[ья])', re.IGNORECASE)
_EXTERNAL_CANON_ASSERTION_RE = re.compile(r'(?:канон|canonical|глоссар|по\s+лору|в\s+этом\s+произведен|в\s+данном\s+произведен|известно,?\s+что)', re.IGNORECASE)
_SOURCE_EXPLICIT_GENDER_RE = re.compile(r'(?:她|他|女性|男性|女人|男人|女孩|男孩|女子|男子)')
_EPISTEMIC_HEDGE_RE = re.compile(
    r'(?:\bможет\s+(?:быть|относиться|означать|указывать|свидетельствовать|подразумевать|являться|привести|создавать)\b|\bвозможн[оаы]?\b|\bвероятн[оаы]?\b|'
    r'\bобычно\b|\bкак\s+правило\b|\bпохоже\b|\bдопустим[оаы]?\b|\bскорее\s+всего\b|'
    r'\bпредположительн[оаы]?\b|\bне\s+исключено\b|\bmay\b|\bmight\b|\bcould\b|\bpossibly\b|'
    r'\bprobably\b|\blikely\b|\busually\b|\btypically\b|\bappears?\b|\bseems?\b|\bperhaps\b)',
    re.IGNORECASE,
)
_EXTERNAL_KNOWLEDGE_RE = re.compile(
    r'(?:\bjojo\b|\bking\s+crimson\b|\bfate\b|\bmash\s+kyrielight\b|\bfranchise\b|\bfandom\b|'
    r'фандом|поп[-\s]?культур|отсылк|друг(?:ом|ого)\s+произведен|вселенн(?:ой|ая)|'
    r'интернет[-\s]?сленг|в\s+китайск(?:ом|ой)\s+язык|в\s+фэнтези[-\s]?(?:произведен|терминолог)|'
    r'стандартн(?:ое|ый|ая)\s+(?:слово|перевод|термин)|\bmind\s+flayer\b|\billithid\b|\bintellect\s+devourer\b|'
    r'известн[оаы]?\s+как|reference\s+to|allusion\s+to)',
    re.IGNORECASE,
)
def _audit_document_id(source_html: str) -> str:
    # Создает детерминированный временный document id, если persistent quality store недоступен.
    return 'audit:' + hashlib.sha256((source_html or '').encode('utf-8')).hexdigest()
def build_semantic_finding_key(source_unit_id: str, target_slot_id: str, code: str, source_excerpt: str, translation_excerpt: str) -> str:
    # Строит устойчивый runtime key finding до появления SQLite finding_id.
    payload = '\0'.join((source_unit_id or '', target_slot_id or '', code or '', source_excerpt or '', translation_excerpt or ''))
    return 'SF_' + hashlib.sha256(payload.encode('utf-8')).hexdigest()[:20]
def _matching_authority_bindings(authority: dict, source_excerpt: str) -> list[dict]:
    # Возвращает только exact canonical bindings, source key которых доказан cited source excerpt.
    required = authority.get('required', []) if isinstance(authority, dict) else []
    return [binding for binding in required if isinstance(binding, dict) and binding.get('s') and binding['s'] in source_excerpt]
def _book_authority_matches(authority: dict, source_excerpt: str) -> list[dict]:
    # Возвращает явно подтвержденные book-level facts, если вызывающий pipeline их предоставил.
    confirmed = authority.get('book_confirmed', []) if isinstance(authority, dict) else []
    return [claim for claim in confirmed if isinstance(claim, dict) and claim.get('source_key') and claim['source_key'] in source_excerpt]
def _effective_semantic_evidence_policy(raw_basis: str, message: str, source_excerpt: str, confidence: float, model_uncertain: bool, authority: dict) -> dict:
    # Вычисляет effective evidence basis и repair authority независимо от самооценки auditor-модели.
    basis_is_valid = raw_basis in SEMANTIC_EVIDENCE_BASES
    model_basis = raw_basis if basis_is_valid else 'INFERENCE'
    authority_matches = _matching_authority_bindings(authority, source_excerpt)
    book_matches = _book_authority_matches(authority, source_excerpt)
    reasons = [] if basis_is_valid else ['invalid_evidence_basis']
    uncertain = bool(model_uncertain or confidence < 0.75 or not basis_is_valid)
    gender_claim = bool(_GENDER_ASSERTION_RE.search(message))
    explicit_gender = bool(_SOURCE_EXPLICIT_GENDER_RE.search(source_excerpt))
    external_knowledge = bool(_EXTERNAL_KNOWLEDGE_RE.search(message))
    if external_knowledge and not authority_matches and not book_matches:
        effective_basis = 'EXTERNAL_KNOWLEDGE'
        uncertain = True
        reasons.append('external_knowledge_without_runtime_authority')
    elif external_knowledge and authority_matches:
        effective_basis = 'GLOSSARY_BINDING'
        reasons.append('external_reference_grounded_by_glossary')
    elif external_knowledge and book_matches:
        effective_basis = 'BOOK_CONFIRMED'
        reasons.append('external_reference_grounded_by_book_authority')
    elif _EPISTEMIC_HEDGE_RE.search(message):
        effective_basis = 'INFERENCE'
        uncertain = True
        reasons.append('epistemic_hedge')
    elif gender_claim and not explicit_gender and not authority_matches and not book_matches:
        effective_basis = 'INFERENCE'
        uncertain = True
        reasons.append('gender_or_identity_not_explicit')
    elif model_basis == 'GLOSSARY_BINDING':
        if authority_matches:
            effective_basis = 'GLOSSARY_BINDING'
        else:
            effective_basis = 'INFERENCE'
            uncertain = True
            reasons.append('missing_glossary_binding')
    elif model_basis == 'BOOK_CONFIRMED':
        if book_matches:
            effective_basis = 'BOOK_CONFIRMED'
        else:
            effective_basis = 'INFERENCE'
            uncertain = True
            reasons.append('missing_book_confirmation')
    elif model_basis in {'INFERENCE', 'EXTERNAL_KNOWLEDGE'}:
        effective_basis = model_basis
        uncertain = True
        reasons.append('model_declared_non_explicit_basis')
    else:
        effective_basis = 'SOURCE_EXPLICIT'
    repair_allowed = not uncertain and effective_basis in REPAIRABLE_SEMANTIC_EVIDENCE_BASES
    return {
        'model_evidence_basis': model_basis,
        'effective_evidence_basis': effective_basis,
        'uncertain': uncertain,
        'repair_allowed': repair_allowed,
        'demotion_reasons': reasons,
        'authority_matches': [binding.get('s') for binding in authority_matches],
        'book_matches': [claim.get('source_key') for claim in book_matches],
    }
def _visible_target_slots(html_content: str) -> list[dict]:
    # Reuses one target snapshot so semantic payload construction and deterministic QA share identical slot numbering.
    if not html_content:
        return []
    return [dict(item) for item in prepare_target_snapshot(html_content).target_slots]
def _source_text_nodes(source_html: str, document_id: str | None = None) -> list[str]:
    # Reconstructs translatable source text nodes from canonical prepared units without another BeautifulSoup pass.
    prepared = prepare_source_chapter(source_html, document_id=document_id)
    pieces_by_node = {}
    order = []
    for unit in prepared.translatable_source_units:
        node_index = int(unit['text_node_index'])
        if node_index not in pieces_by_node:
            pieces_by_node[node_index] = []
            order.append(node_index)
        pieces_by_node[node_index].append(str(unit['source_text']))
    return [''.join(pieces_by_node[index]) for index in order]
def _semantic_authority(context_manager, source_html: str, current_chapters_list=None) -> dict:
    # Передает auditor-у exact bindings и отдельный glossary lifecycle status без восстановления канона из памяти модели.
    if context_manager is None or not hasattr(context_manager, 'global_glossary'):
        return {'status': 'NO_CANONICAL_BINDINGS', 'glossary_status': 'DISABLED', 'required': []}
    compiled = compile_translation_context(context_manager, source_html, current_chapters_list)
    required = compiled.get('required', [])
    authority = compiled.get('authority') or {}
    return {
        'status': 'HAS_CANONICAL_BINDINGS' if required else 'NO_CANONICAL_BINDINGS',
        'glossary_status': compiled.get('authority_status', 'EMPTY_EXPECTED'),
        'glossary_snapshot_hash': authority.get('snapshot_hash'),
        'required': required,
    }
def _payload_from_provenance(source_units: list[dict], provenance: list[dict]) -> tuple[list[dict], list[dict]]:
    # Валидирует many-to-many alignment graph и строит stable bilingual slots без DOM re-indexing.
    source_by_id = {unit['source_unit_id']: unit for unit in source_units}
    edges_by_source = {}
    target_slots = {}
    target_fragments = {}
    target_slot_fragments = {}
    target_order = []
    seen_edges = set()
    for item in provenance:
        if not isinstance(item, dict):
            raise ValueError('Translation provenance содержит не-object entry.')
        source_unit_id = item.get('source_unit_id')
        target_slot_id = item.get('target_slot_id')
        target_fragment_id = item.get('target_fragment_id') or target_slot_id
        source_unit = source_by_id.get(source_unit_id)
        translated_text = item.get('translated_text')
        if source_unit is None or not isinstance(target_slot_id, str) or not target_slot_id:
            raise ValueError('Translation provenance содержит чужой source_unit_id или пустой target_slot_id.')
        if not isinstance(target_fragment_id, str) or not target_fragment_id:
            raise ValueError('Translation provenance содержит пустой target_fragment_id.')
        if item.get('source_text') != source_unit['source_text'] or not isinstance(translated_text, str) or not translated_text.strip():
            raise ValueError(f'Translation provenance не подтверждает exact source/target text для {source_unit_id}.')
        edge_signature = (source_unit_id, target_fragment_id)
        if edge_signature in seen_edges:
            raise ValueError('Translation provenance содержит повторный alignment edge.')
        seen_edges.add(edge_signature)
        existing_target = target_slots.get(target_slot_id)
        if existing_target is not None and existing_target != translated_text:
            raise ValueError(f'Target slot {target_slot_id} имеет противоречивые translated_text значения.')
        existing_fragment = target_fragments.get(target_fragment_id)
        fragment_signature = (target_slot_id, translated_text)
        if existing_fragment is not None and existing_fragment != fragment_signature:
            raise ValueError(f'Target fragment {target_fragment_id} имеет противоречивые slot/text значения.')
        existing_slot_fragment = target_slot_fragments.get(target_slot_id)
        if existing_slot_fragment is not None and existing_slot_fragment != target_fragment_id:
            raise ValueError(f'Target slot {target_slot_id} связан с несколькими fragment IDs.')
        if existing_target is None:
            target_slots[target_slot_id] = translated_text
            target_order.append(target_slot_id)
        target_fragments[target_fragment_id] = fragment_signature
        target_slot_fragments[target_slot_id] = target_fragment_id
        edges_by_source.setdefault(source_unit_id, []).append(item)
    if set(edges_by_source) != set(source_by_id):
        missing = sorted(set(source_by_id) - set(edges_by_source))
        raise ValueError(f'Translation provenance неполон; отсутствуют source units: {missing[:8]}.')
    payload_units = []
    for unit in source_units:
        edges = edges_by_source[unit['source_unit_id']]
        slot_ids = list(dict.fromkeys(edge['target_slot_id'] for edge in edges))
        payload_unit = {
            'source_unit_id': unit['source_unit_id'],
            'target_slot_id': slot_ids[0],
            'source_text': unit['source_text'],
            'target_fragment_ids': [edge.get('target_fragment_id') or edge['target_slot_id'] for edge in edges],
        }
        if len(slot_ids) > 1:
            payload_unit['target_slot_ids'] = slot_ids
        payload_units.append(payload_unit)
    return payload_units, [{'target_slot_id': slot_id, 'text': target_slots[slot_id]} for slot_id in target_order]
def build_semantic_audit_payload(source_html: str, translated_html: str, document_id: str | None = None, provenance: list[dict] | None = None, authority: dict | None = None) -> dict:
    # Строит evidence-addressed bilingual payload, предпочитая stable TSEG provenance и не переадресуя units после prettify.
    effective_document_id = document_id or _audit_document_id(source_html)
    prepared_source = prepare_source_chapter(source_html, document_id=effective_document_id)
    source_units = [dict(unit) for unit in prepared_source.translatable_source_units]
    if provenance:
        payload_units, target_slots = _payload_from_provenance(source_units, provenance)
    else:
        source_nodes = _source_text_nodes(source_html, effective_document_id)
        target_slots = _visible_target_slots(translated_html)
        source_node_indexes = list(dict.fromkeys(unit['text_node_index'] for unit in source_units))
        target_index_by_source_node = {source_index: target_index for target_index, source_index in enumerate(source_node_indexes)}
        payload_units = []
        if len(source_nodes) == len(target_slots):
            for unit in source_units:
                target_index = target_index_by_source_node[unit['text_node_index']]
                payload_units.append({
                    'source_unit_id': unit['source_unit_id'], 'target_slot_id': f'TGT_{target_index:06d}', 'source_text': unit['source_text'],
                })
        else:
            for unit in source_units:
                target_index = target_index_by_source_node[unit['text_node_index']]
                if target_index < len(target_slots):
                    payload_units.append({
                        'source_unit_id': unit['source_unit_id'], 'target_slot_id': f'TGT_{target_index:06d}', 'source_text': unit['source_text'],
                    })
    return {'source_units': payload_units, 'target_slots': target_slots, 'authority': authority or {'status': 'NO_CANONICAL_BINDINGS', 'required': []}, 'provenance': 'stable' if provenance else 'dom_fallback'}
def build_semantic_audit_prompt(source_html: str, translated_html: str, document_id: str | None = None, provenance: list[dict] | None = None, authority: dict | None = None) -> tuple[str, dict]:
    # Формирует bilingual audit prompt с явной границей между source evidence и внешним glossary canon authority.
    payload = build_semantic_audit_payload(source_html, translated_html, document_id=document_id, provenance=provenance, authority=authority)
    prompt = (
        'You are a bilingual Chinese-to-Russian semantic fidelity auditor.\n'
        'Compare SOURCE_UNITS with their explicitly paired TARGET_SLOTS. Report only meaning-transfer problems. Do not rewrite the translation.\n'
        'Ignore style preferences, terminology choice, HTML, punctuation, numeric formatting, and residual CJK. '
        'Different numeric notation or word order is not itself an error; report a numeric/date difference only when it changes the source meaning, using category MEANING.\n'
        'Allowed categories: OMISSION, ADDITION, NEGATION, ROLE_SWAP, CAUSALITY, RELATION, REFERENCE, MEANING.\n'
        'CANON_AUTHORITY is the ONLY cross-chapter glossary/canon authority available to you. '
        'Never use outside knowledge, another edition, prior book knowledge, or assumptions about a named character. '
        'In particular, do not assert a character gender/identity/canonical role unless it is explicit in the cited SOURCE_UNITS or in a matching REQUIRED binding. '
        'If CANON_AUTHORITY says NO_CANONICAL_BINDINGS, absence of canon is uncertainty, not permission to invent one.\n'
        'For each finding, set evidence_basis to exactly one of SOURCE_EXPLICIT, GLOSSARY_BINDING, BOOK_CONFIRMED, INFERENCE, EXTERNAL_KNOWLEDGE. '
        'SOURCE_EXPLICIT means the cited source unit itself proves the claim. GLOSSARY_BINDING and BOOK_CONFIRMED require a matching supplied authority entry. '
        'INFERENCE and EXTERNAL_KNOWLEDGE are review-only and must always use uncertain=true. Never hide an inference behind SOURCE_EXPLICIT.\n'
        'Every finding must cite exactly one provided source_unit_id and one paired target_slot_id. '
        'If SOURCE_UNITS contains target_slot_ids, choose target_slot_id only from that list. '
        'source_excerpt must be an exact substring of that source unit. translation_excerpt must be an exact substring of the cited target slot; for a true omission it may be empty.\n'
        'If evidence is ambiguous or context is insufficient, set uncertain=true and explain the uncertainty. Never convert uncertainty into a fact.\n'
        'Severity: medium = local semantic risk; high = materially changes proposition/agency/relation; critical = reverses or destroys a central proposition.\n'
        'Return strict JSON only, exactly: '
        '{"findings":[{"source_unit_id":"...","target_slot_id":"TGT_000000","category":"NEGATION","severity":"high","confidence":0.98,'
        '"uncertain":false,"evidence_basis":"SOURCE_EXPLICIT","source_excerpt":"...","translation_excerpt":"...","message":"Краткое объяснение на русском"}]}\n\n'
        'CANON_AUTHORITY:\n' + json.dumps(payload['authority'], ensure_ascii=False, indent=2) + '\n\n'
        'SOURCE_UNITS:\n' + json.dumps(payload['source_units'], ensure_ascii=False, indent=2) + '\n\n'
        'TARGET_SLOTS:\n' + json.dumps(payload['target_slots'], ensure_ascii=False, indent=2)
    )
    return prompt, payload
def _clean_json_response(raw_text: str) -> str:
    # Удаляет только внешний markdown code fence, не пытаясь чинить частичный или поврежденный audit JSON.
    text = (raw_text or '').strip()
    if text.startswith('```'):
        text = _CODE_FENCE_RE.sub('', text).strip()
    return text
def parse_semantic_audit_response(raw_text: str, payload: dict) -> dict:
    # Валидирует audit findings по source-unit/target-slot evidence и отбрасывает недоказанные элементы.
    parsed = json.loads(_clean_json_response(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('findings'), list):
        raise ValueError('Semantic audit должен вернуть JSON object с массивом findings.')
    source_units = {item['source_unit_id']: item for item in payload.get('source_units', [])}
    target_slots = {item['target_slot_id']: item['text'] for item in payload.get('target_slots', [])}
    findings = []
    invalid_count = 0
    for raw in parsed['findings']:
        if not isinstance(raw, dict):
            invalid_count += 1
            continue
        source_unit_id = raw.get('source_unit_id')
        source_unit = source_units.get(source_unit_id)
        target_slot_id = raw.get('target_slot_id')
        category = str(raw.get('category', '')).upper()
        severity = str(raw.get('severity', '')).lower()
        source_excerpt = str(raw.get('source_excerpt', ''))
        translation_excerpt = str(raw.get('translation_excerpt', ''))
        message = str(raw.get('message', '')).strip()
        try:
            confidence = float(raw.get('confidence', 0.0))
        except (TypeError, ValueError):
            invalid_count += 1
            continue
        if source_unit is None or category not in SEMANTIC_CATEGORIES or severity not in SEMANTIC_SEVERITIES:
            invalid_count += 1
            continue
        allowed_target_slots = source_unit.get('target_slot_ids') or [source_unit.get('target_slot_id')]
        if target_slot_id is None and len(allowed_target_slots) == 1:
            target_slot_id = allowed_target_slots[0]
        if target_slot_id not in allowed_target_slots:
            invalid_count += 1
            continue
        if not 0.0 <= confidence <= 1.0 or not source_excerpt or source_excerpt not in source_unit['source_text'] or not message:
            invalid_count += 1
            continue
        target_slot_text = target_slots.get(target_slot_id)
        if target_slot_text is None:
            invalid_count += 1
            continue
        source_fragment_ids = source_unit.get('target_fragment_ids') or []
        if translation_excerpt and translation_excerpt not in target_slot_text:
            invalid_count += 1
            continue
        if not translation_excerpt and category != 'OMISSION':
            invalid_count += 1
            continue
        authority = payload.get('authority') or {'required': []}
        raw_basis = str(raw.get('evidence_basis', 'SOURCE_EXPLICIT')).upper()
        policy = _effective_semantic_evidence_policy(
            raw_basis,
            message,
            source_excerpt,
            confidence,
            raw.get('uncertain') is True,
            authority,
        )
        if _EXTERNAL_CANON_ASSERTION_RE.search(message) and not policy['authority_matches'] and not policy['book_matches']:
            policy['effective_evidence_basis'] = 'INFERENCE'
            policy['uncertain'] = True
            policy['repair_allowed'] = False
            if 'canon_assertion_without_authority' not in policy['demotion_reasons']:
                policy['demotion_reasons'].append('canon_assertion_without_authority')
        code = f'SEMANTIC_{category}'
        finding_key = build_semantic_finding_key(source_unit_id, target_slot_id, code, source_excerpt, translation_excerpt)
        findings.append({
            'finding_key': finding_key,
            'code': code,
            'severity': 'warning' if policy['uncertain'] else severity,
            'message': message,
            'source_unit_id': source_unit_id,
            'evidence_basis': policy['effective_evidence_basis'],
            'repair_allowed': policy['repair_allowed'],
            'evidence': {
                'finding_key': finding_key,
                'category': category,
                'model_severity': severity,
                'confidence': confidence,
                'uncertain': policy['uncertain'],
                'repair_allowed': policy['repair_allowed'],
                'model_evidence_basis': policy['model_evidence_basis'],
                'effective_evidence_basis': policy['effective_evidence_basis'],
                'demotion_reasons': policy['demotion_reasons'],
                'authority_matches': policy['authority_matches'],
                'book_matches': policy['book_matches'],
                'source_excerpt': source_excerpt,
                'translation_excerpt': translation_excerpt,
                'target_slot_id': target_slot_id,
                'target_fragment_id': source_fragment_ids[allowed_target_slots.index(target_slot_id)] if len(source_fragment_ids) == len(allowed_target_slots) and target_slot_id in allowed_target_slots else None,
            },
        })
    return {'completed': True, 'findings': findings, 'invalid_findings': invalid_count, 'error': None}
def _unavailable_audit(error: Exception) -> dict:
    # Представляет невозможность завершить аудит как явную quality uncertainty, а не как молчаливый успех.
    return {
        'completed': False,
        'findings': [{
            'code': 'SEMANTIC_AUDIT_UNAVAILABLE',
            'severity': 'warning',
            'message': f'Семантический аудит не завершен: {type(error).__name__}: {error}',
            'source_unit_id': None,
            'repair_allowed': False,
            'evidence': {
                'error_type': type(error).__name__,
                'error': str(error),
                'uncertain': True,
                'repair_allowed': False,
                'effective_evidence_basis': 'INFERENCE',
            },
        }],
        'invalid_findings': 0,
        'error': str(error),
    }
async def run_semantic_audit(worker, source_html: str, translated_html: str, document_id: str | None = None, log_prefix: str = '', provenance: list[dict] | None = None, current_chapters_list=None, request_role: str = 'semantic_audit') -> dict:
    # Выполняет отдельный non-stream bilingual audit API-вызов без translation system instruction и без Phoenix-repair partial ответа.
    diagnostics = getattr(worker, 'run_diagnostics', None)
    api_call_id = None
    authority = _semantic_authority(getattr(worker, 'context_manager', None), source_html, current_chapters_list)
    prompt, payload = build_semantic_audit_prompt(source_html, translated_html, document_id=document_id, provenance=provenance, authority=authority)
    prompt_builder = getattr(worker, 'prompt_builder', None)
    audit_handler = getattr(worker, 'semantic_audit_api_handler_instance', None) or worker.api_handler_instance
    auditor_metadata = {
        'provider_id': getattr(worker, 'semantic_audit_provider_name', None) or getattr(worker, 'api_provider_name', None),
        'model_id': getattr(worker, 'semantic_audit_model_id', None) or getattr(worker, 'model_id', None),
    }
    previous_system_instruction = getattr(prompt_builder, 'system_instruction', None) if prompt_builder is not None else None
    if prompt_builder is not None:
        prompt_builder.system_instruction = None
    try:
        raw_response = await audit_handler.execute_api_call(
            prompt,
            f'{log_prefix} [SEMANTIC AUDIT]'.strip(),
            allow_incomplete=False,
            use_stream=False,
            max_output_tokens=4096,
            request_role=request_role,
        )
        api_call_id = diagnostics.current_api_call_id() if diagnostics else None
        try:
            result = parse_semantic_audit_response(raw_response, payload)
        except (json.JSONDecodeError, ValueError, TypeError) as error:
            result = _unavailable_audit(error)
        result['auditor'] = auditor_metadata
        if diagnostics:
            diagnostics.annotate_api_call(
                api_call_id,
                stage='semantic_audit_validation',
                status='audit_completed' if result.get('completed') else 'unavailable',
                reason=result.get('error'),
                decision='audit_completed' if result.get('completed') else 'audit_unavailable',
                details={
                    'findings': len(result.get('findings', [])),
                    'invalid_findings': result.get('invalid_findings', 0),
                    'codes': [finding.get('code') for finding in result.get('findings', [])],
                },
            )
        return result
    except _SEMANTIC_API_ERRORS as error:
        api_call_id = diagnostics.current_api_call_id() if diagnostics else None
        result = _unavailable_audit(error)
        result['auditor'] = auditor_metadata
        if diagnostics:
            diagnostics.annotate_api_call(
                api_call_id,
                stage='semantic_audit_validation',
                status='unavailable',
                reason=str(error),
                decision='audit_unavailable',
            )
        return result
    finally:
        if prompt_builder is not None:
            prompt_builder.system_instruction = previous_system_instruction
async def run_semantic_audit_if_enabled(worker, source_html: str, translated_html: str, document_id: str | None = None, log_prefix: str = '', provenance: list[dict] | None = None, current_chapters_list=None) -> dict | None:
    # Запускает auditor по effective session flag; PR8 включает его по умолчанию для реальных EPUB translation sessions.
    if not getattr(worker, 'semantic_audit_enabled', False):
        return None
    result = await run_semantic_audit(worker, source_html, translated_html, document_id=document_id, log_prefix=log_prefix, provenance=provenance, current_chapters_list=current_chapters_list)
    for finding in result['findings']:
        worker._post_event('log_message', {
            'message': f"[SEMANTIC-QA] {log_prefix}: {finding['code']} [{finding['severity']}]: {finding['message']}"
        })
    if result.get('invalid_findings'):
        worker._post_event('log_message', {
            'message': f"[SEMANTIC-QA] {log_prefix}: отклонено недоказанных findings: {result['invalid_findings']}."
        })
    return result
def persist_semantic_audit(quality_store, revision_id: int, audit_result: dict | None) -> list[int]:
    # Сохраняет audit evidence и выставляет explicit audit_unavailable/review_required/accepted quality state.
    if not audit_result:
        return []
    findings_to_save = []
    for finding in audit_result.get('findings', []):
        persisted = dict(finding)
        evidence = dict(persisted.get('evidence') or {})
        if audit_result.get('auditor'):
            evidence['auditor'] = audit_result['auditor']
        persisted['evidence'] = evidence
        findings_to_save.append(persisted)
    finding_ids = quality_store.add_findings(revision_id, findings_to_save)
    if not audit_result.get('completed'):
        quality_store.set_quality_status(revision_id, 'audit_unavailable')
        return finding_ids
    unresolved = quality_store.get_unresolved_findings(revision_id)
    severities = {finding['severity'] for finding in unresolved}
    if severities.intersection({'high', 'critical'}):
        quality_store.set_quality_status(revision_id, 'rejected')
    elif severities.intersection({'warning', 'medium'}):
        quality_store.set_quality_status(revision_id, 'review_required')
    else:
        quality_store.set_quality_status(revision_id, 'accepted')
    return finding_ids