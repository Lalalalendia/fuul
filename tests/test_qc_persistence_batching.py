from pathlib import Path
from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


class TracingQualityStore(TranslationQualityStore):
    def __init__(self, project_folder: str):
        # Инициализирует quality store и собирает SQL trace для проверки batch hot path.
        self.statements = []
        super().__init__(project_folder)

    def _connect(self):
        # Открывает production connection и подключает SQL trace к тестовому накопителю.
        conn = super()._connect()
        conn.set_trace_callback(self.statements.append)
        return conn


def _build_revision(store: TranslationQualityStore) -> tuple[int, list[dict]]:
    # Создает revision с несколькими canonical source units для persistence tests.
    source = '<html><body><p>one</p><p>two</p><p>three</p></body></html>'
    document_id = store.register_source_document('OEBPS/chapter.xhtml', source)
    revision_id = store.record_translation(
        'OEBPS/chapter.xhtml', source, '<html><body><p>один</p><p>два</p><p>три</p></body></html>',
        '_translated', document_id=document_id,
    )
    return revision_id, store.list_source_units(document_id)


def _finding(unit_id: str | None, index: int) -> dict:
    # Возвращает детерминированный QC finding с уникальной signature.
    return {
        'source_unit_id': unit_id,
        'code': f'TERM_{index:03d}',
        'severity': 'warning',
        'message': f'Finding {index}',
        'evidence': {'index': index},
    }


def test_add_findings_batches_ownership_dedup_and_insert(tmp_path: Path):
    # Проверяет, что число SELECT в add_findings не растет вместе с количеством findings.
    store = TracingQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store)
    findings = [_finding(units[index % len(units)]['source_unit_id'], index) for index in range(60)]
    store.statements.clear()
    finding_ids = store.add_findings(revision_id, findings)
    selects = [statement for statement in store.statements if statement.lstrip().upper().startswith('SELECT')]
    assert len(finding_ids) == 60, f'Ожидалось 60 finding IDs после batch insert, получено {len(finding_ids)}.'
    assert len(set(finding_ids)) == 60, 'Уникальные findings должны получить отдельные IDs.'
    assert len(selects) == 4, f'Batch hot path должен выполнять 4 SELECT независимо от размера batch, выполнено {len(selects)}: {selects}'
    assert not any('JOIN translation_revisions r' in statement for statement in selects), 'Per-finding ownership JOIN не должен возвращаться в batch hot path.'


def test_add_findings_reuses_existing_and_deduplicates_input_batch(tmp_path: Path):
    # Проверяет сохранение старой dedup-семантики для existing и повторяющихся входных findings.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store)
    duplicate = _finding(units[0]['source_unit_id'], 1)
    existing_id = store.add_findings(revision_id, [duplicate])[0]
    ids = store.add_findings(revision_id, [duplicate, duplicate, _finding(units[1]['source_unit_id'], 2)])
    assert ids[0] == existing_id and ids[1] == existing_id, 'Повторная identical signature должна возвращать ID первого unresolved finding.'
    assert ids[2] != existing_id, 'Новая signature должна получить отдельный finding ID.'
    rows = store.get_unresolved_findings(revision_id)
    assert len(rows) == 2, f'В БД должны остаться только две уникальные unresolved signatures, найдено {len(rows)}.'


def test_add_findings_rejects_foreign_source_unit_before_batch_insert(tmp_path: Path):
    # Проверяет атомарный fail-closed ownership contract без частично записанного batch.
    store = TranslationQualityStore(str(tmp_path))
    revision_id, units = _build_revision(store)
    foreign_source = '<html><body><p>foreign</p></body></html>'
    foreign_document_id = store.register_source_document('OEBPS/foreign.xhtml', foreign_source)
    foreign_unit = store.list_source_units(foreign_document_id)[0]['source_unit_id']
    findings = [_finding(units[0]['source_unit_id'], 1), _finding(foreign_unit, 2)]
    try:
        store.add_findings(revision_id, findings)
    except ValueError as exc:
        assert foreign_unit in str(exc), f'Ownership error должен указывать foreign source unit: {exc}'
    else:
        raise AssertionError('Foreign source unit должен отклонять весь batch.')
    assert store.get_unresolved_findings(revision_id) == [], 'При ownership error batch не должен частично сохраняться.'
