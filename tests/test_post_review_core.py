from __future__ import annotations

import json

from full_cycle_app.quality.post_review import (
    build_book_chapter_payload,
    build_book_claim_extraction_prompt,
    build_literary_review_prompt,
    build_post_review_fingerprint,
    detect_book_consistency_conflicts,
    parse_book_claim_response,
    parse_literary_review_response,
)


def _payload(path: str, revision_id: int, source: str, target: str, document_id: str) -> dict:
    return build_book_chapter_payload(
        chapter_path=path,
        revision_id=revision_id,
        source_html=source,
        translated_html=target,
        document_id=document_id,
    )


def _person_claim(payload: dict, *, value: str, confidence: float = 0.96, uncertain: bool = False) -> dict:
    unit = payload["source_units"][0]
    slot_id = unit.get("target_slot_id") or unit.get("target_slot_ids", [None])[0]
    return {
        "chapter_path": payload["chapter_path"],
        "source_unit_id": unit["source_unit_id"],
        "target_slot_id": slot_id,
        "category": "PERSON_NAME",
        "entity_key": "林凡",
        "canonical_value": value,
        "confidence": confidence,
        "uncertain": uncertain,
        "source_excerpt": "林凡",
        "translation_excerpt": value,
    }


def test_post_review_fingerprint_invalidates_every_semantic_input() -> None:
    glossary = [{"original": "林凡", "rus": "Линь Фань", "note": "имя"}]
    base = build_post_review_fingerprint(
        source_text="林凡来了", translated_text="Линь Фань пришёл", glossary=glossary,
        layer="semantic", model_id="gemini-test",
    )
    assert base == build_post_review_fingerprint(
        source_text="林凡来了", translated_text="Линь Фань пришёл", glossary=glossary,
        layer="semantic", model_id="gemini-test",
    )
    assert base != build_post_review_fingerprint(
        source_text="林凡走了", translated_text="Линь Фань пришёл", glossary=glossary,
        layer="semantic", model_id="gemini-test",
    )
    assert base != build_post_review_fingerprint(
        source_text="林凡来了", translated_text="Лин Фан пришёл", glossary=glossary,
        layer="semantic", model_id="gemini-test",
    )
    assert base != build_post_review_fingerprint(
        source_text="林凡来了", translated_text="Линь Фань пришёл",
        glossary=[{"original": "林凡", "rus": "Лин Фан", "note": "имя"}],
        layer="semantic", model_id="gemini-test",
    )
    assert base != build_post_review_fingerprint(
        source_text="林凡来了", translated_text="Линь Фань пришёл", glossary=glossary,
        layer="semantic", model_id="gemini-other",
    )


def test_book_prompt_is_evidence_addressed_and_never_requests_rewrite() -> None:
    payload = _payload("source:1/chapter:1", 1, "<p>林凡来了。</p>", "<p>Линь Фань пришёл.</p>", "doc-a")
    prompt = build_book_claim_extraction_prompt([payload])
    assert "doc-a:000000" in prompt
    assert "TGT_000000" in prompt
    assert "林凡来了。" in prompt
    assert "Линь Фань пришёл." in prompt
    assert "Do not rewrite or correct text" in prompt


def test_book_claim_parser_accepts_grounded_claim_and_rejects_wrong_pair_or_pronoun() -> None:
    payload = _payload(
        "source:1/chapter:1",
        17,
        "<p>林凡。</p><p>王雪。</p>",
        "<p>Линь Фань.</p><p>Ван Сюэ.</p>",
        "doc-a",
    )
    valid = _person_claim(payload, value="Линь Фань")
    second_unit = payload["source_units"][1]
    wrong_pair = dict(valid)
    wrong_pair["target_slot_id"] = second_unit.get("target_slot_id") or second_unit.get("target_slot_ids", [None])[0]
    pronoun = dict(valid)
    pronoun["entity_key"] = "他"
    pronoun["source_excerpt"] = "林凡"
    raw = json.dumps({"claims": [valid, wrong_pair, pronoun]}, ensure_ascii=False)
    parsed = parse_book_claim_response(raw, [payload])
    assert len(parsed["claims"]) == 1
    assert parsed["invalid_claims"] == 2
    assert parsed["claims"][0]["revision_id"] == 17


def test_book_conflict_requires_two_chapters_and_certain_distinct_values() -> None:
    first_payload = _payload("source:1/chapter:1", 1, "<p>林凡。</p>", "<p>Линь Фань.</p>", "doc-a")
    second_payload = _payload("source:1/chapter:2", 2, "<p>林凡。</p>", "<p>Лин Фан.</p>", "doc-b")
    first_raw = json.dumps({"claims": [_person_claim(first_payload, value="Линь Фань")]}, ensure_ascii=False)
    second_raw = json.dumps({"claims": [_person_claim(second_payload, value="Лин Фан")]}, ensure_ascii=False)
    claims = (
        parse_book_claim_response(first_raw, [first_payload])["claims"]
        + parse_book_claim_response(second_raw, [second_payload])["claims"]
    )
    conflicts = detect_book_consistency_conflicts(claims)
    assert len(conflicts) == 1
    assert conflicts[0]["code"] == "BOOK_PERSON_NAME_DRIFT"
    assert conflicts[0]["repair_mode"] == "review_only"
    assert conflicts[0]["chapter_path"] == "source:1/chapter:2"
    assert len(conflicts[0]["evidence"]["variants"]) == 2

    uncertain_second = dict(claims[1], uncertain=True, confidence=0.70)
    assert detect_book_consistency_conflicts([claims[0], uncertain_second]) == []
    assert detect_book_consistency_conflicts([claims[0]]) == []


def test_literary_parser_accepts_only_exact_target_evidence_and_demotes_uncertainty() -> None:
    _prompt, payload = build_literary_review_prompt("<p>Она сказал привет.</p>", chapter_label="Глава 1")
    valid = {
        "target_slot_id": "TGT_000000",
        "category": "GRAMMAR_GENDER",
        "severity": "high",
        "confidence": 0.95,
        "uncertain": False,
        "excerpt": "Она сказал",
        "message": "Явное несогласование рода.",
        "suggestion": "Проверить форму сказуемого.",
    }
    hallucinated = dict(valid, excerpt="Её здесь нет")
    uncertain = dict(valid, category="LOCAL_LOGIC", confidence=0.70, excerpt="сказал привет", uncertain=False)
    parsed = parse_literary_review_response(
        json.dumps({"findings": [valid, hallucinated, uncertain]}, ensure_ascii=False),
        payload,
    )
    assert parsed["invalid_findings"] == 1
    assert len(parsed["findings"]) == 2
    assert parsed["findings"][0]["repair_mode"] == "review_only"
    assert parsed["findings"][1]["uncertain"] is True
    assert parsed["findings"][1]["severity"] == "warning"
