from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


def _build_revision(store: TranslationQualityStore, source_texts: list[str], target_texts: list[str]) -> tuple[int, list[dict]]:
    # Создаёт revision с one-to-one machine edges для alignment-aware term-QC сценариев.
    source = '<body>' + ''.join(f'<p>{text}</p>' for text in source_texts) + '</body>'
    target = '<body>' + ''.join(f'<p>{text}</p>' for text in target_texts) + '</body>'
    document_id = store.register_source_document('OPS/term-qc.xhtml', source)
    units = [unit for unit in store.list_source_units(document_id) if unit['translation_order'] is not None]
    provenance = [
        {
            'source_unit_id': unit['source_unit_id'],
            'target_slot_id': f'TGT_{index}',
            'target_fragment_id': f'TFR_{index}',
            'source_text': unit['source_text'],
            'translated_text': target_texts[index],
            'alignment_kind': 'EXACT',
            'origin': 'translation',
            'part_index': 0,
            'part_count': 1,
        }
        for index, unit in enumerate(units)
    ]
    revision_id = store.record_translation_with_provenance(
        'OPS/term-qc.xhtml', source, target, '_translated.html', document_id=document_id, provenance=provenance,
    )
    return revision_id, units


def test_alignment_term_qc_learns_inflected_target_form_without_changing_glossary(tmp_path):
    # Проверяет candidate Антона -> accept memory -> clean QC при неизменном canonical glossary Антон.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, _ = _build_revision(store, ['安东来了。'], ['Я увидел Антона.'])
    glossary = [{'original': '安东', 'rus': 'Антон'}]
    before = store.build_alignment_term_qc(revision_id, glossary)
    assert before['summary'] == {
        'total': 1, 'candidate_form': 1, 'missing_term': 0, 'wrong_link': 0, 'unexpected_term': 0,
    }
    issue = before['issues'][0]
    assert issue['kind'] == 'candidate_form'
    assert issue['candidate_form'] == 'Антона'
    store.set_project_term_form_decision('安东', 'Антон', issue['candidate_form'], accepted=True)
    after = store.build_alignment_term_qc(revision_id, glossary)
    assert after['summary']['total'] == 0
    assert glossary == [{'original': '安东', 'rus': 'Антон'}]
    assert store.get_project_term_forms('安东', 'Антон')['accepted'] == ['Антона']


def test_alignment_term_qc_accepts_declension_when_glossary_explicitly_marks_grammar(tmp_path):
    # Проверяет, что обычное склонение project term не требует ручного learned-form решения при явной grammar note.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, _ = _build_revision(store, ['世界樹。'], ['У корней Древа Мира.'])
    glossary = [{'original': '世界樹', 'rus': 'Древо Мира', 'note': 'Система; Концепт; Грамматика: Ср. род'}]
    result = store.build_alignment_term_qc(revision_id, glossary)
    assert result['summary']['total'] == 0


def test_alignment_term_qc_rejected_candidate_is_not_suggested_again(tmp_path):
    # Проверяет, что rejected project-memory форма больше не всплывает candidate и остаётся обычным missing finding.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, _ = _build_revision(store, ['安东来了。'], ['Я увидел Антона.'])
    glossary = [{'original': '安东', 'rus': 'Антон'}]
    store.set_project_term_form_decision('安东', 'Антон', 'Антона', accepted=False)
    result = store.build_alignment_term_qc(revision_id, glossary)
    assert [issue['kind'] for issue in result['issues']] == ['missing_term']


def test_alignment_term_qc_flags_canonical_form_in_wrong_target_fragment(tmp_path):
    # Проверяет wrong-link: canonical target найден в другом fragment, а не в effective target source-unit.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store, ['安东来了。', '天气很好。'], ['Он вошёл.', 'Антон улыбнулся.'])
    glossary = [{'original': '安东', 'rus': 'Антон'}]
    result = store.build_alignment_term_qc(revision_id, glossary)
    wrong = [issue for issue in result['issues'] if issue['kind'] == 'wrong_link']
    assert len(wrong) == 1
    assert wrong[0]['source_unit_ids'] == [units[0]['source_unit_id']]
    assert wrong[0]['target_fragment_ids'] == ['TFR_1']
    assert result['summary']['unexpected_term'] == 0


def test_alignment_term_qc_flags_unexpected_target_term_without_source_evidence(tmp_path):
    # Проверяет обратный QC: canonical target есть, но ни один связанный source unit не содержит исходный glossary term.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store, ['天气很好。'], ['Антон улыбнулся.'])
    result = store.build_alignment_term_qc(revision_id, [{'original': '安东', 'rus': 'Антон'}])
    issue = result['issues'][0]
    assert issue['kind'] == 'unexpected_term'
    assert issue['source_unit_ids'] == [units[0]['source_unit_id']]
    assert issue['target_fragment_ids'] == ['TFR_0']


def test_alignment_term_qc_reacts_to_effective_user_alignment_overlay(tmp_path):
    # Проверяет, что term-QC использует effective graph и сразу учитывает ручную add-связь без мутации machine provenance.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store, ['安东来了。', '天气很好。'], ['Он вошёл.', 'Антон улыбнулся.'])
    glossary = [{'original': '安东', 'rus': 'Антон'}]
    assert store.build_alignment_term_qc(revision_id, glossary)['summary']['wrong_link'] == 1
    before_provenance = store.list_translation_provenance(revision_id)
    store.set_alignment_review_edge(revision_id, units[0]['source_unit_id'], 'TFR_1', connected=True)
    after = store.build_alignment_term_qc(revision_id, glossary)
    assert after['summary']['total'] == 0
    assert store.list_translation_provenance(revision_id) == before_provenance
