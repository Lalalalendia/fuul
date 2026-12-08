import asyncio
import json
from types import SimpleNamespace

import pytest

from full_cycle_app.translation.gemini.api.errors import RequestBudgetExceededError, ValidationFailedError
from full_cycle_app.translation.gemini.core.translation_units import (
    SourceAtom,
    coverage_matches_render_domain_contract,
    reconcile_coverage_response,
    reconcile_multi_job_coverage,
)
from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService
from full_cycle_app.translation.gemini.utils.targeted_repair import run_deterministic_targeted_repair_if_needed
from full_cycle_app.translation.gemini.utils.translation_gates import run_translation_gates


def _local(target: str, note: str = 'Термин') -> dict:
    return {
        'rus': target,
        'note': note,
        'scope': 'project',
        'authority': 'required',
        'provenance': {'kind': 'project'},
    }


def _context(glossary: dict):
    return SimpleNamespace(
        global_glossary=glossary,
        glossary_authority={'status': 'READY'},
        regex_service=GlossaryRegexService(glossary),
    )


def test_render_domain_contract_is_machine_enforced_not_prompt_only():
    atoms = [
        SourceAtom('job', '000000', '第一段', 0, render_domain_id='p0'),
        SourceAtom('job', '000001', '第二段', 1, render_domain_id='p0'),
    ]
    split_response = '\n'.join([
        json.dumps({'covers': ['000000'], 'translation': 'Первая часть.'}, ensure_ascii=False),
        json.dumps({'covers': ['000001'], 'translation': 'Вторая часть.'}, ensure_ascii=False),
    ])

    coverage = reconcile_coverage_response(
        split_response,
        atoms,
        default_job_id='job',
        enforce_render_domain_contract=True,
    )

    assert not coverage.complete
    assert coverage.segments == []
    assert coverage.missing_atom_ids == ['000000', '000001']
    assert any(item.get('reason') == 'render_domain_contract_mismatch' for item in coverage.invalid_segments)
    assert not coverage_matches_render_domain_contract(coverage)

    exact_response = json.dumps(
        {'covers': ['000000', '000001'], 'translation': 'Первая часть. Вторая часть.'},
        ensure_ascii=False,
    )
    exact = reconcile_coverage_response(
        exact_response,
        atoms,
        default_job_id='job',
        enforce_render_domain_contract=True,
    )
    assert exact.complete
    assert coverage_matches_render_domain_contract(exact)


def test_multi_job_one_edit_transport_id_drift_is_salvaged_only_when_unambiguous():
    atoms_by_job = {
        'r000011': [SourceAtom('r000011', '000000', '甲', 0)],
        'r000013': [SourceAtom('r000013', '000000', '乙', 0)],
    }
    raw = '\n'.join([
        json.dumps({'job_id': 'r000011', 'covers': ['000000'], 'translation': 'Первый.'}, ensure_ascii=False),
        # Real diagnostics class: r000013 was returned as r000313.
        json.dumps({'job_id': 'r000313', 'covers': ['000000'], 'translation': 'Второй.'}, ensure_ascii=False),
    ])

    coverages = reconcile_multi_job_coverage(raw, atoms_by_job)

    assert coverages['r000011'].complete
    assert coverages['r000013'].complete
    assert [segment.translation for segment in coverages['r000013'].segments] == ['Второй.']
    assert any(
        item.get('reason') == 'job_id_transport_salvage'
        and item.get('provider_job_id') == 'r000313'
        and item.get('resolved_job_id') == 'r000013'
        for item in coverages['r000013'].invalid_segments
    )
    assert not any(item.get('reason') == 'job_id_transport_salvage' for item in coverages['r000011'].invalid_segments)


def test_unproven_alignment_cannot_create_blocking_positional_term_failure():
    glossary = {'九環': _local('девятое кольцо', 'Ранг')}
    source = '<body><p>九環</p></body>'
    target = '<body><p>мастер высокого ранга</p></body>'

    proven = run_translation_gates(source, target, _context(glossary), alignment_proven=True)
    unproven = run_translation_gates(source, target, _context(glossary), alignment_proven=False)

    proven_missing = [item for item in proven if item['code'] == 'TERM_REQUIRED_MISSING']
    unproven_missing = [item for item in unproven if item['code'] == 'TERM_REQUIRED_MISSING']
    assert proven_missing and proven_missing[0]['blocking'] is True
    assert unproven_missing and unproven_missing[0]['blocking'] is False
    assert any(item['code'] == 'ALIGNMENT_UNPROVEN_TERM_QA' for item in unproven)


def test_fleeting_vowel_zamok_inflection_is_accepted():
    glossary = {'魔王城': _local('Замок Владыки Демонов', 'Локация')}
    source = '<body><p>魔王城</p></body>'
    target = '<body><p>Он вышел из Замка Владыки Демонов.</p></body>'

    findings = run_translation_gates(source, target, _context(glossary), alignment_proven=True)

    assert not [item for item in findings if item['code'] == 'TERM_REQUIRED_MISSING']


class _BudgetRejectingHandler:
    async def execute_api_call(self, *args, **kwargs):
        raise RequestBudgetExceededError(
            'RPD budget exhausted before provider start',
            request_role='deterministic_repair',
            remaining=0,
            required=1,
        )


def test_rpd_admission_failure_bubbles_out_of_deterministic_repair():
    worker = SimpleNamespace(
        run_diagnostics=None,
        targeted_repair_api_handler_instance=None,
        semantic_audit_api_handler_instance=None,
        api_handler_instance=_BudgetRejectingHandler(),
        prompt_builder=SimpleNamespace(system_instruction='base'),
    )
    source = '<body><p>原文</p></body>'
    target = '<body><p>原文</p></body>'
    findings = [{
        'code': 'CJK_RESIDUE',
        'severity': 'high',
        'blocking': True,
        'message': 'CJK residue',
        'evidence': {'sample': '原文'},
    }]

    with pytest.raises(RequestBudgetExceededError):
        asyncio.run(run_deterministic_targeted_repair_if_needed(worker, source, target, findings))



def test_debt_pack_envelope_failure_has_deterministic_non_counting_split_primitive():
    from full_cycle_app.translation.gemini.core.request_packing import (
        RequestPack, WorkItem, is_pre_provider_envelope_failure, split_request_pack,
    )

    items = [
        WorkItem(
            work_id=f'debt-{index:03d}', kind='missing', job_id=f'job-{index:03d}',
            chapter_id=f'chapter_{index:03d}.xhtml', payload={},
            source_chars=10 + index, expected_output_chars=20 + index, atom_count=1,
        )
        for index in range(24)
    ]
    pack = RequestPack(
        'debt-test-0000', 'missing', items,
        sum(item.source_chars for item in items),
        sum(item.expected_output_chars for item in items),
    )
    error = ValidationFailedError('conservative token budget 289223 exceeds TPM=250000 configured limit')

    assert is_pre_provider_envelope_failure(error)
    left, right = split_request_pack(pack)

    assert (left.job_count, right.job_count) == (12, 12)
    assert [item.work_id for item in (*left.items, *right.items)] == [item.work_id for item in items]
    assert left.source_chars == sum(item.source_chars for item in left.items)
    assert right.expected_output_chars == sum(item.expected_output_chars for item in right.items)
    # The primitive only reshapes the envelope; it does not mutate WorkItems/attempt counters.
    assert all(item.payload == {} for item in (*left.items, *right.items))
