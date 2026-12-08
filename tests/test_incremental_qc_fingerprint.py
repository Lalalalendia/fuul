from full_cycle_app.quality import QcService
from full_cycle_app.quality.fingerprint import (
    attach_qc_fingerprint,
    build_qc_fingerprint,
    glossary_revision,
    qc_is_current,
)


def _chapter(index: int, body: str) -> dict:
    # Создаёт минимальную главу, совместимую с builder-QC.
    return {"id": index, "chapter_no": index, "title": f"Глава {index}", "body": body, "qc_fast": {}}


def test_qc_fingerprint_changes_only_for_relevant_inputs() -> None:
    # Проверяет invalidation по тексту, glossary revision и версии QC.
    rev_a = glossary_revision([{"original": "A", "rus": "А", "note": ""}])
    rev_b = glossary_revision([{"original": "A", "rus": "Б", "note": ""}])
    fp = build_qc_fingerprint("текст", glossary_revision_value=rev_a, qc_version=1)
    qc = attach_qc_fingerprint({"severity": "ok"}, fp)
    assert qc_is_current(qc, fp) is True
    assert qc_is_current(qc, build_qc_fingerprint("другой", glossary_revision_value=rev_a, qc_version=1)) is False
    assert qc_is_current(qc, build_qc_fingerprint("текст", glossary_revision_value=rev_b, qc_version=1)) is False
    assert qc_is_current(qc, build_qc_fingerprint("текст", glossary_revision_value=rev_a, qc_version=2)) is False


def test_incremental_qc_rechecks_only_stale_chapter_local_detectors(monkeypatch) -> None:
    # Доказывает, что unchanged-глава не проходит дорогой run_chapter_checks повторно.
    service = QcService()
    chapters = [_chapter(1, "А" * 500), _chapter(2, "Б" * 500)]
    initial = service.run_for_project(chapters)
    calls: list[int] = []
    original = service.run_chapter_checks

    def wrapped(chapter: dict) -> dict:
        # Считает фактические вызовы chapter-local QC во время incremental прохода.
        calls.append(int(chapter.get("id") or 0))
        return original(chapter)

    monkeypatch.setattr(service, "run_chapter_checks", wrapped)
    result = service.run_for_project_incremental(chapters, stale_ids={2}, cached_qc=initial)
    assert calls == [2]
    assert set(result) == {1, 2}
