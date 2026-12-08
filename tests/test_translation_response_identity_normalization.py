from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.translation_units import SourceAtom, reconcile_coverage_response, reconcile_multi_job_coverage


def _atoms(job_id: str, count: int) -> list[SourceAtom]:
    # Строит компактный source scope с последовательными atom_id для проверки transport identity normalization.
    return [SourceAtom(job_id, f'{index:06d}', f'源文本 {index}', index) for index in range(count)]


def test_single_job_pack_ignores_provider_job_id_drift() -> None:
    # Доказывает, что single-job response не теряет готовый перевод из-за дрейфа технического job_id модели.
    atoms = _atoms('r000009', 3)
    raw = '\n'.join((
        json.dumps({'job_id': 'r000009', 'segment_id': 's000000', 'covers': ['000000'], 'translation': 'Первый.'}, ensure_ascii=False),
        json.dumps({'job_id': 'r000014', 'segment_id': 's000014', 'covers': ['000001'], 'translation': 'Второй.'}, ensure_ascii=False),
        json.dumps({'job_id': 'r000015', 'segment_id': 's000015', 'covers': ['000002'], 'translation': 'Третий.'}, ensure_ascii=False),
    ))

    coverage = reconcile_multi_job_coverage(raw, {'r000009': atoms})['r000009']

    assert coverage.complete
    assert coverage.missing_atom_ids == []
    assert [segment.translation for segment in coverage.segments] == ['Первый.', 'Второй.', 'Третий.']
    assert {segment.job_id for segment in coverage.segments} == {'r000009'}


def test_single_job_reconciler_owns_job_and_segment_identity() -> None:
    # Не позволяет ошибочным job_id и повторным segment_id модели превращать доказанную coverage в fake missing atoms.
    atoms = _atoms('r000052', 3)
    raw = '\n'.join((
        json.dumps({'job_id': 'wrong-a', 'segment_id': 'same', 'covers': ['000000'], 'translation': 'Один.'}, ensure_ascii=False),
        json.dumps({'job_id': 'wrong-b', 'segment_id': 'same', 'covers': ['000001'], 'translation': 'Два.'}, ensure_ascii=False),
        json.dumps({'job_id': None, 'segment_id': 'same', 'covers': ['000002'], 'translation': 'Три.'}, ensure_ascii=False),
    ))

    coverage = reconcile_coverage_response(raw, atoms, default_job_id='r000052')

    assert coverage.complete
    assert coverage.missing_atom_ids == []
    assert [segment.job_id for segment in coverage.segments] == ['r000052', 'r000052', 'r000052']
    assert [segment.segment_id for segment in coverage.segments] == ['s000000', 's000001', 's000002']
    assert not any(item.get('reason') in {'unknown_job_id', 'duplicate_segment_id'} for item in coverage.invalid_segments)


def test_multi_job_pack_still_rejects_unknown_provider_job_id() -> None:
    # Сохраняет fail-closed routing для настоящего multi-job pack, где job_id нужен для разделения sibling scopes.
    atoms_by_job = {'r000001': _atoms('r000001', 1), 'r000002': _atoms('r000002', 1)}
    raw = json.dumps({'job_id': 'r999999', 'segment_id': 's000000', 'covers': ['000000'], 'translation': 'Чужой.'}, ensure_ascii=False)

    coverages = reconcile_multi_job_coverage(raw, atoms_by_job)

    assert coverages['r000001'].missing_atom_ids == ['000000']
    assert coverages['r000002'].missing_atom_ids == ['000000']
    assert coverages['r000001'].segments == []
    assert coverages['r000002'].segments == []
    assert coverages['r000001'].invalid_segments[-1] == {'reason': 'unknown_or_missing_job_id', 'job_id': 'r999999'}
    assert coverages['r000002'].invalid_segments[-1] == {'reason': 'unknown_or_missing_job_id', 'job_id': 'r999999'}


def test_reconcile_accepts_punctuation_target_for_punctuation_source() -> None:
    # A punctuation-only source atom is already meaningful as structure and may remain punctuation in Russian.
    atoms = [SourceAtom("j0", "000001", "……", 0)]
    raw = json.dumps({"job_id": "wrong", "segment_id": "anything", "covers": ["000001"], "translation": "…"}, ensure_ascii=False)
    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")
    assert coverage.missing_atom_ids == []
    assert len(coverage.segments) == 1
    assert coverage.segments[0].translation == "…"


def test_reconcile_salvages_adjacent_json_objects_without_newline() -> None:
    # Main translation parser must keep both valid objects even if Gemini emits `}{` instead of JSONL newline.
    atoms = _atoms("j0", 2)
    raw = (
        json.dumps({"covers": ["000000"], "translation": "Первый."}, ensure_ascii=False)
        + json.dumps({"covers": ["000001"], "translation": "Второй."}, ensure_ascii=False)
    )
    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")
    assert coverage.missing_atom_ids == []
    assert [segment.translation for segment in coverage.segments] == ["Первый.", "Второй."]



def test_reconcile_salvages_comma_packed_covers_when_every_atom_exists() -> None:
    # Gemini sometimes returns ["000000,000001"] instead of ["000000", "000001"]; this is formatting drift, not missing translation.
    atoms = _atoms("j0", 3)
    raw = json.dumps(
        {"covers": ["000000,000001", "000002"], "translation": "Один цельный переведённый фрагмент."},
        ensure_ascii=False,
    )

    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")

    assert coverage.complete
    assert coverage.missing_atom_ids == []
    assert len(coverage.segments) == 1
    assert coverage.segments[0].covers == ("000000", "000001", "000002")
    assert not any(item.get("reason") == "unknown_atom_id" for item in coverage.invalid_segments)


def test_reconcile_salvages_comma_packed_covers_when_covers_is_string() -> None:
    # Тот же безопасный salvage работает, если provider нарушил контракт ещё сильнее и вернул covers строкой.
    atoms = _atoms("j0", 2)
    raw = json.dumps({"covers": "000000, 000001", "translation": "Готовый перевод."}, ensure_ascii=False)

    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")

    assert coverage.complete
    assert coverage.segments[0].covers == ("000000", "000001")


def test_reconcile_does_not_guess_comma_packed_covers_with_unknown_atom() -> None:
    # Fail-closed: если comma-packed значение содержит хотя бы один неизвестный ID, parser не разрезает его частично.
    atoms = _atoms("j0", 2)
    raw = json.dumps({"covers": ["000000,999999"], "translation": "Нельзя принимать вслепую."}, ensure_ascii=False)

    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")

    assert coverage.segments == []
    assert coverage.missing_atom_ids == ["000000", "000001"]
    assert any(item.get("reason") == "unknown_atom_id" for item in coverage.invalid_segments)


def test_reconcile_keeps_contiguity_guard_after_comma_cover_salvage() -> None:
    # Даже однозначно распарсенные известные ID всё ещё обязаны быть contiguous; transport salvage не ослабляет coverage invariants.
    atoms = _atoms("j0", 3)
    raw = json.dumps({"covers": ["000000,000002"], "translation": "Нельзя перескакивать атом."}, ensure_ascii=False)

    coverage = reconcile_coverage_response(raw, atoms, default_job_id="j0")

    assert coverage.segments == []
    assert coverage.missing_atom_ids == ["000000", "000001", "000002"]
    assert any(item.get("reason") == "non_contiguous_coverage" for item in coverage.invalid_segments)
