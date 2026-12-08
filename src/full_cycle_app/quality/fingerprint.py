from __future__ import annotations

import hashlib
import json
from typing import Any


QC_VERSION = 1


def translation_hash(text: str) -> str:
    # Хеширует сохранённый перевод без языковой нормализации, чтобы любая правка делала QC stale.
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def glossary_revision(glossary: list[dict[str, Any]]) -> str:
    # Строит стабильную ревизию только из значимых полей project glossary независимо от SQLite timestamps.
    rows = [
        {
            "original": str(item.get("original") or ""),
            "rus": str(item.get("rus") or ""),
            "note": str(item.get("note") or ""),
        }
        for item in glossary
        if isinstance(item, dict)
    ]
    rows.sort(key=lambda item: (item["original"].casefold(), item["rus"].casefold(), item["note"].casefold()))
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_qc_fingerprint(text: str, *, glossary_revision_value: str, qc_version: int = QC_VERSION) -> dict[str, Any]:
    # Собирает self-describing fingerprint, по которому периодический QC определяет stale-главы.
    return {
        "translation_hash": translation_hash(text),
        "glossary_revision": str(glossary_revision_value or ""),
        "qc_version": int(qc_version),
    }


def qc_is_current(qc: dict[str, Any], fingerprint: dict[str, Any]) -> bool:
    # Сравнивает сохранённый QC fingerprint с текущим source-of-truth без эвристик.
    saved = qc.get("_fingerprint") if isinstance(qc, dict) else None
    return isinstance(saved, dict) and all(saved.get(key) == value for key, value in fingerprint.items())


def attach_qc_fingerprint(qc: dict[str, Any], fingerprint: dict[str, Any]) -> dict[str, Any]:
    # Возвращает новую QC-запись с техническим fingerprint, не изменяя результат детекторов.
    out = dict(qc) if isinstance(qc, dict) else {}
    out["_fingerprint"] = dict(fingerprint)
    return out
