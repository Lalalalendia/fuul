import pytest
from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


def _build_many_to_many_revision(store: TranslationQualityStore) -> tuple[int, list[dict]]:
    # Создает revision с split/shared provenance для проверки review overlay поверх реального graph.
    source = '<body><p>甲</p><p>乙</p></body>'
    target = '<body><p>Альфа и Бета</p></body>'
    document_id = store.register_source_document('OPS/ch.xhtml', source)
    units = [unit for unit in store.list_source_units(document_id) if unit['translation_order'] is not None]
    provenance = [
        {'source_unit_id': units[0]['source_unit_id'], 'target_slot_id': 'TGT_A', 'target_fragment_id': 'TFR_A', 'source_text': units[0]['source_text'], 'translated_text': 'Альфа', 'alignment_kind': 'SPLIT', 'origin': 'translation', 'part_index': 0, 'part_count': 2},
        {'source_unit_id': units[0]['source_unit_id'], 'target_slot_id': 'TGT_SHARED', 'target_fragment_id': 'TFR_SHARED', 'source_text': units[0]['source_text'], 'translated_text': 'и', 'alignment_kind': 'SPLIT', 'origin': 'translation', 'part_index': 1, 'part_count': 2},
        {'source_unit_id': units[1]['source_unit_id'], 'target_slot_id': 'TGT_SHARED', 'target_fragment_id': 'TFR_SHARED', 'source_text': units[1]['source_text'], 'translated_text': 'и', 'alignment_kind': 'MERGED_LEFT', 'origin': 'translation', 'part_index': 0, 'part_count': 2},
        {'source_unit_id': units[1]['source_unit_id'], 'target_slot_id': 'TGT_B', 'target_fragment_id': 'TFR_B', 'source_text': units[1]['source_text'], 'translated_text': 'Бета', 'alignment_kind': 'SPLIT', 'origin': 'translation', 'part_index': 1, 'part_count': 2},
    ]
    revision_id = store.record_translation_with_provenance(
        'OPS/ch.xhtml', source, target, '_translated.html', document_id=document_id, provenance=provenance,
    )
    return revision_id, units


def test_alignment_review_snapshot_reuses_machine_many_to_many_graph(tmp_path):
    # Проверяет, что foundation читает существующий provenance graph без второго alignment engine.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_many_to_many_revision(store)
    snapshot = store.build_alignment_review_snapshot(revision_id)
    assert snapshot['revision']['revision_id'] == revision_id
    assert [item['source_unit_id'] for item in snapshot['source_units']] == [item['source_unit_id'] for item in units]
    assert [item['target_fragment_id'] for item in snapshot['target_fragments']] == ['TFR_A', 'TFR_SHARED', 'TFR_B']
    assert len(snapshot['machine_edges']) == 4
    assert len(snapshot['effective_edges']) == 4
    shared_sources = {
        edge['source_unit_id'] for edge in snapshot['effective_edges'] if edge['target_fragment_id'] == 'TFR_SHARED'
    }
    assert shared_sources == {units[0]['source_unit_id'], units[1]['source_unit_id']}


def test_alignment_review_overlay_changes_effective_graph_not_machine_provenance(tmp_path):
    # Проверяет remove/add overlay без мутации historical translation_alignment_edges.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_many_to_many_revision(store)
    before = store.list_translation_provenance(revision_id)
    store.set_alignment_review_edge(revision_id, units[0]['source_unit_id'], 'TFR_SHARED', connected=False)
    store.set_alignment_review_edge(revision_id, units[0]['source_unit_id'], 'TFR_B', connected=True)
    snapshot = store.build_alignment_review_snapshot(revision_id)
    effective = {(edge['source_unit_id'], edge['target_fragment_id']): edge for edge in snapshot['effective_edges']}
    assert (units[0]['source_unit_id'], 'TFR_SHARED') not in effective
    assert effective[(units[0]['source_unit_id'], 'TFR_B')]['edge_source'] == 'review_add'
    assert {(row['action'], row['target_fragment_id']) for row in snapshot['overrides']} == {
        ('remove', 'TFR_SHARED'), ('add', 'TFR_B'),
    }
    assert store.list_translation_provenance(revision_id) == before


def test_alignment_review_reset_to_machine_state_removes_redundant_override(tmp_path):
    # Проверяет, что возврат к machine decision удаляет overlay вместо накопления лишних rows.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_many_to_many_revision(store)
    source_unit_id = units[0]['source_unit_id']
    store.set_alignment_review_edge(revision_id, source_unit_id, 'TFR_SHARED', connected=False)
    reset_remove = store.set_alignment_review_edge(revision_id, source_unit_id, 'TFR_SHARED', connected=True)
    store.set_alignment_review_edge(revision_id, source_unit_id, 'TFR_B', connected=True)
    reset_add = store.set_alignment_review_edge(revision_id, source_unit_id, 'TFR_B', connected=False)
    assert reset_remove['action'] is None and reset_remove['machine_connected'] is True
    assert reset_add['action'] is None and reset_add['machine_connected'] is False
    assert store.list_alignment_review_overrides(revision_id) == []


def test_alignment_review_rejects_foreign_source_and_unknown_target(tmp_path):
    # Проверяет revision ownership границы для ручных связей.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_many_to_many_revision(store)
    other_source = '<body><p>丙</p></body>'
    other_document_id = store.register_source_document('OPS/other.xhtml', other_source)
    foreign_unit = next(unit for unit in store.list_source_units(other_document_id) if unit['translation_order'] is not None)
    with pytest.raises(ValueError, match='Source unit'):
        store.set_alignment_review_edge(revision_id, foreign_unit['source_unit_id'], 'TFR_A', connected=True)
    with pytest.raises(ValueError, match='Target fragment'):
        store.set_alignment_review_edge(revision_id, units[0]['source_unit_id'], 'TFR_UNKNOWN', connected=True)


def test_project_term_form_memory_accepts_and_rejects_without_changing_glossary(tmp_path):
    # Проверяет project-local learned forms и смену decision для одной normalized формы.
    store = TranslationQualityStore(str(tmp_path))
    accepted = store.set_project_term_form_decision('安东', 'Антон', 'Антона', accepted=True)
    assert accepted['decision'] == 'accepted'
    assert store.get_project_term_forms('安东', 'Антон') == {
        'canonical': 'Антон', 'accepted': ['Антона'], 'rejected': [],
    }
    rejected = store.set_project_term_form_decision(' 安东 ', ' АНТОН ', ' антона ', accepted=False)
    assert rejected['term_form_id'] == accepted['term_form_id']
    assert store.get_project_term_forms('安东', 'Антон') == {
        'canonical': 'Антон', 'accepted': [], 'rejected': ['антона'],
    }


def test_project_term_form_memory_is_scoped_by_canonical_translation(tmp_path):
    # Проверяет, что смена canonical glossary translation не наследует формы старого canonical target.
    store = TranslationQualityStore(str(tmp_path))
    store.set_project_term_form_decision('安东', 'Антон', 'Антона', accepted=True)
    assert store.get_project_term_forms('安东', 'Антоний') == {
        'canonical': 'Антоний', 'accepted': [], 'rejected': [],
    }
    with pytest.raises(ValueError, match='Канонический перевод'):
        store.set_project_term_form_decision('安东', 'Антон', 'антон', accepted=False)


def test_project_term_form_memory_isolated_per_project_database(tmp_path):
    # Проверяет, что learned morphology одного проекта не протекает в другой project quality DB.
    first = TranslationQualityStore(str(tmp_path / 'first'))
    second = TranslationQualityStore(str(tmp_path / 'second'))
    first.set_project_term_form_decision('安东', 'Антон', 'Антону', accepted=True)
    assert first.get_project_term_forms('安东', 'Антон')['accepted'] == ['Антону']
    assert second.get_project_term_forms('安东', 'Антон')['accepted'] == []
