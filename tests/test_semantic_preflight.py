from types import SimpleNamespace

from full_cycle_app.translation.gemini.utils.chapter_context import (
    context_is_current,
    make_snapshot,
    validate_context_response,
)
from full_cycle_app.translation.gemini.utils.semantic_preflight import (
    build_session_canonical_ledger,
    merge_session_ledger,
    normalize_semantic_terms,
    promote_session_ledger_to_project_glossary,
)
from full_cycle_app.translation.gemini.utils.translation_context import format_translation_context


def _context(label='x'):
    return {
        'summary': label,
        'pov': '',
        'tone_and_register': '',
        'setting': [],
        'active_entities': [],
        'relationships': [],
        'important_events': [],
        'continuity_in': [],
        'continuity_out': [],
        'ambiguous_references': [],
        'reveal_constraints': [],
    }


def test_semantic_terms_are_exact_source_evidence_and_suspicious_codepoints_are_flagged():
    source = '荣山走来。老꽭師没有说话。'
    terms = normalize_semantic_terms([
        {'source': '荣山', 'suggested_ru': 'Жуншань', 'kind': 'person', 'confidence': 0.97},
        {'source': '不存在', 'suggested_ru': 'Выдумка', 'kind': 'person', 'confidence': 0.99},
        {'source': '老꽭師', 'suggested_ru': 'Старый Небесный Наставник', 'kind': 'title', 'confidence': 0.9},
        {'source': '荣山', 'suggested_ru': 'Жун山', 'kind': 'person', 'confidence': 0.99},
        {'source': '荣山', 'suggested_ru': 'Жун꽭', 'kind': 'person', 'confidence': 0.99},
    ], source_text=source)
    assert [item['source'] for item in terms] == ['荣山', '老꽭師']
    assert terms[0]['suspicious_source'] is False
    assert terms[1]['suspicious_source'] is True


def test_context_response_produces_chapter_memory_and_terms_in_one_model_result():
    documents = [{'id': 'c0', 'chapter_path': 'chapter_000090.xhtml', 'source_hash': 's1', 'text': '荣山走来。'}]
    payload = {'c0': {**_context('scene'), 'semantic_terms': [
        {'source': '荣山', 'suggested_ru': 'Жуншань', 'kind': 'person', 'confidence': 0.98},
    ]}}
    rows, invalid = validate_context_response(payload, documents)
    assert invalid == []
    assert rows[0]['context']['summary'] == 'scene'
    assert rows[0]['semantic_terms'][0]['source'] == '荣山'
    assert rows[0]['semantic_terms'][0]['suggested_ru'] == 'Жуншань'


def test_snapshot_fingerprint_covers_semantic_terms():
    snapshot = make_snapshot(
        chapter_path='chapter_000090.xhtml',
        source_hash='source',
        glossary_hash='glossary',
        context=_context(),
        semantic_terms=[{'source': '荣山', 'suggested_ru': 'Жуншань', 'confidence': 0.9}],
    )
    assert context_is_current(snapshot, source_hash='source', glossary_hash='glossary')
    snapshot['semantic_terms'][0]['suggested_ru'] = 'Роншань'
    assert not context_is_current(snapshot, source_hash='source', glossary_hash='glossary')


def test_session_reducer_prefers_project_required_but_overrides_advisory():
    snapshots = {
        'c90': make_snapshot(
            chapter_path='c90', source_hash='1', glossary_hash='g', context=_context(),
            semantic_terms=[
                {'source': '荣山', 'suggested_ru': 'Жуншань', 'kind': 'person', 'confidence': 0.95},
                {'source': '罗天大醮', 'suggested_ru': 'Ритуал Ро Тянь Да Цзяо', 'kind': 'event', 'confidence': 0.92},
                {'source': '王蔼', 'suggested_ru': 'Ван Ай', 'kind': 'person', 'confidence': 0.99},
                {'source': '老꽭師', 'suggested_ru': 'Старый Небесный Наставник', 'kind': 'title', 'confidence': 0.99, 'suspicious_source': True},
            ],
        ),
        'c91': make_snapshot(
            chapter_path='c91', source_hash='2', glossary_hash='g', context=_context(),
            semantic_terms=[
                {'source': '荣山', 'suggested_ru': 'Роншань', 'kind': 'person', 'confidence': 0.4},
                {'source': '荣山', 'suggested_ru': 'Жуншань', 'kind': 'person', 'confidence': 0.9},
                {'source': '罗天大醮', 'suggested_ru': 'Ритуал Ро Тянь Да Цзяо', 'kind': 'event', 'confidence': 0.88},
            ],
        ),
    }
    existing = {
        '王蔼': {'rus': 'Ван Ай', 'authority': 'required', 'scope': 'project'},
        '罗天大醮': {'rus': 'Великое Подношение Ротянь', 'authority': 'advisory', 'scope': 'global'},
    }
    ledger = build_session_canonical_ledger(snapshots, existing, chapter_paths=['c90', 'c91'])
    assert '王蔼' not in ledger['bindings']
    assert ledger['bindings']['荣山']['rus'] == 'Жуншань'
    assert ledger['bindings']['罗天大醮']['rus'] == 'Ритуал Ро Тянь Да Цзяо'
    assert '老꽭師' not in ledger['bindings']
    assert ledger['suspicious_observations'][0]['source'] == '老꽭師'

    merged = merge_session_ledger(existing, ledger)
    assert merged['王蔼']['authority'] == 'required'
    assert merged['罗天大醮']['authority'] == 'session_canonical'
    assert merged['荣山']['rus'] == 'Жуншань'


def test_translation_context_has_distinct_session_bindings_block():
    text = format_translation_context({
        'required': [{'s': '张楚岚', 't': 'Чжан Чулань', 'authority': 'required'}],
        'session': [{'s': '荣山', 't': 'Жуншань', 'authority': 'session_canonical'}],
        'advisory': [],
        'chapter_contexts': [],
        'context_conflicts': [],
        'authority_status': 'READY',
    })
    assert 'REQUIRED_BINDINGS' in text
    assert 'SESSION_BINDINGS' in text
    assert 'Жуншань' in text
    assert 'canonical only for this translation session' in text


def test_glossary_promotion_uses_session_decision_without_overwriting_project_authority():
    existing = [
        {'original': '王蔼', 'rus': 'Ван Ай', 'note': 'утверждено'},
    ]
    ledger = {
        'ledger_fingerprint': 'ledger-1',
        'bindings': {
            '荣山': {
                'rus': 'Жуншань', 'note': 'type=person', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 3, 'confidence': 0.92},
            },
            '罗天大醮': {
                'rus': 'Ритуал Ро Тянь Да Цзяо', 'note': 'type=event', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 2, 'confidence': 0.96},
            },
            '王蔼': {
                'rus': 'Ван Эй', 'note': 'wrong', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 99, 'confidence': 1.0},
            },
        },
    }
    rows, stats = promote_session_ledger_to_project_glossary(existing, ledger, new_terms_limit=1)
    by_source = {row['original']: row for row in rows}
    assert by_source['王蔼']['rus'] == 'Ван Ай'
    assert by_source['荣山']['rus'] == 'Жуншань'
    assert '罗天大醮' not in by_source
    assert by_source['荣山']['authority'] == 'required'
    assert by_source['荣山']['scope'] == 'project'
    assert by_source['荣山']['provenance']['promoted_from'] == 'session_canonical'
    assert stats == {
        'promoted': 1,
        'skipped_existing': 1,
        'skipped_invalid': 0,
        'withheld_session': 0,
        'truncated': 1,
        'total': 2,
    }


def test_engine_reapplies_session_ledger_after_project_registry_refresh(tmp_path):
    import pytest
    pytest.importorskip('PyQt6')
    from full_cycle_app.translation.gemini.core.engine.session import SessionOperations

    class SettingsManager:
        @staticmethod
        def build_effective_glossary_context(_folder, _local):
            return ({
                '张楚岚': {'original': '张楚岚', 'rus': 'Чжан Чулань', 'authority': 'required', 'scope': 'project'},
                '荣山': {'original': '荣山', 'rus': 'Роншань', 'authority': 'advisory', 'scope': 'global'},
            }, [])

    class ProjectManager:
        project_folder = str(tmp_path)

        @staticmethod
        def load_project_glossary():
            return [{'original': '张楚岚', 'rus': 'Чжан Чулань'}]

    fake = SimpleNamespace(settings_manager=SettingsManager(), project_manager=ProjectManager())
    settings = {
        'output_folder': str(tmp_path),
        'semantic_session_ledger': {
            'bindings': {
                '荣山': {'original': '荣山', 'rus': 'Жуншань', 'authority': 'session_canonical', 'scope': 'session'},
            }
        },
    }
    SessionOperations._apply_effective_project_glossary(fake, settings, 'epub')
    assert settings['full_glossary_data']['张楚岚']['rus'] == 'Чжан Чулань'
    assert settings['full_glossary_data']['荣山']['rus'] == 'Жуншань'
    assert settings['full_glossary_data']['荣山']['authority'] == 'session_canonical'


def test_project_manager_persists_and_invalidates_semantic_session_ledger(tmp_path):
    from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager

    manager = TranslationProjectManager(str(tmp_path))
    ledger = {'schema_version': 1, 'ledger_fingerprint': 'abc', 'bindings': {'荣山': {'rus': 'Жуншань'}}}
    manager.save_semantic_session_ledger(ledger)
    assert manager.load_semantic_session_ledger()['bindings']['荣山']['rus'] == 'Жуншань'
    result = manager.invalidate_chapter_order_artifacts()
    assert result['files_removed'] >= 1
    assert manager.load_semantic_session_ledger() == {}


def test_diagnostics_counts_glossary_role_separately_from_translation(tmp_path):
    from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics

    diagnostics = RunDiagnostics('glossary-role-test', {
        'diagnostics_folder': str(tmp_path),
        'diagnostics_level': 'normal',
    })
    worker = SimpleNamespace(
        api_provider_name='gemini',
        model_id='gemini-test',
        worker_id='w1',
        api_key='secret-key-1234',
        prompt_builder=SimpleNamespace(system_instruction='', last_compiled_translation_context=None),
    )
    call_id = diagnostics.start_api_call(
        worker,
        'prompt',
        'Глоссарий для пакета [DISCOVERY]',
        allow_incomplete=False,
        use_stream=True,
        debug=False,
        max_output_tokens=None,
        request_role='glossary',
    )
    diagnostics.record_http_status(200, call_id)
    diagnostics.record_provider_response(
        '{}',
        usage={'promptTokenCount': 10, 'candidatesTokenCount': 5, 'totalTokenCount': 15},
        call_id=call_id,
    )
    diagnostics.finish_api_success(call_id, '{}')
    summary = diagnostics.summary_snapshot()
    assert summary['requests_by_type'] == {'glossary': 1}
    assert summary['tokens_by_type']['glossary']['total'] == 15


def test_rpd_preflight_counts_legacy_glossary_provider_request():
    from full_cycle_app.translation.gemini.core.engine.planning import PlanningOperations

    planner = PlanningOperations.__new__(PlanningOperations)
    planner._rpd_plan_cache = {}
    total, errors, costs = planner._estimate_translation_request_plan([
        ('task-1', ('glossary_batch_task', 'source.epub', ('chapter_000001.xhtml',), {'phase': 'discovery'})),
    ])
    assert total == 1
    assert errors == []
    assert costs == {'task-1': 1}


def test_one_evidence_generic_concept_stays_session_but_named_group_and_material_can_promote():
    ledger = {
        'ledger_fingerprint': 'ledger-policy',
        'bindings': {
            '吸血鬼': {
                'rus': 'вампир', 'note': 'основная угроза в главе', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 1, 'confidence': 0.75, 'semantic_kind': 'other'},
            },
            '哈鬼族': {
                'rus': 'хагуйцзу', 'note': 'люди-слуги вампиров', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 1, 'confidence': 0.75, 'semantic_kind': 'other'},
            },
            '振金': {
                'rus': 'вибраниум', 'note': 'металл из Ваканды', 'authority': 'session_canonical',
                'provenance': {'evidence_count': 1, 'confidence': 0.75, 'semantic_kind': 'other'},
            },
        },
    }
    rows, stats = promote_session_ledger_to_project_glossary([], ledger, new_terms_limit=20)
    by_source = {row['original']: row for row in rows}
    assert '吸血鬼' not in by_source
    assert by_source['哈鬼族']['enforcement'] == 'strict'
    assert by_source['振金']['enforcement'] == 'lexical_family'
    assert stats['promoted'] == 2
    assert stats['withheld_session'] == 1


def test_translation_context_exposes_enforcement_classes_to_model():
    text = format_translation_context({
        'required': [
            {'s': '兄弟會', 't': 'Братство', 'authority': 'required', 'enforcement': 'strict'},
            {'s': '振金', 't': 'вибраниум', 'authority': 'required', 'enforcement': 'lexical_family'},
            {'s': '吸血鬼', 't': 'вампир', 'authority': 'required', 'enforcement': 'flexible'},
        ],
        'session': [], 'advisory': [], 'chapter_contexts': [], 'context_conflicts': [], 'authority_status': 'READY',
    })
    assert 'strict = use the canonical lexical anchor' in text
    assert 'lexical_family' in text
    assert 'flexible' in text
