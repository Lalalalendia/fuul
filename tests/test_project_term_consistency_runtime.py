from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


def _build_revision(store: TranslationQualityStore, source_texts: list[str], target_texts: list[str]) -> int:
    # Создаёт one-to-one revision для book-wide terminology consistency regression scenarios.
    source = '<body>' + ''.join(f'<p>{text}</p>' for text in source_texts) + '</body>'
    target = '<body>' + ''.join(f'<p>{text}</p>' for text in target_texts) + '</body>'
    document_id = store.register_source_document('OPS/project-term-consistency.xhtml', source)
    units = [unit for unit in store.list_source_units(document_id) if unit['translation_order'] is not None]
    provenance = [
        {
            'source_unit_id': unit['source_unit_id'], 'target_slot_id': f'TGT_{index}',
            'target_fragment_id': f'TFR_{index}', 'source_text': unit['source_text'],
            'translated_text': target_texts[index], 'alignment_kind': 'EXACT', 'origin': 'translation',
            'part_index': 0, 'part_count': 1,
        }
        for index, unit in enumerate(units)
    ]
    return store.record_translation_with_provenance(
        'OPS/project-term-consistency.xhtml', source, target, '_translated.html',
        document_id=document_id, provenance=provenance,
    )


def _term(result: dict, source_term: str) -> dict:
    # Возвращает exact term row из book-wide consistency результата.
    return next(item for item in result['terms'] if item['source_term'] == source_term)


def test_project_consistency_accepts_real_russian_inflection(tmp_path):
    # Проверяет, что book-wide audit принимает «Древа Мира» как форму canonical «Древо Мира».
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['世界樹。'], ['У корней Древа Мира.'])
    glossary = [{'original': '世界樹', 'rus': 'Древо Мира', 'note': 'Система; Концепт; Грамматика: Ср. род'}]
    result = store.build_project_term_consistency([revision_id], glossary)
    term = _term(result, '世界樹')
    assert term['status'] == 'clean'
    assert term['matched_occurrences'] == 1
    assert term['missing_occurrences'] == 0
    assert term['used_forms'] == [{'form': 'Древа Мира', 'count': 1}]
    assert result['summary']['consistency_pct'] == 100.0


def test_project_consistency_treats_repeated_character_as_coreference(tmp_path):
    # Проверяет, что повторное имя персонажа может стать местоимением без ложного terminology conflict.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['羅蘭 вошёл。', '羅蘭 ответил。'], ['Роланд вошёл.', 'Он ответил.'])
    glossary = [{'original': '羅蘭', 'rus': 'Роланд', 'note': 'Персонаж; Мужчина; Роланд (Муж.род; Скл.)'}]
    result = store.build_project_term_consistency([revision_id], glossary)
    term = _term(result, '羅蘭')
    assert term['status'] == 'clean'
    assert term['matched_occurrences'] == 1
    assert term['coreference_occurrences'] == 1
    assert term['issue_count'] == 0
    assert result['summary']['coreference_occurrences'] == 1
    assert result['summary']['consistency_pct'] == 100.0
    assert {row['status'] for row in term['evidence']} == {'matched', 'coreference'}


def test_project_consistency_flags_other_character_canonical_as_substitution(tmp_path):
    # Проверяет, что «Старик Ланселот → Коул Ланселот» становится отдельным hard entity conflict.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['老蘭斯洛 сказал。'], ['Коул Ланселот сказал.'])
    glossary = [
        {'original': '老蘭斯洛', 'rus': 'Старик Ланселот', 'note': 'Персонаж; Мужчина; Старик Ланселот (Скл.)'},
        {'original': '考爾·蘭斯洛', 'rus': 'Коул Ланселот', 'note': 'Персонаж; Мужчина; Коул Ланселот (Скл.)'},
    ]
    result = store.build_project_term_consistency([revision_id], glossary)
    term = _term(result, '老蘭斯洛')
    assert term['status'] == 'conflict'
    assert term['entity_substitution_occurrences'] == 1
    assert term['evidence'][0]['status'] == 'entity_substitution'
    assert term['evidence'][0]['candidate_form'] == 'Коул Ланселот'
    assert result['summary']['entity_substitution_occurrences'] == 1


def test_project_consistency_does_not_flag_valid_target_name_coreference_as_unexpected(tmp_path):
    # Проверяет, что явное имя в target вместо source-местоимения не считается лишним, если entity есть в этой главе.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['羅蘭 вошёл。', '他 ответил。'], ['Роланд вошёл.', 'Роланд ответил.'])
    glossary = [{'original': '羅蘭', 'rus': 'Роланд', 'note': 'Персонаж; Мужчина; Роланд (Муж.род; Скл.)'}]
    result = store.build_project_term_consistency([revision_id], glossary)
    term = _term(result, '羅蘭')
    assert term['unexpected_occurrences'] == 0
    assert term['status'] == 'clean'


def test_project_consistency_uses_longest_source_glossary_match(tmp_path):
    # Проверяет, что составной local term подавляет вложенный короткий source term в book-wide audit.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['灰燼教團 прибыл。'], ['Пепельный Орден прибыл.'])
    glossary = [
        {'original': '教團', 'rus': 'Культ', 'note': 'Организация'},
        {'original': '灰燼教團', 'rus': 'Пепельный Орден', 'note': 'Организация; Грамматика: Муж.род'},
    ]
    result = store.build_project_term_consistency([revision_id], glossary)
    assert _term(result, '灰燼教團')['status'] == 'clean'
    assert _term(result, '灰燼教團')['total_occurrences'] == 1
    assert _term(result, '教團')['status'] == 'unused'
    assert _term(result, '教團')['total_occurrences'] == 0


def test_project_consistency_counts_repeated_exact_occurrences_from_match_spans(tmp_path):
    # Regression: the optimized book scan must preserve repeated occurrence/form counts without rescanning regexes.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['世界樹 世界樹。'], ['Древо Мира, Древо Мира.'])
    glossary = [{'original': '世界樹', 'rus': 'Древо Мира', 'note': 'Концепт'}]
    result = store.build_project_term_consistency([revision_id], glossary)
    term = _term(result, '世界樹')
    assert term['total_occurrences'] == 2
    assert term['matched_occurrences'] == 2
    assert term['used_forms'] == [{'form': 'Древо Мира', 'count': 2}]


def test_project_consistency_checks_chapter_wide_entity_presence_lazily(tmp_path, monkeypatch):
    # Hundreds of unused characters must not each rescan the entire translated chapter for coreference presence.
    from full_cycle_app.translation.gemini.utils import translation_gates

    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(
        store,
        ['羅蘭 вошёл。', '羅蘭 ответил。'],
        ['Роланд вошёл.', 'Он ответил.'],
    )
    glossary = [
        {'original': '羅蘭', 'rus': 'Роланд', 'note': 'Персонаж; Мужчина'},
        *[
            {'original': f'未使用角色{index}', 'rus': f'Неиспользованный Персонаж {index}', 'note': 'Персонаж; Мужчина'}
            for index in range(200)
        ],
    ]
    original = translation_gates._find_canonical_target_surface
    calls = []

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(translation_gates, '_find_canonical_target_surface', counted)
    result = store.build_project_term_consistency([revision_id], glossary)
    assert _term(result, '羅蘭')['coreference_occurrences'] == 1
    assert len(calls) == 1
