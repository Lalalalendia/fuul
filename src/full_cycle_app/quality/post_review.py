from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from collections import defaultdict
from typing import Any

from full_cycle_app.quality.fingerprint import glossary_revision
from full_cycle_app.translation.gemini.utils.semantic_auditor import build_semantic_audit_payload
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_target_snapshot


POST_REVIEW_VERSION = 1
BOOK_CLAIM_CATEGORIES = {
    "PERSON_NAME",
    "PLACE_NAME",
    "TERM",
    "TITLE",
    "IDENTITY_GENDER",
    "FORM_OF_ADDRESS",
}
LITERARY_CATEGORIES = {
    "GRAMMAR_GENDER",
    "TYPO",
    "META_LEAK",
    "LOCAL_LOGIC",
}
LITERARY_SEVERITIES = {"low", "medium", "high"}
_UNSTABLE_ENTITY_KEYS = {"他", "她", "它", "其", "这", "那", "我", "你", "您"}
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_SOURCE_EXPLICIT_GENDER_RE = re.compile(r"(?:她|他|女性|男性|女人|男人|女孩|男孩|女子|男子)")


def _sha256(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def build_post_review_fingerprint(
    *,
    source_text: str,
    translated_text: str,
    glossary: list[dict[str, Any]] | None,
    layer: str,
    model_id: str = "",
    version: int = POST_REVIEW_VERSION,
) -> str:
    """Build a deterministic cache fingerprint for one post-review layer/chapter."""
    payload = {
        "source_hash": _sha256(source_text),
        "translation_hash": _sha256(translated_text),
        "glossary_revision": glossary_revision(glossary or []),
        "layer": str(layer or ""),
        "model_id": str(model_id or ""),
        "version": int(version),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def single_slot_html(text: str) -> str:
    """Wrap plain text as one visible DOM slot for safe fallback evidence addressing."""
    return f"<html><body><p>{html.escape(str(text or ''))}</p></body></html>"


def glossary_authority(glossary: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Convert project glossary rows into semantic-auditor canonical bindings."""
    required: list[dict[str, str]] = []
    for item in glossary or []:
        if not isinstance(item, dict):
            continue
        source = str(item.get("original") or "").strip()
        target = str(item.get("rus") or "").strip()
        if not source or not target:
            continue
        binding = {"s": source, "t": target}
        note = str(item.get("note") or "").strip()
        if note:
            binding["note"] = note
        required.append(binding)
    return {
        "status": "HAS_CANONICAL_BINDINGS" if required else "NO_CANONICAL_BINDINGS",
        "glossary_status": "READY" if required else "EMPTY_EXPECTED",
        "required": required,
    }


def build_book_chapter_payload(
    *,
    chapter_path: str,
    revision_id: int,
    source_html: str,
    translated_html: str,
    document_id: str | None = None,
    provenance: list[dict] | None = None,
) -> dict[str, Any]:
    """Build evidence-addressed bilingual payload for one book-consistency chapter."""
    bilingual = build_semantic_audit_payload(
        source_html,
        translated_html,
        document_id=document_id,
        provenance=provenance,
    )
    return {
        "chapter_path": str(chapter_path),
        "revision_id": int(revision_id),
        "document_id": str(document_id or ""),
        "source_units": bilingual["source_units"],
        "target_slots": bilingual["target_slots"],
    }


def build_book_claim_extraction_prompt(chapter_payloads: list[dict]) -> str:
    """Ask for grounded cross-chapter claims only; never ask the model to rewrite text."""
    compact = [
        {
            "chapter_path": chapter["chapter_path"],
            "source_units": chapter["source_units"],
            "target_slots": chapter["target_slots"],
        }
        for chapter in chapter_payloads
    ]
    return (
        "You are a Chinese-to-Russian literary book consistency claim extractor.\n"
        "Extract only stable facts useful for detecting contradictions across chapters. Do not rewrite or correct text.\n"
        "Allowed categories: PERSON_NAME, PLACE_NAME, TERM, TITLE, IDENTITY_GENDER, FORM_OF_ADDRESS.\n"
        "entity_key MUST be an exact source substring identifying the same Chinese entity/term across chapters. "
        "Never use pronouns or generic deictic words as entity_key; skip claims that lack a stable explicit key.\n"
        "canonical_value is a short normalized comparison value: nominative Russian rendering for names/terms/titles, "
        "or a concise normalized identity value for IDENTITY_GENDER. Do not invent a value that the cited evidence does not support.\n"
        "Never infer identity/gender from outside knowledge or memories of another book. IDENTITY_GENDER requires explicit evidence "
        "in the cited source excerpt; otherwise set uncertain=true.\n"
        "Every claim MUST cite one provided source_unit_id and one explicitly paired target_slot_id. If target_slot_ids is present, "
        "choose only from that list. source_excerpt and translation_excerpt must be exact substrings of those provided texts. "
        "entity_key must occur inside source_excerpt.\n"
        "If the evidence is contextual, ambiguous, intentionally variable, or insufficient, set uncertain=true.\n"
        "Return strict JSON only, exactly: "
        '{"claims":[{"chapter_path":"...","source_unit_id":"...","target_slot_id":"TGT_000000",'
        '"category":"PERSON_NAME","entity_key":"林凡","canonical_value":"Линь Фань","confidence":0.96,'
        '"uncertain":false,"source_excerpt":"林凡","translation_excerpt":"Линь Фань"}]}\n\n'
        "CHAPTERS:\n" + json.dumps(compact, ensure_ascii=False, indent=2)
    )


def _clean_json_response(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = _CODE_FENCE_RE.sub("", text).strip()
    return text


def parse_book_claim_response(raw_text: str, chapter_payloads: list[dict]) -> dict[str, Any]:
    """Validate every model claim against exact source/target evidence in the requested payload."""
    parsed = json.loads(_clean_json_response(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("claims"), list):
        raise ValueError("Book consistency extraction должен вернуть JSON object с массивом claims.")
    chapters = {
        chapter["chapter_path"]: (
            chapter,
            {unit["source_unit_id"]: unit for unit in chapter["source_units"]},
            {slot["target_slot_id"]: slot["text"] for slot in chapter["target_slots"]},
        )
        for chapter in chapter_payloads
    }
    claims: list[dict[str, Any]] = []
    invalid_count = 0
    seen: set[tuple[Any, ...]] = set()
    for raw in parsed["claims"]:
        if not isinstance(raw, dict):
            invalid_count += 1
            continue
        chapter_state = chapters.get(raw.get("chapter_path"))
        category = str(raw.get("category") or "").upper()
        source_unit_id = raw.get("source_unit_id")
        target_slot_id = raw.get("target_slot_id")
        entity_key = str(raw.get("entity_key") or "").strip()
        canonical_value = str(raw.get("canonical_value") or "").strip()
        source_excerpt = str(raw.get("source_excerpt") or "")
        translation_excerpt = str(raw.get("translation_excerpt") or "")
        try:
            confidence = float(raw.get("confidence", 0.0))
        except (TypeError, ValueError):
            invalid_count += 1
            continue
        if chapter_state is None or category not in BOOK_CLAIM_CATEGORIES or not 0.0 <= confidence <= 1.0:
            invalid_count += 1
            continue
        chapter, source_units, target_slots = chapter_state
        source_unit = source_units.get(source_unit_id)
        allowed_slots = [] if source_unit is None else (source_unit.get("target_slot_ids") or [source_unit.get("target_slot_id")])
        if source_unit is None or target_slot_id not in allowed_slots:
            invalid_count += 1
            continue
        target_text = target_slots.get(target_slot_id)
        if target_text is None or not entity_key or not canonical_value or not source_excerpt or not translation_excerpt:
            invalid_count += 1
            continue
        if entity_key in _UNSTABLE_ENTITY_KEYS:
            invalid_count += 1
            continue
        if source_excerpt not in source_unit["source_text"] or entity_key not in source_excerpt or translation_excerpt not in target_text:
            invalid_count += 1
            continue
        uncertain = raw.get("uncertain") is True or confidence < 0.80
        if category == "IDENTITY_GENDER" and not _SOURCE_EXPLICIT_GENDER_RE.search(source_excerpt):
            uncertain = True
        signature = (
            chapter["chapter_path"], source_unit_id, target_slot_id, category, entity_key,
            canonical_value, source_excerpt, translation_excerpt,
        )
        if signature in seen:
            continue
        seen.add(signature)
        claims.append({
            "chapter_path": chapter["chapter_path"],
            "revision_id": int(chapter["revision_id"]),
            "document_id": chapter.get("document_id") or "",
            "source_unit_id": source_unit_id,
            "target_slot_id": target_slot_id,
            "category": category,
            "entity_key": entity_key,
            "canonical_value": canonical_value,
            "confidence": confidence,
            "uncertain": uncertain,
            "source_excerpt": source_excerpt,
            "translation_excerpt": translation_excerpt,
        })
    return {"claims": claims, "invalid_claims": invalid_count}


def _normalize_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split())


def _normalize_value(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ё", "е").split())


def detect_book_consistency_conflicts(claims: list[dict]) -> list[dict[str, Any]]:
    """Find deterministic conflicts only after grounded claims have been extracted."""
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for claim in claims:
        if claim.get("uncertain") or float(claim.get("confidence", 0.0)) < 0.80:
            continue
        grouped[(str(claim["category"]), _normalize_key(claim["entity_key"]))].append(claim)
    conflicts: list[dict[str, Any]] = []
    for (category, _), group in sorted(grouped.items(), key=lambda item: item[0]):
        chapters = {claim["chapter_path"] for claim in group}
        values: dict[str, list[dict]] = defaultdict(list)
        for claim in group:
            values[_normalize_value(claim["canonical_value"])].append(claim)
        if len(chapters) < 2 or len(values) < 2:
            continue
        ordered = sorted(group, key=lambda claim: (int(claim["revision_id"]), claim["chapter_path"], claim["target_slot_id"]))
        anchor = ordered[-1]
        variants = [
            {
                "chapter_path": claim["chapter_path"],
                "revision_id": claim["revision_id"],
                "source_unit_id": claim["source_unit_id"],
                "target_slot_id": claim["target_slot_id"],
                "canonical_value": claim["canonical_value"],
                "source_excerpt": claim["source_excerpt"],
                "translation_excerpt": claim["translation_excerpt"],
                "confidence": claim["confidence"],
            }
            for claim in ordered
        ]
        distinct_values: list[str] = []
        normalized_seen: set[str] = set()
        for claim in ordered:
            normalized = _normalize_value(claim["canonical_value"])
            if normalized not in normalized_seen:
                normalized_seen.add(normalized)
                distinct_values.append(claim["canonical_value"])
        severity = "warning" if category in {"IDENTITY_GENDER", "FORM_OF_ADDRESS"} else "medium"
        confidence_label = "high" if all(float(claim["confidence"]) >= 0.90 for claim in ordered) else "medium"
        problem_type = (
            "gender_mismatch" if category == "IDENTITY_GENDER"
            else "name_change" if category == "PERSON_NAME"
            else "term_inconsistency"
        )
        message = f"Межглавный кандидат для {anchor['entity_key']!r}: обнаружены варианты {distinct_values}."
        conflicts.append({
            "code": f"BOOK_{category}_DRIFT",
            "severity": severity,
            "message": message,
            "chapter_path": anchor["chapter_path"],
            "revision_id": anchor["revision_id"],
            "source_unit_id": anchor["source_unit_id"],
            "target_slot_id": anchor["target_slot_id"],
            "type": problem_type,
            "quote": anchor["translation_excerpt"],
            "confidence": confidence_label,
            "repair_mode": "review_only",
            "evidence": {
                "category": category,
                "entity_key": anchor["entity_key"],
                "variants": variants,
            },
        })
    return conflicts


def build_literary_review_prompt(translated_html: str, *, chapter_label: str = "") -> tuple[str, dict[str, Any]]:
    """Build a target-only conservative literary proofread prompt with stable slot evidence."""
    slots = [dict(item) for item in prepare_target_snapshot(str(translated_html or "")).target_slots]
    payload = {"chapter": str(chapter_label or ""), "target_slots": slots}
    prompt = (
        "Ты — консервативный литературный корректор готового русского художественного перевода.\n"
        "Ищи только проверяемые дефекты, не переписывай стиль и не предлагай вкусовые улучшения.\n"
        "Категории: GRAMMAR_GENDER — явное несогласование рода/лица; TYPO — грубая опечатка; "
        "META_LEAK — техническая реплика/комментарий модели, не являющийся художественным текстом; "
        "LOCAL_LOGIC — явное внутреннее противоречие, доказуемое в предоставленном target slot.\n"
        "LOCAL_LOGIC не использует память о книге и внешний мир. Если для вывода нужен контекст за пределами cited slot, не сообщай проблему.\n"
        "Не отмечай пунктуацию, стилистику, повтор, необычную лексику или авторский прием сами по себе.\n"
        "Каждая проблема обязана ссылаться на существующий target_slot_id, а excerpt должен быть точной подстрокой этого slot. "
        "suggestion — короткая атомарная рекомендация, но ничего не исправляй.\n"
        "Если не уверен, uncertain=true. Все findings предназначены только для review.\n"
        "Верни только строгий JSON вида: "
        '{"findings":[{"target_slot_id":"TGT_000000","category":"TYPO","severity":"medium","confidence":0.95,'
        '"uncertain":false,"excerpt":"точный фрагмент","message":"объяснение на русском","suggestion":"что проверить"}]}\n\n'
        "CHAPTER: " + str(chapter_label or "") + "\n"
        "TARGET_SLOTS:\n" + json.dumps(slots, ensure_ascii=False, indent=2)
    )
    return prompt, payload


def parse_literary_review_response(raw_text: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Reject literary-review hallucinations that cannot be anchored to exact target text."""
    parsed = json.loads(_clean_json_response(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("findings"), list):
        raise ValueError("Литредактор должен вернуть JSON object с массивом findings.")
    slots = {item["target_slot_id"]: item["text"] for item in payload.get("target_slots", [])}
    findings: list[dict[str, Any]] = []
    invalid_count = 0
    seen: set[tuple[str, str, str]] = set()
    for raw in parsed["findings"]:
        if not isinstance(raw, dict):
            invalid_count += 1
            continue
        slot_id = str(raw.get("target_slot_id") or "")
        category = str(raw.get("category") or "").upper()
        severity = str(raw.get("severity") or "").lower()
        excerpt = str(raw.get("excerpt") or "")
        message = str(raw.get("message") or "").strip()
        suggestion = str(raw.get("suggestion") or "").strip()
        try:
            confidence = float(raw.get("confidence", 0.0))
        except (TypeError, ValueError):
            invalid_count += 1
            continue
        slot_text = slots.get(slot_id)
        if (
            slot_text is None
            or category not in LITERARY_CATEGORIES
            or severity not in LITERARY_SEVERITIES
            or not 0.0 <= confidence <= 1.0
            or not excerpt
            or excerpt not in slot_text
            or not message
        ):
            invalid_count += 1
            continue
        signature = (slot_id, category, excerpt)
        if signature in seen:
            continue
        seen.add(signature)
        uncertain = bool(raw.get("uncertain") is True or confidence < 0.80)
        findings.append({
            "code": f"LITERARY_{category}",
            "category": category,
            "severity": "warning" if uncertain else severity,
            "model_severity": severity,
            "confidence": confidence,
            "uncertain": uncertain,
            "target_slot_id": slot_id,
            "excerpt": excerpt,
            "message": message,
            "suggestion": suggestion,
            "repair_mode": "review_only",
        })
    return {"completed": True, "findings": findings, "invalid_findings": invalid_count}
