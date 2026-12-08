from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from typing import Any, Iterable

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_CJK_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x323AF),
)


def is_hangul_syllable(value: str) -> bool:
    text = str(value or "")
    return len(text) == 1 and bool(_HANGUL_RE.fullmatch(text))


def is_cjk_char(value: str) -> bool:
    text = str(value or "")
    if len(text) != 1:
        return False
    code = ord(text)
    return any(start <= code <= end for start, end in _CJK_RANGES)


def hangul_count(text: str) -> int:
    return len(_HANGUL_RE.findall(str(text or "")))


def has_hangul(text: str) -> bool:
    return bool(_HANGUL_RE.search(str(text or "")))


def _clean_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        original = str(raw.get("original") or "").strip()
        if not original:
            continue
        result.append(
            {
                "project_id": int(raw.get("project_id") or 0),
                "original": original,
                "rus": str(raw.get("rus") or raw.get("translation") or "").strip(),
                "note": str(raw.get("note") or "").strip(),
            }
        )
    return result


def _pair_evidence(corrupt: str, clean: str) -> tuple[list[tuple[str, str]], int] | None:
    """Return only exact-position Hangul->CJK substitutions.

    This is intentionally fail-closed: every non-Hangul position must already be
    byte-for-byte identical.  We never use edit distance, pronunciation or a
    language model to guess a target codepoint.
    """
    if len(corrupt) != len(clean) or corrupt == clean or has_hangul(clean):
        return None
    substitutions: list[tuple[str, str]] = []
    anchors = 0
    for source_char, clean_char in zip(corrupt, clean):
        if source_char == clean_char:
            if is_cjk_char(source_char):
                anchors += 1
            continue
        if is_hangul_syllable(source_char) and is_cjk_char(clean_char):
            substitutions.append((source_char, clean_char))
            continue
        return None
    return (substitutions, anchors) if substitutions else None


def learn_timotxt_hangul_mapping(glossary_rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Learn a conservative Timotxt Hangul->CJK mapping from project glossary history.

    Evidence is accepted only when a corrupted term and a clean term have the
    same length and all already-readable positions match exactly.  Two sources
    of proof are used:
      1) exact Russian canonical target match;
      2) unique structural match with at least two unchanged CJK anchors.

    If a Hangul codepoint ever implies more than one CJK target, that codepoint
    is excluded from the accepted map.  No statistical/language-model guesses
    are made here.
    """
    rows = _clean_rows(glossary_rows)
    by_rus: dict[str, list[dict[str, Any]]] = defaultdict(list)
    clean_by_len: dict[int, list[dict[str, Any]]] = defaultdict(list)
    corrupt_rows: list[dict[str, Any]] = []
    for row in rows:
        original = row["original"]
        if has_hangul(original):
            corrupt_rows.append(row)
        else:
            clean_by_len[len(original)].append(row)
        target_key = row["rus"].casefold()
        if target_key:
            by_rus[target_key].append(row)

    evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pair_seen: set[tuple[str, str, str]] = set()

    def record_pair(corrupt_row: dict[str, Any], clean_row: dict[str, Any], *, kind: str, anchors: int, substitutions: list[tuple[str, str]]) -> None:
        corrupt = corrupt_row["original"]
        clean = clean_row["original"]
        pair_key = (corrupt, clean, kind)
        if pair_key in pair_seen:
            return
        pair_seen.add(pair_key)
        for source_char, target_char in substitutions:
            evidence[source_char].append(
                {
                    "target": target_char,
                    "kind": kind,
                    "anchors": anchors,
                    "corrupt": corrupt,
                    "clean": clean,
                    "rus": corrupt_row.get("rus") or clean_row.get("rus") or "",
                    "corrupt_project_id": int(corrupt_row.get("project_id") or 0),
                    "clean_project_id": int(clean_row.get("project_id") or 0),
                }
            )

    # Strongest evidence: exact same Russian canonical target.
    for corrupt_row in corrupt_rows:
        target_key = corrupt_row["rus"].casefold()
        if not target_key:
            continue
        for clean_row in by_rus.get(target_key, []):
            proof = _pair_evidence(corrupt_row["original"], clean_row["original"])
            if proof is None:
                continue
            substitutions, anchors = proof
            # A one-character term is too weak unless independently repeated.
            record_pair(corrupt_row, clean_row, kind="same_target", anchors=anchors, substitutions=substitutions)

    # Secondary proof: structural uniqueness.  All candidate clean terms must
    # imply the same target for every hidden Hangul position.
    for corrupt_row in corrupt_rows:
        corrupt = corrupt_row["original"]
        candidates: list[tuple[dict[str, Any], list[tuple[str, str]], int]] = []
        for clean_row in clean_by_len.get(len(corrupt), []):
            proof = _pair_evidence(corrupt, clean_row["original"])
            if proof is None:
                continue
            substitutions, anchors = proof
            if anchors >= 2:
                candidates.append((clean_row, substitutions, anchors))
        if not candidates:
            continue
        # Structural evidence is accepted only when the readable anchors identify one
        # exact clean source spelling in the corpus. Duplicate copies of that same
        # spelling across projects are fine; two different spellings are ambiguous.
        clean_spellings = {str(clean_row["original"]) for clean_row, _subs, _anchors in candidates}
        if len(clean_spellings) != 1:
            continue
        clean_spelling = next(iter(clean_spellings))
        for clean_row, substitutions, anchors in candidates:
            if str(clean_row["original"]) != clean_spelling:
                continue
            record_pair(corrupt_row, clean_row, kind="structural_unique", anchors=anchors, substitutions=substitutions)

    accepted: dict[str, str] = {}
    audit: dict[str, Any] = {}
    conflicts: dict[str, Any] = {}
    for source_char, items in sorted(evidence.items()):
        counts = Counter(str(item["target"]) for item in items)
        if len(counts) != 1:
            conflicts[source_char] = {
                "targets": dict(sorted(counts.items())),
                "evidence_count": len(items),
            }
            continue
        target_char = next(iter(counts))
        same_target_items = [item for item in items if item["kind"] == "same_target"]
        independent_pairs = {
            (item["corrupt"], item["clean"], item["corrupt_project_id"], item["clean_project_id"])
            for item in items
        }
        max_anchors = max((int(item["anchors"]) for item in items), default=0)
        same_target_independent = {
            (item["corrupt"], item["clean"], item["corrupt_project_id"], item["clean_project_id"])
            for item in same_target_items
        }
        strong = False
        reason = ""
        if same_target_items and (max_anchors >= 1 or len(same_target_independent) >= 2):
            strong = True
            reason = "same_target_exact_position"
        elif max_anchors >= 2 and len(independent_pairs) >= 1:
            strong = True
            reason = "unique_structural_exact_position"
        if not strong:
            continue
        accepted[source_char] = target_char
        audit[source_char] = {
            "target": target_char,
            "reason": reason,
            "evidence_count": len(items),
            "independent_pairs": len(independent_pairs),
            "max_anchors": max_anchors,
            "examples": [
                {
                    "corrupt": item["corrupt"],
                    "clean": item["clean"],
                    "rus": item["rus"],
                    "kind": item["kind"],
                    "anchors": item["anchors"],
                }
                for item in items[:6]
            ],
        }

    fingerprint_payload = sorted(accepted.items())
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema": 1,
        "mapping": accepted,
        "audit": audit,
        "conflicts": conflicts,
        "corpus_rows": len(rows),
        "corrupt_rows": len(corrupt_rows),
        "mapping_size": len(accepted),
        "fingerprint": fingerprint,
    }



def merge_hangul_mappings(*mappings: dict[str, str] | None) -> dict[str, Any]:
    """Merge previously accepted mappings without allowing a conflicting target to survive."""
    candidates: dict[str, set[str]] = defaultdict(set)
    for mapping in mappings:
        for source_char, target_char in dict(mapping or {}).items():
            if is_hangul_syllable(source_char) and is_cjk_char(target_char):
                candidates[source_char].add(target_char)
    accepted: dict[str, str] = {}
    conflicts: dict[str, list[str]] = {}
    for source_char, targets in sorted(candidates.items()):
        if len(targets) == 1:
            accepted[source_char] = next(iter(targets))
        elif targets:
            conflicts[source_char] = sorted(targets)
    fingerprint = hashlib.sha256(
        json.dumps(sorted(accepted.items()), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "mapping": accepted,
        "conflicts": conflicts,
        "mapping_size": len(accepted),
        "fingerprint": fingerprint,
    }

def apply_hangul_mapping(text: str, mapping: dict[str, str] | None) -> dict[str, Any]:
    raw = str(text or "")
    mapping = dict(mapping or {})
    raw_hangul = hangul_count(raw)
    if not raw_hangul:
        return {
            "text": raw,
            "raw_hangul": 0,
            "replacements": 0,
            "unresolved_hangul": 0,
            "replaced_by_char": {},
        }
    replaced_by_char: Counter[str] = Counter()
    out: list[str] = []
    for char in raw:
        target = mapping.get(char)
        if target and is_hangul_syllable(char) and is_cjk_char(target):
            out.append(target)
            replaced_by_char[char] += 1
        else:
            out.append(char)
    normalized = "".join(out)
    replacements = sum(replaced_by_char.values())
    return {
        "text": normalized,
        "raw_hangul": raw_hangul,
        "replacements": replacements,
        "unresolved_hangul": hangul_count(normalized),
        "replaced_by_char": dict(sorted(replaced_by_char.items())),
    }


def normalize_glossary_key(original: str, mapping: dict[str, str] | None, *, require_fully_clean: bool = True) -> dict[str, Any]:
    result = apply_hangul_mapping(str(original or ""), mapping)
    clean = str(result["text"] or "").strip()
    changed = clean != str(original or "").strip()
    fully_clean = result["unresolved_hangul"] == 0
    if require_fully_clean and not fully_clean:
        clean = str(original or "").strip()
        changed = False
    return {**result, "original": str(original or "").strip(), "normalized": clean, "changed": changed, "fully_clean": fully_clean}


def normalize_glossary_rows(
    rows: Iterable[dict[str, Any]],
    mapping: dict[str, str] | None,
    *,
    mapping_fingerprint: str = '',
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Normalize fully-decodable glossary source keys without overwriting conflicts.

    Existing clean keys win over corrupted aliases.  If both rows share the same
    Russian target the corrupted alias is merged away; if targets disagree the
    corrupted row is preserved verbatim and counted as a conflict.
    """
    source_rows = [dict(item) for item in (rows or []) if isinstance(item, dict) and str(item.get('original') or '').strip()]
    clean_keys = {
        str(item.get('original') or '').strip(): item
        for item in source_rows
        if not has_hangul(str(item.get('original') or ''))
    }
    out: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    renamed = merged = conflicts = unresolved = 0
    # Clean rows first so they are authoritative on collision.
    ordered = sorted(source_rows, key=lambda item: (has_hangul(str(item.get('original') or '')), str(item.get('original') or '')))
    for raw in ordered:
        row = dict(raw)
        original = str(row.get('original') or '').strip()
        if not has_hangul(original):
            seen[original] = row
            out.append(row)
            continue
        normalized = normalize_glossary_key(original, mapping, require_fully_clean=True)
        if not normalized.get('changed'):
            unresolved += 1
            out.append(row)
            continue
        clean_key = str(normalized.get('normalized') or '').strip()
        existing = seen.get(clean_key) or clean_keys.get(clean_key)
        if existing is not None:
            same_target = str(existing.get('rus') or existing.get('translation') or '').strip().casefold() == str(row.get('rus') or row.get('translation') or '').strip().casefold()
            if same_target:
                merged += 1
                continue
            conflicts += 1
            out.append(row)
            continue
        row['original'] = clean_key
        provenance = dict(row.get('provenance') or {}) if isinstance(row.get('provenance'), dict) else {}
        provenance['source_normalization'] = {
            'raw_original': original,
            'method': 'timotxt_glossary_parallel_evidence',
            'mapping_fingerprint': str(mapping_fingerprint or ''),
        }
        row['provenance'] = provenance
        seen[clean_key] = row
        out.append(row)
        renamed += 1
    return out, {
        'renamed': renamed,
        'merged': merged,
        'conflicts': conflicts,
        'unresolved': unresolved,
    }


__all__ = [
    "apply_hangul_mapping",
    "hangul_count",
    "has_hangul",
    "is_cjk_char",
    "is_hangul_syllable",
    "learn_timotxt_hangul_mapping",
    "merge_hangul_mappings",
    "normalize_glossary_key",
    "normalize_glossary_rows",
]
