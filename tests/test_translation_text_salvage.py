from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.request_packing import RequestPack, WorkItem, parse_debt_pack_response
from full_cycle_app.translation.gemini.core.translation_text_salvage import (
    detect_markup_leak,
    salvage_translation_text,
    sanitize_rendered_html_text_nodes,
)
from full_cycle_app.translation.gemini.core.translation_units import SourceAtom, reconcile_coverage_response


def test_spaced_html_wrappers_are_salvaged_without_llm_retry() -> None:
    source = "— Дядя Дали, мы закончили, пойдемте? —"
    raw = "< p >— Дядя Дали, мы закончили, пойдемте? —</p >"
    result = salvage_translation_text(raw, source)
    assert result.safe is True
    assert result.text == source
    assert result.removed_markup_count == 2
    assert detect_markup_leak(result.text, source) == []


def test_heading_and_paragraph_dust_becomes_plain_text() -> None:
    result = salvage_translation_text(
        "< h1 >Глава 114. Переезд</h1 >\n< p >Первый абзац.</p >",
        "第114章 搬家\n第一段。",
    )
    assert result.safe is True
    assert "<" not in result.text
    assert "Глава 114. Переезд" in result.text
    assert "Первый абзац." in result.text


def test_literal_source_markup_and_math_are_preserved() -> None:
    source = "Покажи < x > и условие 2 < 3 > 1."
    result = salvage_translation_text("Покажи < x > и условие 2 < 3 > 1.", source)
    assert result.safe is True
    assert result.text == source


def test_internal_marker_is_not_silently_deleted() -> None:
    result = salvage_translation_text("Текст TSEG_000123 хвост", "原文")
    assert result.safe is False
    assert any("TSEG_000123" in leak for leak in detect_markup_leak(result.text, "原文"))


def test_reconcile_coverage_salvages_model_html_locally() -> None:
    atoms = [SourceAtom("j0", "000001", "原文", 0, render_domain_id="d0")]
    raw = json.dumps([
        {"covers": ["000001"], "translation": "< p >Перевод.</p >"}
    ], ensure_ascii=False)
    coverage = reconcile_coverage_response(raw, atoms)
    assert coverage.missing_atom_ids == []
    assert coverage.segments[0].translation == "Перевод."
    assert any(item.get("reason") == "local_translation_salvage" for item in coverage.invalid_segments)


def test_debt_pack_response_salvages_markup_before_persisting_result() -> None:
    item = WorkItem(
        work_id="d1",
        kind="missing",
        job_id="j1",
        chapter_id="chapter.xhtml",
        payload={"atom_ids": ["000001"], "source_texts": ["原文"]},
        source_chars=2,
        expected_output_chars=64,
        atom_count=1,
    )
    pack = RequestPack("p1", "missing", [item], 2, 64)
    raw = json.dumps({
        "debt_id": "d1",
        "segments": [{"covers": ["000001"], "translation": "< p >Перевод.</p >"}],
    }, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert errors == {}
    assert accepted["d1"]["segments"][0]["translation"] == "Перевод."
    assert accepted["d1"]["local_salvage_count"] == 1


def test_existing_rendered_html_text_nodes_are_repaired_without_touching_dom() -> None:
    raw = (
        "<html><body><h1>&lt; h1 &gt;Глава 114. Переезд&lt;/h1 &gt;</h1>"
        "<p>&lt; p &gt;— Дядя Дали, мы закончили.&lt;/p &gt;</p></body></html>"
    )
    repaired, stats = sanitize_rendered_html_text_nodes(raw, "第114章 搬家")
    assert stats["changed"] is True
    assert stats["nodes"] == 2
    assert "< h1 >" not in repaired
    assert "< p >" not in repaired
    assert repaired.count("<h1>") == 1
    assert repaired.count("<p>") == 1
