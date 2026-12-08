from types import SimpleNamespace

from full_cycle_app.translation.gemini.core.worker_helpers.task_factory import get_task_processor_class
from full_cycle_app.translation.gemini.core.worker_helpers.taskers.chapter_context_processor import ChapterContextProcessor
from full_cycle_app.translation.gemini.utils.chapter_context import (
    build_chapter_context_prompt,
    context_conflict_fingerprint,
    context_is_current,
    detect_glossary_context_conflicts,
    glossary_fingerprint,
    make_snapshot,
    validate_context_response,
)
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.gemini.utils.translation_context import compile_translation_context, format_translation_context


def _snapshot(path='OEBPS/chapters/chapter_000001.xhtml'):
    return make_snapshot(
        chapter_path=path,
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        context={
            'summary': 'Герой прибывает в город.',
            'pov': 'Ли Мин',
            'tone_and_register': 'сдержанный',
            'setting': ['город'],
            'active_entities': [{'source_name': '李明', 'role': 'герой'}],
            'relationships': [],
            'important_events': ['прибытие'],
            'continuity_in': [],
            'continuity_out': ['герой остаётся в городе'],
            'ambiguous_references': [],
            'reveal_constraints': [],
        },
    )


def test_glossary_fingerprint_is_order_stable():
    left = {'甲': {'rus': 'А', 'note': 'x'}, '乙': {'rus': 'Б', 'note': 'y'}}
    right = {'乙': {'note': 'y', 'rus': 'Б'}, '甲': {'note': 'x', 'rus': 'А'}}
    assert glossary_fingerprint(left) == glossary_fingerprint(right)


def test_snapshot_currentness_depends_on_source_glossary_and_versions():
    snapshot = _snapshot()
    assert context_is_current(snapshot, source_hash='source-v1', glossary_hash='glossary-v1')
    assert not context_is_current(snapshot, source_hash='source-v2', glossary_hash='glossary-v1')
    assert not context_is_current(snapshot, source_hash='source-v1', glossary_hash='glossary-v2')


def test_context_fingerprint_rejects_tampered_snapshot():
    snapshot = _snapshot()
    snapshot['summary'] = 'Подменённый контекст.'
    assert not context_is_current(snapshot, source_hash='source-v1', glossary_hash='glossary-v1')


def test_project_manager_persists_context_by_exact_chapter_path(tmp_path):
    manager = TranslationProjectManager(str(tmp_path))
    snapshot = _snapshot()
    manager.save_chapter_context(snapshot['chapter_path'], snapshot)
    loaded = manager.load_chapter_context(snapshot['chapter_path'])
    assert loaded == snapshot
    assert manager.load_chapter_context('OEBPS/chapters/chapter_999999.xhtml') is None


def test_translation_context_renders_chapter_context_without_glossary():
    snapshot = _snapshot()
    context = SimpleNamespace(
        global_glossary={},
        glossary_authority={'status': 'EMPTY_EXPECTED'},
        chapter_context_enabled=True,
        chapter_context_data={snapshot['chapter_path']: snapshot},
        _prepared_glossary_revision=1,
    )
    compiled = compile_translation_context(context, '<body><p>李明来到城市。</p></body>', [snapshot['chapter_path']])
    rendered = format_translation_context(compiled)
    assert 'SOURCE-DERIVED CHAPTER CONTEXT' in rendered
    assert 'Герой прибывает в город.' in rendered
    assert 'Never add a fact merely because it appears here' in rendered


def test_task_factory_routes_chapter_context_to_dedicated_processor():
    assert get_task_processor_class('chapter_context_task') is ChapterContextProcessor


def test_context_batching_keeps_adjacent_chapters_and_does_not_split_oversized_chapter():
    from full_cycle_app.translation.gemini.utils.chapter_context import batch_chapter_paths_by_size

    batches = batch_chapter_paths_by_size(
        ['ch1.xhtml', 'ch2.xhtml', 'ch3.xhtml', 'ch4.xhtml'],
        {'ch1.xhtml': 4000, 'ch2.xhtml': 4000, 'ch3.xhtml': 14000, 'ch4.xhtml': 4000},
        10000,
    )
    assert batches == [('ch1.xhtml', 'ch2.xhtml'), ('ch3.xhtml',), ('ch4.xhtml',)]


def test_usage_estimate_counts_context_prepass_only_when_enabled():
    from full_cycle_app.translation.usage import estimate_translation_usage_from_average

    baseline = estimate_translation_usage_from_average(6000, chapter_count=10, options={'task_size_limit': 30000})
    with_context = estimate_translation_usage_from_average(
        6000,
        chapter_count=10,
        options={'task_size_limit': 30000, 'chapter_context_enabled': True},
    )
    assert baseline['context_prepass_requests'] == 0
    assert with_context['context_prepass_requests'] == 2
    assert with_context['planned_requests'] == baseline['planned_requests'] + 2


def test_context_processor_persists_valid_batch_and_reuses_cache(tmp_path):
    import asyncio
    import json
    import zipfile
    from types import SimpleNamespace

    epub_path = tmp_path / 'source.epub'
    chapters = ('OEBPS/chapters/ch1.xhtml', 'OEBPS/chapters/ch2.xhtml')
    with zipfile.ZipFile(epub_path, 'w') as archive:
        archive.writestr(chapters[0], '<html><body><p>李明进入城市。</p></body></html>')
        archive.writestr(chapters[1], '<html><body><p>王雪看见了李明。</p></body></html>')

    empty_context = {
        'summary': 'Краткое событие.',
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

    class API:
        calls = 0

        async def execute_api_call(self, *args, **kwargs):
            self.calls += 1
            return json.dumps({'c0': empty_context, 'c1': empty_context}, ensure_ascii=False)

    manager = TranslationProjectManager(str(tmp_path / 'project'))
    api = API()
    worker = SimpleNamespace(
        project_manager=manager,
        full_glossary_data={},
        prompt_builder=SimpleNamespace(_build_batch_translation_context=lambda *args, **kwargs: ''),
        api_handler_instance=api,
        _post_event=lambda *args, **kwargs: None,
    )
    processor = ChapterContextProcessor(worker)
    task = (1, ('chapter_context_task', str(epub_path), chapters, {'phase': 'extract'}))
    result = asyncio.run(processor.execute(task, use_stream=False))
    assert result[1] is True
    assert api.calls == 1
    assert all(manager.load_chapter_context(path) for path in chapters)

    cached_result = asyncio.run(processor.execute(task, use_stream=False))
    assert cached_result[1] is True
    assert api.calls == 1


def _model_context_payload(summary='Краткое событие.'):
    return {
        'summary': summary,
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


def _response_documents():
    return [
        {'id': 'c0', 'chapter_path': 'OEBPS/chapters/ch1.xhtml', 'source_hash': 'h1'},
        {'id': 'c1', 'chapter_path': 'OEBPS/chapters/ch2.xhtml', 'source_hash': 'h2'},
    ]


def test_context_response_accepts_common_wrapper_map_without_positional_guessing():
    payload = {'chapter_contexts': {'c0': _model_context_payload('A'), 'c1': _model_context_payload('B')}}
    valid, invalid = validate_context_response(payload, _response_documents())
    assert invalid == []
    assert [row['id'] for row in valid] == ['c0', 'c1']
    assert [row['context']['summary'] for row in valid] == ['A', 'B']


def test_context_response_accepts_array_only_with_explicit_ids_or_exact_paths():
    payload = {
        'contexts': [
            {'id': 'c0', **_model_context_payload('A')},
            {'chapter_path': 'OEBPS/chapters/ch2.xhtml', 'context': _model_context_payload('B')},
        ]
    }
    valid, invalid = validate_context_response(payload, _response_documents())
    assert invalid == []
    assert [row['context']['summary'] for row in valid] == ['A', 'B']


def test_context_response_rejects_unidentified_positional_array():
    payload = {'contexts': [_model_context_payload('A'), _model_context_payload('B')]}
    valid, invalid = validate_context_response(payload, _response_documents())
    assert valid == []
    assert invalid == ['c0', 'c1']


def test_context_response_accepts_nested_context_under_direct_request_id():
    payload = {'c0': {'context': _model_context_payload('A')}, 'c1': {'chapter_context': _model_context_payload('B')}}
    valid, invalid = validate_context_response(payload, _response_documents())
    assert invalid == []
    assert [row['context']['summary'] for row in valid] == ['A', 'B']


def test_context_prompt_forbids_wrapper_and_requires_root_request_ids():
    prompt = build_chapter_context_prompt([
        {'id': 'c0', 'chapter_path': 'OEBPS/chapters/ch1.xhtml', 'text': '原文'},
    ])
    assert 'ROOT keys must be the exact request ids' in prompt
    assert 'Do NOT wrap them in chapter_contexts' in prompt


def test_context_response_normalizes_singleton_list_fields_without_losing_data():
    scalar_context = _model_context_payload('A')
    scalar_context['setting'] = 'ночной город'
    scalar_context['active_entities'] = {'source_name': '李明', 'role': 'герой'}
    scalar_context['important_events'] = 'прибытие'
    valid, invalid = validate_context_response({'c0': scalar_context}, [_response_documents()[0]])
    assert invalid == []
    context = valid[0]['context']
    assert context['setting'] == ['ночной город']
    assert context['active_entities'] == [{'source_name': '李明', 'role': 'герой'}]
    assert context['important_events'] == ['прибытие']


def test_context_conflict_detector_aggregates_gender_mismatch_for_entity_and_aliases():
    context = _model_context_payload('A')
    context['active_entities'] = [{
        'source_name': '雲楚',
        'aliases': ['【一】', '一'],
        'role': 'игрок',
        'gender_or_grammar': 'Женщина (в тексте упоминается как 她)',
        'state': '',
    }]
    glossary = {
        '雲楚': {'rus': 'Юнь Чу', 'note': 'Персонаж; Мужчина', 'authority': 'required'},
        '【一】': {'rus': 'Один', 'note': 'Псевдоним; Мужчина', 'authority': 'required'},
        '一': {'rus': 'Единица', 'note': 'Псевдоним; Мужчина', 'authority': 'required'},
    }
    conflicts = detect_glossary_context_conflicts(
        context,
        glossary,
        chapter_path='OEBPS/chapters/ch127.xhtml',
    )
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict['type'] == 'gender_mismatch'
    assert conflict['context_value'] == 'female'
    assert conflict['severity'] == 'high'
    assert {item['source_term'] for item in conflict['glossary_evidence']} == {'雲楚', '【一】', '一'}


def test_context_conflict_detector_does_not_treat_non_entity_grammatical_gender_as_identity():
    context = _model_context_payload('A')
    context['active_entities'] = [{
        'source_name': '接引大陣',
        'aliases': [],
        'role': 'формация',
        'gender_or_grammar': 'Мужчина',
        'state': '',
    }]
    glossary = {
        '接引大陣': {'rus': 'Великая Формация Призыва', 'note': 'Локация; Жен.род', 'authority': 'required'},
    }
    assert detect_glossary_context_conflicts(context, glossary) == []


def test_project_manager_persists_conflicts_without_mutating_context_or_glossary(tmp_path):
    manager = TranslationProjectManager(str(tmp_path))
    snapshot = _snapshot()
    conflict = {
        'type': 'gender_mismatch',
        'field': 'gender_or_grammar',
        'entity_source_name': '李明',
        'context_value': 'female',
        'glossary_evidence': [{'source_term': '李明', 'glossary_value': 'male'}],
    }
    manager.save_chapter_context(snapshot['chapter_path'], snapshot)
    manager.save_chapter_context_conflicts(
        snapshot['chapter_path'],
        context_fingerprint=snapshot['context_fingerprint'],
        glossary_fingerprint='g1',
        conflict_fingerprint=context_conflict_fingerprint([conflict]),
        conflicts=[conflict],
    )
    registry = manager.load_chapter_context_conflicts()
    row = registry['chapters'][snapshot['chapter_path']]
    assert row['conflict_count'] == 1
    assert row['conflicts'][0]['entity_source_name'] == '李明'
    assert manager.load_chapter_context(snapshot['chapter_path']) == snapshot


def test_translation_context_marks_unresolved_gender_conflict_and_keeps_lexical_binding():
    path = 'OEBPS/chapters/ch127.xhtml'
    snapshot = make_snapshot(
        chapter_path=path,
        source_hash='s1',
        glossary_hash='g1',
        context={
            **_model_context_payload('Юнь Чу появляется на поле боя.'),
            'active_entities': [{
                'source_name': '雲楚',
                'aliases': ['一'],
                'role': 'игрок',
                'gender_or_grammar': 'Женщина (她)',
                'state': '',
            }],
        },
    )
    context = SimpleNamespace(
        global_glossary={
            '雲楚': {'rus': 'Юнь Чу', 'note': 'Персонаж; Мужчина', 'authority': 'required'},
            '一': {'rus': 'Единица', 'note': 'Псевдоним; Мужчина', 'authority': 'required'},
        },
        glossary_authority={'status': 'READY', 'entry_count': 2},
        chapter_context_enabled=True,
        chapter_context_data={path: snapshot},
        _prepared_glossary_revision=1,
    )
    compiled = compile_translation_context(context, '<body><p>雲楚 подняла руку. 一 смотрела вперёд.</p></body>', [path])
    assert len(compiled['context_conflicts']) == 1
    required_by_source = {entry['s']: entry for entry in compiled['required']}
    assert required_by_source['雲楚']['t'] == 'Юнь Чу'
    assert required_by_source['雲楚']['conflict_fields'] == ['gender_or_grammar']
    rendered = format_translation_context(compiled)
    assert 'UNRESOLVED GLOSSARY / CHAPTER-CONTEXT CONFLICTS' in rendered
    assert 'do not propagate a conflicted gender/identity note as a fact' in rendered
    assert 'Юнь Чу' in rendered


def test_diagnostics_counts_chapter_context_separately_from_translation(tmp_path):
    from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics

    diagnostics = RunDiagnostics('ctx-role-test', {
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
        'Chapter context: 2 chapter(s)',
        allow_incomplete=False,
        use_stream=True,
        debug=False,
        max_output_tokens=None,
        request_role='chapter_context',
    )
    diagnostics.record_http_status(200, call_id)
    diagnostics.record_provider_response(
        '{}',
        usage={'promptTokenCount': 100, 'candidatesTokenCount': 20, 'totalTokenCount': 120},
        call_id=call_id,
    )
    diagnostics.finish_api_success(call_id, '{}')
    summary = diagnostics.summary_snapshot()
    assert summary['requests_by_type'] == {'chapter_context': 1}
    assert summary['tokens_by_type']['chapter_context']['total'] == 120


def test_context_conflict_detector_accepts_adjectival_gender_labels_from_real_run():
    context = _model_context_payload('A')
    context['active_entities'] = [{
        'source_name': '雲楚',
        'aliases': ['一'],
        'role': 'игрок',
        'gender_or_grammar': 'Женский',
        'state': '',
    }]
    glossary = {
        '雲楚': {'rus': 'Юнь Чу', 'note': 'Персонаж; Мужчина', 'authority': 'required'},
        '一': {'rus': 'Единица', 'note': 'Псевдоним; Мужской', 'authority': 'required'},
    }
    conflicts = detect_glossary_context_conflicts(context, glossary, chapter_path='chapter_000128.xhtml')
    assert len(conflicts) == 1
    assert conflicts[0]['context_value'] == 'female'
    assert {item['glossary_value'] for item in conflicts[0]['glossary_evidence']} == {'male'}


def test_context_prompt_requires_aliases_to_be_exact_source_strings():
    prompt = build_chapter_context_prompt([
        {'id': 'c0', 'chapter_path': 'chapter.xhtml', 'text': '地獄三頭狼'},
    ])
    assert 'source_name and every aliases item MUST be' in prompt
    assert 'Russian translations, parenthetical explanations' in prompt


def test_context_salvage_skips_broken_root_entry_and_keeps_later_valid_entry():
    import json

    good0 = json.dumps(_model_context_payload('A'), ensure_ascii=False)
    good2 = json.dumps(_model_context_payload('C'), ensure_ascii=False)
    broken1 = json.dumps(_model_context_payload('B'), ensure_ascii=False).replace(
        '"active_entities": []',
        '"active_entities": [{"source_name":"地獄三頭狼","aliases":["地獄三頭狼" (Адский трехглавый волк)]}]',
    )
    raw = '{"c0":' + good0 + ',"c1":' + broken1 + ',"c2":' + good2 + '}'
    salvaged = ChapterContextProcessor._salvage_complete_entries(raw)
    assert set(salvaged) == {'c0', 'c2'}
    assert salvaged['c0']['summary'] == 'A'
    assert salvaged['c2']['summary'] == 'C'


def test_context_batching_splits_sparse_cache_misses_by_full_book_order():
    from full_cycle_app.translation.gemini.utils.chapter_context import batch_chapter_paths_by_size

    batches = batch_chapter_paths_by_size(
        ['ch2.xhtml', 'ch4.xhtml'],
        {'ch2.xhtml': 1000, 'ch4.xhtml': 1000},
        10000,
        ordered_paths=['ch1.xhtml', 'ch2.xhtml', 'ch3.xhtml', 'ch4.xhtml'],
    )
    assert batches == [('ch2.xhtml',), ('ch4.xhtml',)]


def test_snapshot_currentness_depends_on_exact_predecessor_revision_and_tail():
    from full_cycle_app.translation.gemini.utils.chapter_context import sha256_text

    predecessor = {
        'chapter_path': 'OEBPS/chapters/chapter_000009.xhtml',
        'source_hash': 'pred-source-v1',
        'translation_tail': 'Он ответил тихо.',
        'translation_tail_hash': sha256_text('Он ответил тихо.'),
    }
    snapshot = make_snapshot(
        chapter_path='OEBPS/chapters/chapter_000010.xhtml',
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        predecessor=predecessor,
        context=_model_context_payload('A'),
    )
    assert context_is_current(
        snapshot,
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        predecessor=predecessor,
    )
    assert not context_is_current(
        snapshot,
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        predecessor={**predecessor, 'source_hash': 'pred-source-v2'},
    )
    changed_tail = 'Он ответил резко.'
    assert not context_is_current(
        snapshot,
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        predecessor={
            **predecessor,
            'translation_tail': changed_tail,
            'translation_tail_hash': sha256_text(changed_tail),
        },
    )


def test_context_prompt_includes_immediate_predecessor_anchor_and_bounded_translation_tail():
    predecessor = {
        'chapter_path': 'OEBPS/chapters/chapter_000009.xhtml',
        'source_hash': 'pred-hash',
        'translation_tail': '— Я вернусь, — сказал он.',
        'translation_tail_hash': 'tail-hash',
    }
    prompt = build_chapter_context_prompt(
        [{
            'id': 'c0',
            'chapter_path': 'OEBPS/chapters/chapter_000010.xhtml',
            'text': '第十章原文',
            'predecessor': predecessor,
        }],
        predecessor_anchor={
            'chapter_path': predecessor['chapter_path'],
            'source': '第九章结尾原文',
            'translation_tail': predecessor['translation_tail'],
        },
    )
    assert 'PREDECESSOR_SOURCE_ANCHOR JSON' in prompt
    assert '第九章结尾原文' in prompt
    assert '— Я вернусь, — сказал он.' in prompt
    assert 'immediate chapter before the first requested document' in prompt


def test_model_facing_context_exposes_only_public_predecessor_continuity_fields():
    from full_cycle_app.translation.gemini.utils.chapter_context import model_facing_context

    snapshot = make_snapshot(
        chapter_path='OEBPS/chapters/chapter_000010.xhtml',
        source_hash='source-v1',
        glossary_hash='glossary-v1',
        predecessor={
            'chapter_path': 'OEBPS/chapters/chapter_000009.xhtml',
            'source_hash': 'secret-upstream-hash',
            'translation_tail_hash': 'secret-tail-hash',
            'translation_tail': 'Последняя реплика предыдущей главы.',
        },
        context=_model_context_payload('A'),
    )
    public = model_facing_context(snapshot)
    assert public['predecessor'] == {
        'chapter_path': 'OEBPS/chapters/chapter_000009.xhtml',
        'translation_tail': 'Последняя реплика предыдущей главы.',
    }
    assert 'source_hash' not in public['predecessor']
    assert 'translation_tail_hash' not in public['predecessor']


def test_context_processor_persists_external_predecessor_dependency_and_anchor(tmp_path):
    import asyncio
    import json
    import zipfile

    epub_path = tmp_path / 'source.epub'
    chapter = 'OEBPS/chapters/chapter_000010.xhtml'
    with zipfile.ZipFile(epub_path, 'w') as archive:
        archive.writestr(chapter, '<html><body><p>第十章原文。</p></body></html>')

    predecessor = {
        'chapter_path': 'OEBPS/chapters/chapter_000009.xhtml',
        'source_hash': 'pred-source-hash',
        'translation_tail_hash': 'pred-tail-hash',
        'translation_tail': '─ Я вернусь завтра.',
    }

    class API:
        calls = 0
        last_prompt = ''

        async def execute_api_call(self, prompt, *args, **kwargs):
            self.calls += 1
            self.last_prompt = prompt
            return json.dumps({'c0': _model_context_payload('A')}, ensure_ascii=False)

    manager = TranslationProjectManager(str(tmp_path / 'project'))
    api = API()
    worker = SimpleNamespace(
        project_manager=manager,
        full_glossary_data={},
        prompt_builder=SimpleNamespace(_build_batch_translation_context=lambda *args, **kwargs: ''),
        api_handler_instance=api,
        _post_event=lambda *args, **kwargs: None,
    )
    processor = ChapterContextProcessor(worker)
    task = (1, (
        'chapter_context_task',
        str(epub_path),
        (chapter,),
        {
            'phase': 'extract',
            'schema_version': 2,
            'predecessors': {chapter: predecessor},
            'predecessor_anchor': {
                'chapter_path': predecessor['chapter_path'],
                'source': '第九章结尾原文。',
                'translation_tail': predecessor['translation_tail'],
            },
        },
    ))
    result = asyncio.run(processor.execute(task, use_stream=False))
    assert result[1] is True
    assert api.calls == 1
    assert '第九章结尾原文。' in api.last_prompt
    assert predecessor['translation_tail'] in api.last_prompt
    snapshot = manager.load_chapter_context(chapter)
    assert snapshot['predecessor'] == predecessor

    cached = asyncio.run(processor.execute(task, use_stream=False))
    assert cached[1] is True
    assert api.calls == 1
