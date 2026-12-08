from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


def _build_revision(store: TranslationQualityStore, source_texts: list[str], target_texts: list[str]) -> int:
    # Создаёт one-to-one revision для проверки приоритета формы в связанном target над exact совпадением в соседнем fragment.
    source = '<body>' + ''.join(f'<p>{text}</p>' for text in source_texts) + '</body>'
    target = '<body>' + ''.join(f'<p>{text}</p>' for text in target_texts) + '</body>'
    document_id = store.register_source_document('OPS/term-priority.xhtml', source)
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
        'OPS/term-priority.xhtml', source, target, '_translated.html', document_id=document_id, provenance=provenance,
    )


def test_alignment_term_qc_prefers_connected_candidate_before_wrong_link(tmp_path):
    # Проверяет, что «готэмцами» в правильном fragment становится candidate, даже если exact «Готэм» есть в соседнем target.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['哥谭的人。', '哥谭很好。'], ['Я говорил с готэмцами.', 'Готэм красив.'])
    result = store.build_alignment_term_qc(revision_id, [{'original': '哥谭', 'rus': 'Готэм'}])
    assert result['summary']['wrong_link'] == 0
    assert result['summary']['candidate_form'] == 1
    candidate = next(issue for issue in result['issues'] if issue['kind'] == 'candidate_form')
    assert candidate['candidate_form'].casefold() == 'готэмцами'
    assert candidate['target_fragment_ids'] == ['TFR_0']


def test_alignment_term_qc_keeps_real_wrong_link_when_connected_target_has_no_candidate(tmp_path):
    # Проверяет, что настоящий wrong-link не маскируется, когда в связанном fragment нет ни canonical, ни похожей формы.
    store = TranslationQualityStore(str(tmp_path))
    revision_id = _build_revision(store, ['安东来了。', '天气很好。'], ['Он вошёл.', 'Антон улыбнулся.'])
    result = store.build_alignment_term_qc(revision_id, [{'original': '安东', 'rus': 'Антон'}])
    assert result['summary']['wrong_link'] == 1
    assert result['summary']['candidate_form'] == 0
