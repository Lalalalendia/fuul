# -*- coding: utf-8 -*-
import json
import re
from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter, prepare_target_snapshot
from full_cycle_app.translation.gemini.api.errors import (
    ContentFilterError,
    LocationBlockedError,
    ModelNotFoundError,
    NetworkError,
    PartialGenerationError,
    RateLimitExceededError,
    RequestBudgetExceededError,
    TemporaryRateLimitError,
    ValidationFailedError,
)
from .semantic_auditor import build_semantic_audit_payload, build_semantic_finding_key, persist_semantic_audit
from .translation_gates import blocking_gate_message, localize_blocking_gate_findings, run_translation_gates
from full_cycle_app.translation.gemini.core.translation_units import target_contamination_suspected
_REPAIR_API_ERRORS = (
    ContentFilterError, LocationBlockedError, ModelNotFoundError, NetworkError, PartialGenerationError,
    RateLimitExceededError, TemporaryRateLimitError, ValidationFailedError,
)
_CODE_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*$', re.IGNORECASE)
_HTML_TAG_RE = re.compile(r'<\s*/?\s*[A-Za-z!][^>]*>')
_REPAIR_VERDICTS = {'RESOLVED', 'NOT_RESOLVED', 'NEW_LOCAL_REGRESSION', 'UNCERTAIN'}
def _semantic_finding_key(finding: dict) -> str:
    # Возвращает persisted runtime key либо детерминированно достраивает его для legacy findings.
    evidence = finding.get('evidence') or {}
    return finding.get('finding_key') or build_semantic_finding_key(
        finding.get('source_unit_id', ''),
        evidence.get('target_slot_id', ''),
        finding.get('code', ''),
        evidence.get('source_excerpt', ''),
        evidence.get('translation_excerpt', ''),
    )
def _blocking_semantic_findings(audit_result: dict | None) -> list[dict]:
    # Возвращает high/critical и только строго доказанные high-confidence medium findings для локального ремонта.
    if not audit_result or not audit_result.get('completed'):
        return []
    repairable = []
    for finding in audit_result.get('findings', []):
        severity = finding.get('severity')
        evidence = finding.get('evidence') or {}
        confidence = float(evidence.get('confidence', 0.0) or 0.0)
        uncertain = evidence.get('uncertain') is True
        repair_allowed = finding.get('repair_allowed')
        if repair_allowed is None:
            repair_allowed = evidence.get('repair_allowed')
        if repair_allowed is None:
            repair_allowed = not uncertain
        if repair_allowed and (severity in {'high', 'critical'} or (severity == 'medium' and confidence >= 0.95 and not uncertain)):
            repairable.append(finding)
    return repairable
def _clean_json_response(raw_text: str) -> str:
    # Удаляет только внешний markdown code fence без Phoenix-repair поврежденного JSON.
    text = (raw_text or '').strip()
    if text.startswith('```'):
        text = _CODE_FENCE_RE.sub('', text).strip()
    return text
def _visible_target_nodes(soup: BeautifulSoup) -> list:
    # Возвращает visible target text-nodes в том же порядке, который использует semantic auditor.
    root = soup.body or soup
    return [
        node for node in root.find_all(string=True)
        if not isinstance(node, Comment) and str(node).strip() and not node.find_parent(['script', 'style'])
    ]
def _target_node_by_dom_path(soup: BeautifulSoup, dom_path: str):
    # Разрешает persisted target DOM path к exact text node без глобального substring поиска.
    if not dom_path:
        return None
    current = soup.body or soup
    parts = [part for part in dom_path.strip('/').split('/') if part]
    if parts and parts[0] in {getattr(current, 'name', None), '[document]'}:
        parts = parts[1:]
    for part in parts:
        text_match = re.fullmatch(r'text\(\)\[(\d+)\]', part)
        if text_match:
            text_nodes = [child for child in current.children if isinstance(child, NavigableString) and not isinstance(child, Comment) and str(child).strip()]
            index = int(text_match.group(1))
            return text_nodes[index] if index < len(text_nodes) else None
        tag_match = re.fullmatch(r'([^\[]+)\[(\d+)\]', part)
        if not tag_match:
            return None
        tag_children = [child for child in current.children if isinstance(child, Tag)]
        index = int(tag_match.group(2))
        if index >= len(tag_children) or tag_children[index].name != tag_match.group(1):
            return None
        current = tag_children[index]
    return None
def build_targeted_repair_prompt(source_html: str, translated_html: str, audit_result: dict, document_id: str | None = None, provenance: list[dict] | None = None) -> tuple[str, dict]:
    # Строит repair payload только для target slots, подтвержденно затронутых high/critical semantic findings.
    payload = build_semantic_audit_payload(source_html, translated_html, document_id=document_id, provenance=provenance)
    source_by_slot = {}
    for unit in payload['source_units']:
        target_slot_ids = unit.get('target_slot_ids') or [unit['target_slot_id']]
        for target_slot_id in target_slot_ids:
            source_by_slot.setdefault(target_slot_id, []).append(unit)
    target_slots = payload['target_slots']
    target_by_id = {slot['target_slot_id']: slot['text'] for slot in target_slots}
    target_index = {slot['target_slot_id']: index for index, slot in enumerate(target_slots)}
    findings = _blocking_semantic_findings(audit_result)
    findings_by_slot = {}
    for finding in findings:
        slot_id = (finding.get('evidence') or {}).get('target_slot_id')
        if slot_id in target_by_id:
            findings_by_slot.setdefault(slot_id, []).append(finding)
    repair_targets = []
    for slot_id in sorted(findings_by_slot, key=lambda value: target_index[value]):
        index = target_index[slot_id]
        repair_targets.append({
            'target_slot_id': slot_id,
            'source_units': source_by_slot.get(slot_id, []),
            'current_translation': target_by_id[slot_id],
            'findings': [
                {
                    'finding_key': _semantic_finding_key(finding),
                    'code': finding['code'],
                    'message': finding['message'],
                    'source_excerpt': (finding.get('evidence') or {}).get('source_excerpt', ''),
                    'translation_excerpt': (finding.get('evidence') or {}).get('translation_excerpt', ''),
                    'evidence_basis': (finding.get('evidence') or {}).get('effective_evidence_basis', 'SOURCE_EXPLICIT'),
                }
                for finding in findings_by_slot[slot_id]
            ],
            'left_context': target_slots[index - 1]['text'] if index > 0 else '',
            'right_context': target_slots[index + 1]['text'] if index + 1 < len(target_slots) else '',
        })
    repair_payload = {'repair_targets': repair_targets}
    prompt = (
        'You are a Chinese-to-Russian targeted semantic repair editor.\n'
        'Repair ONLY the listed TARGET_SLOTS. Do not rewrite, summarize, polish, or reorder any other text.\n'
        'For every target slot, return one replacement containing plain Russian text only, with no HTML tags.\n'
        'Preserve all correct facts, names, terminology, numbers, punctuation intent, and local literary voice unless a listed finding requires changing them.\n'
        'Use SOURCE_UNITS as authority. LEFT/RIGHT context is advisory only and must never be edited.\n'
        'Return strict JSON only, exactly: {"repairs":[{"target_slot_id":"TGT_000000","replacement":"..."}]}\n'
        'You MUST return every requested target_slot_id exactly once and no unrequested IDs.\n\n'
        'REPAIR_TARGETS:\n' + json.dumps(repair_targets, ensure_ascii=False, indent=2)
    )
    return prompt, repair_payload
def parse_targeted_repair_response(raw_text: str, repair_payload: dict) -> dict[str, str]:
    # Валидирует strict repair response и запрещает модели менять набор target slots или внедрять HTML.
    parsed = json.loads(_clean_json_response(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('repairs'), list):
        raise ValueError('Targeted repair должен вернуть JSON object с массивом repairs.')
    expected_ids = [item['target_slot_id'] for item in repair_payload.get('repair_targets', [])]
    replacements = {}
    for item in parsed['repairs']:
        if not isinstance(item, dict):
            raise ValueError('Каждый targeted repair должен быть JSON object.')
        slot_id = item.get('target_slot_id')
        replacement = item.get('replacement')
        if slot_id not in expected_ids or slot_id in replacements:
            raise ValueError(f'Недопустимый или повторный target_slot_id: {slot_id!r}.')
        if not isinstance(replacement, str) or not replacement.strip():
            raise ValueError(f'Пустой replacement для {slot_id}.')
        if _HTML_TAG_RE.search(replacement):
            raise ValueError(f'Replacement для {slot_id} содержит HTML; разрешен только plain text.')
        replacements[slot_id] = replacement
    if set(replacements) != set(expected_ids):
        missing = sorted(set(expected_ids) - set(replacements))
        raise ValueError(f'Targeted repair не вернул все обязательные slots: {missing}.')
    return replacements
def build_scoped_repair_verification_prompt(repair_payload: dict, replacements: dict[str, str]) -> tuple[str, dict]:
    # Формирует verify payload только для исходных findings и реально измененных target slots.
    verification_targets = []
    for repair_target in repair_payload.get('repair_targets', []):
        slot_id = repair_target['target_slot_id']
        repaired_translation = replacements.get(slot_id)
        if repaired_translation is None:
            raise ValueError(f'Для verify отсутствует replacement target slot {slot_id}.')
        for finding in repair_target.get('findings', []):
            verification_targets.append({
                'finding_key': finding['finding_key'],
                'target_slot_id': slot_id,
                'source_units': repair_target.get('source_units', []),
                'before_translation': repair_target.get('current_translation', ''),
                'repaired_translation': repaired_translation,
                'original_finding': finding,
                'left_context': repair_target.get('left_context', ''),
                'right_context': repair_target.get('right_context', ''),
            })
    verification_payload = {'verification_targets': verification_targets}
    prompt = (
        'You are a scoped Chinese-to-Russian semantic repair verifier.\n'
        'Verify ONLY whether each ORIGINAL_FINDING was fixed inside its listed repaired target slot. '
        'Do not audit the rest of the chapter and do not invent unrelated findings.\n'
        'Use only SOURCE_UNITS, BEFORE_TRANSLATION, REPAIRED_TRANSLATION, and the narrow LEFT/RIGHT context supplied here. '
        'Never use external canon, fandom knowledge, another edition, or assumptions not explicit in these fields.\n'
        'For every finding_key return exactly one status: RESOLVED, NOT_RESOLVED, NEW_LOCAL_REGRESSION, or UNCERTAIN. '
        'NEW_LOCAL_REGRESSION means the repair fixed or changed the original issue but introduced a new direct contradiction in the same repaired slot.\n'
        'repaired_excerpt must be an exact substring of REPAIRED_TRANSLATION. For UNCERTAIN it may be empty.\n'
        'Return strict JSON only, exactly: '
        '{"verdicts":[{"finding_key":"SF_...","target_slot_id":"TGT_000000","status":"RESOLVED",'
        '"repaired_excerpt":"...","reason":"Краткое объяснение на русском"}]}\n'
        'Return every requested finding_key exactly once and no unrequested keys.\n\n'
        'VERIFICATION_TARGETS:\n' + json.dumps(verification_targets, ensure_ascii=False, indent=2)
    )
    return prompt, verification_payload
def parse_scoped_repair_verification_response(raw_text: str, verification_payload: dict) -> dict:
    # Валидирует scoped verdicts и запрещает verifier-модели расширять исходный finding scope.
    parsed = json.loads(_clean_json_response(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('verdicts'), list):
        raise ValueError('Repair verify должен вернуть JSON object с массивом verdicts.')
    expected = {item['finding_key']: item for item in verification_payload.get('verification_targets', [])}
    verdicts = {}
    for raw in parsed['verdicts']:
        if not isinstance(raw, dict):
            raise ValueError('Каждый repair verify verdict должен быть JSON object.')
        finding_key = raw.get('finding_key')
        target = expected.get(finding_key)
        if target is None or finding_key in verdicts:
            raise ValueError(f'Недопустимый или повторный finding_key: {finding_key!r}.')
        target_slot_id = raw.get('target_slot_id')
        if target_slot_id != target['target_slot_id']:
            raise ValueError(f'Verify verdict {finding_key} ссылается на чужой target slot.')
        status = str(raw.get('status', '')).upper()
        if status not in _REPAIR_VERDICTS:
            raise ValueError(f'Неизвестный repair verify status: {status!r}.')
        repaired_excerpt = str(raw.get('repaired_excerpt', ''))
        reason = str(raw.get('reason', '')).strip()
        if not reason:
            raise ValueError(f'Пустое объяснение repair verify для {finding_key}.')
        if status != 'UNCERTAIN' and (not repaired_excerpt or repaired_excerpt not in target['repaired_translation']):
            raise ValueError(f'Repair verify excerpt для {finding_key} не подтвержден repaired target slot.')
        if repaired_excerpt and repaired_excerpt not in target['repaired_translation']:
            raise ValueError(f'Repair verify excerpt для {finding_key} не найден в repaired target slot.')
        verdicts[finding_key] = {
            'finding_key': finding_key,
            'target_slot_id': target_slot_id,
            'status': status,
            'repaired_excerpt': repaired_excerpt,
            'reason': reason,
        }
    if set(verdicts) != set(expected):
        missing = sorted(set(expected) - set(verdicts))
        raise ValueError(f'Repair verify не вернул все обязательные findings: {missing}.')
    ordered = [verdicts[item['finding_key']] for item in verification_payload.get('verification_targets', [])]
    statuses = {item['status'] for item in ordered}
    if statuses == {'RESOLVED'}:
        overall_status = 'resolved'
    elif statuses.intersection({'NOT_RESOLVED', 'NEW_LOCAL_REGRESSION'}):
        overall_status = 'rejected'
    else:
        overall_status = 'pending'
    return {'completed': True, 'status': overall_status, 'verdicts': ordered, 'error': None}
async def run_scoped_repair_verification(worker, repair_payload: dict, replacements: dict[str, str], log_prefix: str = '') -> dict:
    # Выполняет один narrow verify call и возвращает pending вместо потери repair candidate при transport/API сбое.
    prompt, verification_payload = build_scoped_repair_verification_prompt(repair_payload, replacements)
    verify_handler = (
        getattr(worker, 'targeted_repair_api_handler_instance', None)
        or getattr(worker, 'semantic_audit_api_handler_instance', None)
        or worker.api_handler_instance
    )
    prompt_builder = getattr(worker, 'prompt_builder', None)
    previous_system_instruction = getattr(prompt_builder, 'system_instruction', None) if prompt_builder is not None else None
    if prompt_builder is not None:
        prompt_builder.system_instruction = None
    try:
        try:
            raw_response = await verify_handler.execute_api_call(
                prompt,
                f'{log_prefix} [REPAIR VERIFY]'.strip(),
                allow_incomplete=False,
                use_stream=False,
                max_output_tokens=2048,
                request_role='repair_verify',
            )
            result = parse_scoped_repair_verification_response(raw_response, verification_payload)
        except _REPAIR_API_ERRORS + (json.JSONDecodeError, ValueError, TypeError) as error:
            # Помечает transport partial как NetworkError, чтобы durable verify task вернулся non-countable, сохранив candidate.
            network_partial = isinstance(error, PartialGenerationError) and bool(getattr(error, 'is_network_partial', False))
            error_type = 'NetworkError' if network_partial else type(error).__name__
            result = {'completed': False, 'status': 'pending', 'verdicts': [], 'error_type': error_type, 'error': f'{type(error).__name__}: {error}'}
        result['verification_payload'] = verification_payload
        return result
    finally:
        if prompt_builder is not None:
            prompt_builder.system_instruction = previous_system_instruction
def apply_targeted_replacements(translated_html: str, replacements: dict[str, str], provenance: list[dict] | None = None) -> str:
    # Заменяет только адресованные target units; stable provenance разрешает точный substring repair без DOM-index зависимости.
    if not replacements:
        return translated_html
    soup = BeautifulSoup(translated_html, 'html.parser')
    nodes = _visible_target_nodes(soup)
    if provenance:
        by_slot = {}
        for item in provenance:
            slot_id = item.get('target_slot_id')
            signature = (item.get('target_fragment_id') or slot_id, item.get('translated_text', ''), item.get('target_dom_path') or '')
            previous = by_slot.get(slot_id)
            if previous is not None and previous != signature:
                raise ValueError(f'Stable provenance slot {slot_id} имеет противоречивые alignment edges.')
            by_slot[slot_id] = signature
        for slot_id, replacement in replacements.items():
            signature = by_slot.get(slot_id)
            if signature is None:
                raise ValueError(f'Target slot отсутствует в stable provenance: {slot_id}.')
            _, current, dom_path = signature
            node = _target_node_by_dom_path(soup, dom_path)
            if node is not None:
                if str(node).strip() != current.strip():
                    raise ValueError(f'Stable provenance DOM path {dom_path} больше не подтверждает slot {slot_id}.')
                node.replace_with(str(node).replace(current, replacement, 1) if current in str(node) else replacement)
                continue
            matches = [(candidate, str(candidate).count(current)) for candidate in nodes if current and current in str(candidate)]
            if sum(count for _, count in matches) != 1:
                raise ValueError(f'Stable provenance slot {slot_id} нельзя однозначно локализовать в final HTML.')
            candidate = next(candidate for candidate, count in matches if count)
            candidate.replace_with(str(candidate).replace(current, replacement, 1))
        return str(soup)
    before_slots = {f'TGT_{index:06d}': str(node) for index, node in enumerate(nodes)}
    for slot_id, replacement in replacements.items():
        try:
            index = int(slot_id.removeprefix('TGT_'))
        except ValueError as error:
            raise ValueError(f'Некорректный target_slot_id: {slot_id}.') from error
        if index < 0 or index >= len(nodes):
            raise ValueError(f'Target slot вне диапазона: {slot_id}.')
        nodes[index].replace_with(replacement)
    repaired_html = str(soup)
    after_nodes = prepare_target_snapshot(repaired_html).visible_text_nodes
    after_slots = {f'TGT_{index:06d}': str(node) for index, node in enumerate(after_nodes)}
    if set(before_slots) != set(after_slots):
        raise ValueError('Targeted repair изменил количество или адресацию visible target slots.')
    for slot_id, text in before_slots.items():
        if slot_id not in replacements and after_slots[slot_id] != text:
            raise ValueError(f'Targeted repair изменил незапрошенный slot {slot_id}.')
    return repaired_html
def _updated_provenance(provenance: list[dict] | None, replacements: dict[str, str]) -> list[dict]:
    # Возвращает новый provenance snapshot и помечает только реально измененные fragments как targeted_repair.
    if not provenance:
        return []
    return [
        {
            **item,
            'translated_text': replacements.get(item['target_slot_id'], item['translated_text']),
            'origin': 'targeted_repair' if item['target_slot_id'] in replacements else item.get('origin', 'translation'),
        }
        for item in provenance
    ]
def _decode_persisted_finding(row: dict) -> dict:
    # Восстанавливает runtime semantic finding из durable SQLite row без потери finding identity.
    evidence = json.loads(row['evidence_json']) if row.get('evidence_json') else {}
    finding = {
        'finding_id': int(row['finding_id']),
        'code': row['check_code'],
        'severity': row['severity'],
        'message': row['message'],
        'source_unit_id': row.get('source_unit_id'),
        'evidence': evidence,
    }
    finding['finding_key'] = evidence.get('finding_key') or _semantic_finding_key(finding)
    finding['repair_allowed'] = evidence.get('repair_allowed', True)
    return finding
def build_pending_candidate_verification_context(quality_store, candidate_id: int) -> dict:
    # Восстанавливает exact scoped verify payload из durable draft/candidate provenance и исходных findings.
    candidate = quality_store.get_repair_candidate(candidate_id)
    if candidate is None:
        raise KeyError(f'Repair candidate не найден: {candidate_id}')
    if candidate['verification_status'] != 'pending':
        return {'candidate': candidate, 'terminal': True}
    draft_revision_id = int(candidate['draft_revision_id'])
    draft = quality_store.get_revision(draft_revision_id)
    if draft is None:
        raise KeyError(f'Draft translation revision не найдена: {draft_revision_id}')
    draft_provenance = quality_store.list_translation_provenance(draft_revision_id)
    candidate_provenance = candidate.get('candidate_provenance') or []
    if not draft_provenance or not candidate_provenance:
        raise ValueError('Pending repair candidate не содержит полного draft/candidate provenance.')
    expected_keys = set(candidate.get('finding_keys') or [])
    persisted_rows = quality_store.get_unresolved_findings(draft_revision_id)
    findings = [_decode_persisted_finding(dict(row)) for row in persisted_rows]
    selected_findings = [finding for finding in findings if finding['finding_key'] in expected_keys]
    if {finding['finding_key'] for finding in selected_findings} != expected_keys:
        raise ValueError('Pending repair candidate потерял часть исходных semantic findings.')
    audit_result = {'completed': True, 'findings': selected_findings, 'invalid_findings': 0, 'error': None}
    _, repair_payload = build_targeted_repair_prompt(
        draft['source_content'],
        draft['translated_content'],
        audit_result,
        document_id=draft['document_id'],
        provenance=draft_provenance,
    )
    expected_slots = [target['target_slot_id'] for target in repair_payload.get('repair_targets', [])]
    if set(expected_slots) != set(candidate.get('target_slot_ids') or []):
        raise ValueError('Pending repair candidate target slots не совпадают с исходным repair scope.')
    candidate_by_slot = {}
    for edge in candidate_provenance:
        slot_id = edge.get('target_slot_id')
        text_value = edge.get('translated_text')
        if slot_id not in expected_slots:
            continue
        previous = candidate_by_slot.get(slot_id)
        if previous is not None and previous != text_value:
            raise ValueError(f'Candidate provenance содержит противоречивый target slot {slot_id}.')
        candidate_by_slot[slot_id] = text_value
    if set(candidate_by_slot) != set(expected_slots):
        raise ValueError('Pending repair candidate не подтверждает все target slots provenance-данными.')
    return {
        'candidate': candidate,
        'draft': draft,
        'draft_findings': findings,
        'selected_findings': selected_findings,
        'selected_finding_ids': [finding['finding_id'] for finding in selected_findings],
        'pending_marker_ids': [
            finding['finding_id'] for finding in findings
            if finding['code'] == 'TARGETED_REPAIR_PENDING_VERIFY'
        ],
        'draft_provenance': draft_provenance,
        'candidate_provenance': candidate_provenance,
        'repair_payload': repair_payload,
        'replacements': candidate_by_slot,
        'terminal': False,
    }
async def verify_pending_repair_candidate(worker, quality_store, candidate_id: int, log_prefix: str = '') -> dict:
    # Продолжает только scoped verify сохраненного candidate и не повторяет translation, audit или repair generation.
    try:
        context = build_pending_candidate_verification_context(quality_store, candidate_id)
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as error:
        return {
            'completed': True, 'status': 'review_required', 'verdicts': [],
            'candidate_id': int(candidate_id),
            'error_type': type(error).__name__, 'error': str(error), 'context': None,
        }
    if context.get('terminal'):
        return {
            'completed': True, 'status': context['candidate']['verification_status'],
            'verdicts': [], 'error': None, 'context': context,
        }
    verification_result = await run_scoped_repair_verification(
        worker,
        context['repair_payload'],
        context['replacements'],
        log_prefix=log_prefix,
    )
    verification_result['context'] = context
    return verification_result
def persist_pending_repair_candidate_verdict(quality_store, context: dict | None, verification_result: dict, final_html: str | None = None) -> dict:
    # Идемпотентно финализирует durable candidate либо оставляет original draft с честным terminal quality state.
    if not context:
        candidate_id = verification_result.get('candidate_id')
        candidate = quality_store.get_repair_candidate(int(candidate_id)) if candidate_id is not None else None
        if candidate is None or candidate.get('verification_status') != 'pending':
            return {'status': 'review_required', 'final_revision_id': None, 'changed': False}
        quality_store.update_repair_candidate_status(
            int(candidate_id),
            'review_required',
            verification_result=verification_result,
            error=verification_result.get('error') or 'Не удалось восстановить scoped verify context.',
        )
        draft_revision_id = int(candidate['draft_revision_id'])
        pending_markers = [
            finding['finding_id'] for finding in quality_store.get_unresolved_findings(draft_revision_id)
            if finding['check_code'] == 'TARGETED_REPAIR_PENDING_VERIFY'
        ]
        quality_store.resolve_findings(pending_markers)
        quality_store.add_finding(
            draft_revision_id,
            'TARGETED_REPAIR_VERIFY_CONTEXT_INVALID',
            'warning',
            'Repair candidate сохранен для ручной проверки: scoped verify context поврежден или неполон.',
            evidence={'candidate_id': int(candidate_id), 'verification': verification_result},
        )
        quality_store.refresh_quality_status(draft_revision_id, completed=True)
        return {'status': 'review_required', 'final_revision_id': None, 'changed': True}
    candidate = context['candidate']
    candidate_id = int(candidate['candidate_id'])
    current = quality_store.get_repair_candidate(candidate_id)
    if current is None:
        raise KeyError(f'Repair candidate не найден: {candidate_id}')
    if current['verification_status'] != 'pending':
        return {'status': current['verification_status'], 'final_revision_id': None, 'changed': False}
    draft_revision_id = int(candidate['draft_revision_id'])
    status = verification_result.get('status')
    if not verification_result.get('completed') or status == 'pending':
        quality_store.update_repair_candidate_status(
            candidate_id, 'pending', verification_result=verification_result,
            error=verification_result.get('error'),
        )
        quality_store.set_quality_status(draft_revision_id, 'repair_pending_verify')
        return {'status': 'pending', 'final_revision_id': None, 'changed': True}
    marker_ids = context.get('pending_marker_ids', [])
    if status != 'resolved':
        terminal_status = 'review_required' if status == 'review_required' else 'rejected'
        quality_store.update_repair_candidate_status(
            candidate_id, terminal_status, verification_result=verification_result,
            error=verification_result.get('error') or f'Scoped verify status: {status}',
        )
        quality_store.resolve_findings(marker_ids)
        if terminal_status == 'review_required':
            quality_store.add_finding(
                draft_revision_id,
                'TARGETED_REPAIR_VERIFY_REVIEW',
                'warning',
                'Сохраненный repair candidate требует ручной проверки и не опубликован.',
                evidence={'candidate_id': candidate_id, 'verification': verification_result},
            )
        quality_store.refresh_quality_status(draft_revision_id, completed=True)
        return {'status': terminal_status, 'final_revision_id': None, 'changed': True}
    draft = context['draft']
    final_content = final_html if final_html is not None else candidate['candidate_content']
    final_audit = _audit_after_scoped_verification(
        {'completed': True, 'findings': context['draft_findings'], 'invalid_findings': 0, 'error': None},
        verification_result,
    )
    final_audit['findings'] = [
        finding for finding in final_audit.get('findings', [])
        if finding.get('code') != 'TARGETED_REPAIR_PENDING_VERIFY'
    ]
    final_revision_id = quality_store.record_translation(
        original_path=draft['original_path'],
        source_content=draft['source_content'],
        translated_content=final_content,
        version_suffix=draft['version_suffix'],
        provider_id=draft.get('provider_id'),
        document_id=draft['document_id'],
    )
    quality_store.record_translation_provenance(final_revision_id, context['candidate_provenance'])
    persist_semantic_audit(quality_store, final_revision_id, final_audit)
    quality_store.record_repair_link(
        draft_revision_id,
        final_revision_id,
        source_unit_ids=candidate.get('source_unit_ids') or [],
        target_slot_ids=candidate.get('target_slot_ids') or [],
        verification_result=verification_result,
    )
    quality_store.resolve_findings(context.get('selected_finding_ids', []) + marker_ids)
    quality_store.update_repair_candidate_status(
        candidate_id, 'accepted', verification_result=verification_result, error=None,
    )
    quality_store.refresh_quality_status(final_revision_id, completed=True)
    quality_store.set_quality_status(draft_revision_id, 'rejected')
    return {'status': 'accepted', 'final_revision_id': final_revision_id, 'changed': True}
def build_deterministic_repair_prompt(source_html: str, translated_html: str, gate_findings: list[dict]) -> tuple[str, dict]:
    # Строит компактный repair prompt только для exact target slots, локализованных deterministic gates.
    localized = localize_blocking_gate_findings(source_html, translated_html, gate_findings)
    source_nodes = prepare_source_chapter(source_html).visible_text_nodes
    target_nodes = prepare_target_snapshot(translated_html).visible_text_nodes
    if not localized or len(source_nodes) != len(target_nodes):
        return '', {'repair_targets': []}
    by_slot = {}
    for finding in localized:
        slot_id = (finding.get('evidence') or {}).get('target_slot_id')
        if slot_id:
            by_slot.setdefault(slot_id, []).append(finding)
    repair_targets = []
    for slot_id in sorted(by_slot):
        index = int(slot_id.removeprefix('TGT_'))
        repair_targets.append({
            'target_slot_id': slot_id,
            'source_text': str(source_nodes[index]),
            'current_translation': str(target_nodes[index]),
            'findings': [
                {
                    'code': finding['code'],
                    'message': finding['message'],
                    'evidence': finding.get('evidence') or {},
                }
                for finding in by_slot[slot_id]
            ],
            'left_context': str(target_nodes[index - 1]) if index > 0 else '',
            'right_context': str(target_nodes[index + 1]) if index + 1 < len(target_nodes) else '',
        })
    repair_payload = {'repair_targets': repair_targets}
    prompt = (
        'You are a Chinese-to-Russian deterministic QA repair editor.\n'
        'Repair ONLY the listed TARGET_SLOTS. Do not rewrite, polish, reorder, merge, or split any other text.\n'
        'Each replacement must be plain Russian text with no HTML.\n'
        'SOURCE_TEXT is authoritative. Fix exactly the listed deterministic violations: visible CJK residue, required canonical terminology, or a proven canonical character/entity substitution.\n'
        'Preserve every other fact, number, name, punctuation intent, and local literary voice.\n'
        'Return strict JSON only: {"repairs":[{"target_slot_id":"TGT_000000","replacement":"..."}]}\n'
        'Return every requested target_slot_id exactly once and no unrequested IDs.\n\n'
        'REPAIR_TARGETS:\n' + json.dumps(repair_targets, ensure_ascii=False, indent=2)
    )
    return prompt, repair_payload
def _post_repair_contamination_error(source_html: str, before_html: str, after_html: str, target_slot_ids: list[str]) -> str | None:
    # Rejects only *new* adjacent target contamination introduced by a local repair.
    source_nodes = prepare_source_chapter(source_html).visible_text_nodes
    before_nodes = prepare_target_snapshot(before_html).visible_text_nodes
    after_nodes = prepare_target_snapshot(after_html).visible_text_nodes
    if not source_nodes or len(source_nodes) != len(before_nodes) or len(before_nodes) != len(after_nodes):
        return 'post-repair contamination gate: DOM slot addressing changed'
    changed = set()
    for slot_id in target_slot_ids:
        try:
            changed.add(int(str(slot_id).removeprefix('TGT_')))
        except (TypeError, ValueError):
            return f'post-repair contamination gate: invalid target slot {slot_id!r}'
    checked = set()
    for index in sorted(changed):
        if not 0 <= index < len(after_nodes):
            return f'post-repair contamination gate: target slot out of range TGT_{index:06d}'
        for neighbor in (index - 1, index + 1):
            if not 0 <= neighbor < len(after_nodes):
                continue
            pair = tuple(sorted((index, neighbor)))
            if pair in checked:
                continue
            checked.add(pair)
            before_bad = target_contamination_suspected(
                str(before_nodes[pair[0]]), str(before_nodes[pair[1]]),
                str(source_nodes[pair[0]]), str(source_nodes[pair[1]]), short_spillover=True,
            )
            after_bad = target_contamination_suspected(
                str(after_nodes[pair[0]]), str(after_nodes[pair[1]]),
                str(source_nodes[pair[0]]), str(source_nodes[pair[1]]), short_spillover=True,
            )
            if after_bad and not before_bad:
                return f'post-repair contamination gate: new adjacent duplicate/spillover at TGT_{pair[0]:06d}/TGT_{pair[1]:06d}'
    return None


async def run_deterministic_targeted_repair_if_needed(
    worker,
    source_html: str,
    translated_html: str,
    gate_findings: list[dict],
    log_prefix: str = '',
    current_chapters_list=None,
    marked_translated_html: str | None = None,
    alignment_proven: bool | None = None,
) -> dict:
    # Выполняет один локальный deterministic repair и сохраняет TSEG markers только при доказанной одинаковой DOM-адресации.
    diagnostics = getattr(worker, 'run_diagnostics', None)
    repair_call_id = None
    base_outcome = {'attempted': False, 'succeeded': False, 'final_html': translated_html, 'target_slot_ids': [], 'error': None}
    blockers = [finding for finding in gate_findings if finding.get('blocking')]
    if not blockers:
        return base_outcome
    supported = {'CJK_RESIDUE', 'TERM_REQUIRED_MISSING', 'TERM_ENTITY_SUBSTITUTION', 'TERM_ENTITY_ALIAS_DRIFT'}
    blocker_codes = {finding.get('code') for finding in blockers}
    if not blocker_codes.issubset(supported):
        return base_outcome
    localized = localize_blocking_gate_findings(source_html, translated_html, gate_findings)
    for blocker in blockers:
        code = blocker.get('code')
        if code in {'TERM_REQUIRED_MISSING', 'TERM_ENTITY_SUBSTITUTION', 'TERM_ENTITY_ALIAS_DRIFT'}:
            evidence = blocker.get('evidence') or {}
            matched = any(
                item.get('code') == code
                and (item.get('evidence') or {}).get('source') == evidence.get('source')
                and (item.get('evidence') or {}).get('target') == evidence.get('target')
                for item in localized
            )
        else:
            matched = any(item.get('code') == code for item in localized)
        if not matched:
            return base_outcome
    prompt, repair_payload = build_deterministic_repair_prompt(source_html, translated_html, gate_findings)
    if not repair_payload['repair_targets']:
        return base_outcome
    if marked_translated_html is not None:
        clean_nodes = prepare_target_snapshot(translated_html).visible_text_nodes
        marked_nodes = prepare_target_snapshot(marked_translated_html).visible_text_nodes
        if len(clean_nodes) != len(marked_nodes) or any(str(clean) != str(marked) for clean, marked in zip(clean_nodes, marked_nodes)):
            return {**base_outcome, 'error': 'TSEG-marked target не имеет доказанной one-to-one DOM адресации для локального repair.'}
    repair_handler = (
        getattr(worker, 'targeted_repair_api_handler_instance', None)
        or getattr(worker, 'semantic_audit_api_handler_instance', None)
        or worker.api_handler_instance
    )
    prompt_builder = getattr(worker, 'prompt_builder', None)
    previous_system_instruction = getattr(prompt_builder, 'system_instruction', None) if prompt_builder is not None else None
    if prompt_builder is not None:
        prompt_builder.system_instruction = None
    try:
        try:
            raw_response = await repair_handler.execute_api_call(
                prompt,
                f'{log_prefix} [DETERMINISTIC REPAIR]'.strip(),
                allow_incomplete=False,
                use_stream=False,
                max_output_tokens=4096,
                request_role='deterministic_repair',
            )
            repair_call_id = diagnostics.current_api_call_id() if diagnostics else None
            replacements = parse_targeted_repair_response(raw_response, repair_payload)
        except RequestBudgetExceededError:
            # Local RPD admission failed before provider start. This is resource scheduling, not semantic repair failure;
            # let the worker requeue/rotate instead of triggering a more expensive translation recovery strategy.
            raise
        except _REPAIR_API_ERRORS + (json.JSONDecodeError, ValueError, TypeError) as error:
            repair_call_id = diagnostics.current_api_call_id() if diagnostics else repair_call_id
            if diagnostics:
                diagnostics.annotate_api_call(repair_call_id, stage='deterministic_repair_validation', status='rejected', reason=str(error), decision='repair_failed')
            return {**base_outcome, 'attempted': True, 'error': str(error)}
    finally:
        if prompt_builder is not None:
            prompt_builder.system_instruction = previous_system_instruction
    current_by_slot = {item['target_slot_id']: item['current_translation'] for item in repair_payload['repair_targets']}
    if all(replacements[slot_id] == current_by_slot[slot_id] for slot_id in replacements):
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='deterministic_repair_validation', status='rejected', reason='Repair model не изменил ни одного затронутого target slot.', decision='repair_failed')
        return {**base_outcome, 'attempted': True, 'error': 'Repair model не изменил ни одного затронутого target slot.'}
    try:
        repaired_html = apply_targeted_replacements(translated_html, replacements)
        marked_repaired_html = apply_targeted_replacements(marked_translated_html, replacements) if marked_translated_html is not None else None
    except ValueError as error:
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='deterministic_repair_validation', status='rejected', reason=str(error), decision='repair_failed')
        return {**base_outcome, 'attempted': True, 'error': str(error)}
    target_slot_ids = [item['target_slot_id'] for item in repair_payload['repair_targets']]
    contamination_error = _post_repair_contamination_error(
        source_html, translated_html, repaired_html, target_slot_ids
    )
    if contamination_error:
        if diagnostics:
            diagnostics.annotate_api_call(
                repair_call_id,
                stage='deterministic_repair_validation',
                status='rejected',
                reason=contamination_error,
                decision='repair_failed',
            )
        return {**base_outcome, 'attempted': True, 'error': contamination_error}
    remaining = run_translation_gates(
        source_html,
        repaired_html,
        context_manager=getattr(worker, 'context_manager', None),
        current_chapters_list=current_chapters_list,
        alignment_proven=alignment_proven,
    )
    gate_error = blocking_gate_message(remaining)
    if gate_error:
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='deterministic_repair_validation', status='rejected', reason=f'Deterministic QA: {gate_error}', decision='repair_failed')
        return {**base_outcome, 'attempted': True, 'error': f'Deterministic QA: {gate_error}'}
    if diagnostics:
        diagnostics.annotate_api_call(
            repair_call_id,
            stage='deterministic_repair_validation',
            status='accepted',
            decision='repair_applied',
            details={'target_slot_ids': target_slot_ids},
        )
    worker._post_event('log_message', {
        'message': f"[DETERMINISTIC-REPAIR] {log_prefix}: подтвержден локальный ремонт {len(target_slot_ids)} target slot(s) без полного retry."
    })
    return {'attempted': True, 'succeeded': True, 'final_html': repaired_html, 'marked_final_html': marked_repaired_html, 'target_slot_ids': target_slot_ids, 'error': None}
def _audit_after_scoped_verification(audit_result: dict, verification_result: dict) -> dict:
    # Удаляет только исходные findings, подтвержденно закрытые scoped verifier-ом, не создавая нового full-chapter verdict.
    resolved_keys = {
        item['finding_key'] for item in verification_result.get('verdicts', [])
        if item.get('status') == 'RESOLVED'
    }
    final_audit = dict(audit_result or {})
    final_audit['findings'] = [
        finding for finding in final_audit.get('findings', [])
        if _semantic_finding_key(finding) not in resolved_keys
    ]
    final_audit['repair_verification'] = verification_result
    final_audit['completed'] = True
    final_audit['error'] = None
    return final_audit
def _repair_pending_verification_outcome(translated_html: str, audit_result: dict, repaired_html: str, candidate_provenance: list[dict], affected_findings: list[dict], verification_result: dict, draft_provenance: list[dict] | None = None) -> dict:
    # Сохраняет original draft и отдельный durable candidate, когда narrow verify временно недоступен или uncertain.
    message = verification_result.get('error') or 'Scoped repair verification не завершен.'
    finding_keys = sorted({_semantic_finding_key(finding) for finding in affected_findings})
    augmented_audit = dict(audit_result or {})
    findings = list(augmented_audit.get('findings', []))
    source_unit_id = affected_findings[0].get('source_unit_id') if affected_findings else None
    findings.append({
        'code': 'TARGETED_REPAIR_PENDING_VERIFY',
        'severity': 'warning',
        'message': f'Кандидат локального semantic repair ожидает проверки: {message}',
        'source_unit_id': source_unit_id,
        'repair_allowed': False,
        'evidence': {
            'error': message,
            'finding_keys': finding_keys,
            'verification_status': verification_result.get('status', 'pending'),
        },
    })
    augmented_audit['findings'] = findings
    return {
        'attempted': True,
        'succeeded': False,
        'pending_verify': True,
        'verification_status': 'pending',
        'verification_result': verification_result,
        'draft_html': translated_html,
        'draft_audit_result': augmented_audit,
        'draft_provenance': draft_provenance or [],
        'candidate_html': repaired_html,
        'candidate_provenance': candidate_provenance,
        'final_html': translated_html,
        'final_audit_result': augmented_audit,
        'final_provenance': draft_provenance or [],
        'source_unit_ids': sorted({finding.get('source_unit_id') for finding in affected_findings if finding.get('source_unit_id')}),
        'target_slot_ids': sorted({(finding.get('evidence') or {}).get('target_slot_id') for finding in affected_findings if (finding.get('evidence') or {}).get('target_slot_id')}),
        'finding_keys': finding_keys,
        'error': message,
    }
def _repair_failure_outcome(translated_html: str, audit_result: dict, error: Exception | str, affected_findings: list[dict], *, attempted: bool, candidate_html: str | None = None, candidate_provenance: list[dict] | None = None, verification_result: dict | None = None, draft_provenance: list[dict] | None = None) -> dict:
    # Возвращает fail-safe outcome, сохраняющий исходный draft и rejected candidate diagnostics без публикации candidate.
    message = str(error)
    finding_keys = sorted({_semantic_finding_key(finding) for finding in affected_findings})
    augmented_audit = dict(audit_result or {})
    findings = list(augmented_audit.get('findings', []))
    source_unit_id = affected_findings[0].get('source_unit_id') if affected_findings else None
    findings.append({
        'code': 'TARGETED_REPAIR_FAILED',
        'severity': 'warning',
        'message': f'Локальный semantic repair не подтвержден: {message}',
        'source_unit_id': source_unit_id,
        'repair_allowed': False,
        'evidence': {'error': message, 'finding_keys': finding_keys},
    })
    augmented_audit['findings'] = findings
    return {
        'attempted': attempted,
        'succeeded': False,
        'pending_verify': False,
        'verification_status': 'rejected' if attempted else 'not_started',
        'verification_result': verification_result,
        'draft_html': translated_html,
        'draft_audit_result': augmented_audit,
        'draft_provenance': draft_provenance or [],
        'candidate_html': candidate_html,
        'candidate_provenance': candidate_provenance or [],
        'final_html': translated_html,
        'final_audit_result': augmented_audit,
        'final_provenance': draft_provenance or [],
        'source_unit_ids': sorted({finding.get('source_unit_id') for finding in affected_findings if finding.get('source_unit_id')}),
        'target_slot_ids': sorted({(finding.get('evidence') or {}).get('target_slot_id') for finding in affected_findings if (finding.get('evidence') or {}).get('target_slot_id')}),
        'finding_keys': finding_keys,
        'error': message,
    }
async def run_targeted_repair_if_needed(worker, source_html: str, translated_html: str, audit_result: dict | None, document_id: str | None = None, log_prefix: str = '', current_chapters_list=None, provenance: list[dict] | None = None) -> dict:
    # Выполняет bounded repair и принимает candidate только по narrow verdict исходных findings.
    diagnostics = getattr(worker, 'run_diagnostics', None)
    repair_call_id = None
    affected_findings = _blocking_semantic_findings(audit_result)
    base_outcome = {
        'attempted': False,
        'succeeded': False,
        'pending_verify': False,
        'verification_status': 'not_started',
        'draft_html': translated_html,
        'draft_audit_result': audit_result,
        'draft_provenance': provenance or [],
        'candidate_html': None,
        'candidate_provenance': [],
        'verification_result': None,
        'final_html': translated_html,
        'final_audit_result': audit_result,
        'source_unit_ids': [],
        'target_slot_ids': [],
        'finding_keys': [],
        'final_provenance': provenance or [],
        'error': None,
    }
    if not affected_findings or not getattr(worker, 'targeted_repair_enabled', False):
        return base_outcome
    prompt, repair_payload = build_targeted_repair_prompt(source_html, translated_html, audit_result, document_id=document_id, provenance=provenance)
    if not repair_payload['repair_targets']:
        return _repair_failure_outcome(translated_html, audit_result, 'Auditor findings не сопоставлены с target slots.', affected_findings, attempted=True)
    prompt_builder = getattr(worker, 'prompt_builder', None)
    repair_handler = (
        getattr(worker, 'targeted_repair_api_handler_instance', None)
        or getattr(worker, 'semantic_audit_api_handler_instance', None)
        or worker.api_handler_instance
    )
    previous_system_instruction = getattr(prompt_builder, 'system_instruction', None) if prompt_builder is not None else None
    if prompt_builder is not None:
        prompt_builder.system_instruction = None
    try:
        try:
            raw_response = await repair_handler.execute_api_call(
                prompt,
                f'{log_prefix} [TARGETED REPAIR]'.strip(),
                allow_incomplete=False,
                use_stream=False,
                max_output_tokens=4096,
                request_role='targeted_repair',
            )
            repair_call_id = diagnostics.current_api_call_id() if diagnostics else None
            replacements = parse_targeted_repair_response(raw_response, repair_payload)
        except _REPAIR_API_ERRORS as error:
            repair_call_id = diagnostics.current_api_call_id() if diagnostics else repair_call_id
            if diagnostics:
                diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason=str(error), decision='repair_failed')
            return _repair_failure_outcome(translated_html, audit_result, error, affected_findings, attempted=True)
        except (json.JSONDecodeError, ValueError, TypeError) as error:
            repair_call_id = diagnostics.current_api_call_id() if diagnostics else repair_call_id
            if diagnostics:
                diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason=str(error), decision='repair_failed')
            return _repair_failure_outcome(translated_html, audit_result, error, affected_findings, attempted=True)
    finally:
        if prompt_builder is not None:
            prompt_builder.system_instruction = previous_system_instruction
    current_by_slot = {item['target_slot_id']: item['current_translation'] for item in repair_payload['repair_targets']}
    if all(replacements[slot_id] == current_by_slot[slot_id] for slot_id in replacements):
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason='Repair model не изменил ни одного затронутого target slot.', decision='repair_failed')
        return _repair_failure_outcome(translated_html, audit_result, 'Repair model не изменил ни одного затронутого target slot.', affected_findings, attempted=True)
    try:
        repaired_html = apply_targeted_replacements(translated_html, replacements, provenance=provenance)
    except ValueError as error:
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason=str(error), decision='repair_failed')
        return _repair_failure_outcome(translated_html, audit_result, error, affected_findings, attempted=True)
    gate_findings = run_translation_gates(
        source_html,
        repaired_html,
        context_manager=getattr(worker, 'context_manager', None),
        current_chapters_list=current_chapters_list,
    )
    gate_error = blocking_gate_message(gate_findings)
    if gate_error:
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason=f'Deterministic QA: {gate_error}', decision='repair_failed')
        return _repair_failure_outcome(translated_html, audit_result, f'Deterministic QA: {gate_error}', affected_findings, attempted=True)
    final_provenance = _updated_provenance(provenance, replacements)
    if diagnostics:
        diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='repair_candidate', decision='repair_verify')
    verification_result = await run_scoped_repair_verification(worker, repair_payload, replacements, log_prefix=log_prefix)
    source_unit_ids = sorted({finding['source_unit_id'] for finding in affected_findings if finding.get('source_unit_id')})
    target_slot_ids = sorted({item['target_slot_id'] for item in repair_payload['repair_targets']})
    if not verification_result.get('completed') or verification_result.get('status') == 'pending':
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='pending_verify', reason=verification_result.get('error'), decision='repair_pending_verify')
        worker._post_event('log_message', {
            'message': f"[TARGETED-REPAIR] {log_prefix}: candidate сохранен, scoped verify ожидает повторной проверки."
        })
        return _repair_pending_verification_outcome(
            translated_html,
            audit_result,
            repaired_html,
            final_provenance,
            affected_findings,
            verification_result,
            draft_provenance=provenance,
        )
    if verification_result.get('status') != 'resolved':
        statuses = ', '.join(item['status'] for item in verification_result.get('verdicts', []))
        if diagnostics:
            diagnostics.annotate_api_call(repair_call_id, stage='targeted_repair_validation', status='rejected', reason=f'Scoped verify: {statuses}', decision='repair_unverified')
        outcome = _repair_failure_outcome(
            translated_html,
            audit_result,
            f'Scoped repair verify отклонил candidate: {statuses}.',
            affected_findings,
            attempted=True,
            candidate_html=repaired_html,
            candidate_provenance=final_provenance,
            verification_result=verification_result,
            draft_provenance=provenance,
        )
        return outcome
    final_audit_result = _audit_after_scoped_verification(audit_result, verification_result)
    if diagnostics:
        diagnostics.annotate_api_call(
            repair_call_id,
            stage='targeted_repair_validation',
            status='accepted',
            decision='repair_applied',
            details={'source_unit_ids': source_unit_ids, 'target_slot_ids': target_slot_ids, 'verification': verification_result},
        )
    worker._post_event('log_message', {
        'message': f"[TARGETED-REPAIR] {log_prefix}: scoped verify подтвердил ремонт {len(target_slot_ids)} target slot(s)."
    })
    return {
        'attempted': True,
        'succeeded': True,
        'pending_verify': False,
        'verification_status': 'resolved',
        'draft_html': translated_html,
        'draft_audit_result': audit_result,
        'draft_provenance': provenance or [],
        'candidate_html': repaired_html,
        'candidate_provenance': final_provenance,
        'verification_result': verification_result,
        'final_html': repaired_html,
        'final_audit_result': final_audit_result,
        'source_unit_ids': source_unit_ids,
        'target_slot_ids': target_slot_ids,
        'finding_keys': sorted({_semantic_finding_key(finding) for finding in affected_findings}),
        'final_provenance': final_provenance,
        'error': None,
    }
def persist_translation_quality(quality_store, original_path: str, source_content: str, translated_content: str, version_suffix: str, provider_id: str | None, semantic_audit_result: dict | None = None, repair_outcome: dict | None = None, document_id: str | None = None, provenance: list[dict] | None = None) -> int:
    # Коммитит каждую revision вместе с provenance, не оставляя частично опубликованных quality-записей.
    if repair_outcome and repair_outcome.get('pending_verify'):
        draft_provenance = repair_outcome.get('draft_provenance') or provenance or []
        draft_revision_id = quality_store.record_translation_with_provenance(
            original_path=original_path,
            source_content=source_content,
            translated_content=repair_outcome['draft_html'],
            version_suffix=version_suffix,
            provider_id=provider_id,
            document_id=document_id,
            provenance=draft_provenance,
        )
        persist_semantic_audit(quality_store, draft_revision_id, repair_outcome.get('draft_audit_result'))
        quality_store.record_pending_repair_candidate(
            draft_revision_id,
            repair_outcome['candidate_html'],
            candidate_provenance=repair_outcome.get('candidate_provenance') or [],
            source_unit_ids=repair_outcome.get('source_unit_ids', []),
            target_slot_ids=repair_outcome.get('target_slot_ids', []),
            finding_keys=repair_outcome.get('finding_keys', []),
            verification_result=repair_outcome.get('verification_result'),
            error=repair_outcome.get('error'),
        )
        quality_store.set_quality_status(draft_revision_id, 'repair_pending_verify')
        return draft_revision_id
    if repair_outcome and repair_outcome.get('attempted') and repair_outcome.get('succeeded'):
        draft_provenance = repair_outcome.get('draft_provenance') or provenance or []
        draft_revision_id = quality_store.record_translation_with_provenance(
            original_path=original_path,
            source_content=source_content,
            translated_content=repair_outcome['draft_html'],
            version_suffix=version_suffix,
            provider_id=provider_id,
            document_id=document_id,
            provenance=draft_provenance,
        )
        draft_finding_ids = persist_semantic_audit(quality_store, draft_revision_id, repair_outcome.get('draft_audit_result'))
        final_provenance = repair_outcome.get('final_provenance') or provenance or []
        final_revision_id = quality_store.record_translation_with_provenance(
            original_path=original_path,
            source_content=source_content,
            translated_content=repair_outcome['final_html'],
            version_suffix=version_suffix,
            provider_id=provider_id,
            document_id=document_id,
            provenance=final_provenance,
        )
        persist_semantic_audit(quality_store, final_revision_id, repair_outcome.get('final_audit_result'))
        quality_store.record_repair_link(
            draft_revision_id,
            final_revision_id,
            source_unit_ids=repair_outcome.get('source_unit_ids', []),
            target_slot_ids=repair_outcome.get('target_slot_ids', []),
            verification_result=repair_outcome.get('verification_result'),
        )
        draft_findings = (repair_outcome.get('draft_audit_result') or {}).get('findings', [])
        repairable_findings = _blocking_semantic_findings(repair_outcome.get('draft_audit_result'))
        resolved_ids = [
            finding_id for finding_id, finding in zip(draft_finding_ids, draft_findings)
            if finding in repairable_findings
        ]
        quality_store.resolve_findings(resolved_ids)
        return final_revision_id
    effective_audit = repair_outcome.get('final_audit_result') if repair_outcome else semantic_audit_result
    revision_id = quality_store.record_translation_with_provenance(
        original_path=original_path,
        source_content=source_content,
        translated_content=translated_content,
        version_suffix=version_suffix,
        provider_id=provider_id,
        document_id=document_id,
        provenance=provenance or [],
        quality_status='deterministic_accepted' if effective_audit is None else 'pending',
    )
    if effective_audit is not None:
        persist_semantic_audit(quality_store, revision_id, effective_audit)
    return revision_id