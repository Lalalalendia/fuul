from __future__ import annotations

from typing import Any

import requests


MODELS_LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def _model_id(raw: dict[str, Any]) -> str:
    value = str(raw.get("baseModelId") or raw.get("name") or "").strip()
    if value.startswith("models/"):
        value = value.split("/", 1)[1]
    return value


def _supports_generate_content(raw: dict[str, Any]) -> bool:
    methods = raw.get("supportedGenerationMethods")
    if methods is None:
        methods = raw.get("supportedActions")
    return any(str(value or "").strip().lower() == "generatecontent" for value in (methods or []))


def discover_gemini_models(api_key: str, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    """Reads all models visible to one Gemini credential and keeps generateContent models.

    The API key is sent only in x-goog-api-key, matching the application's normal Gemini
    transport policy. Pagination is followed until the provider stops returning a token.
    """
    key = str(api_key or "").strip()
    if not key:
        raise ValueError("Gemini API key is empty")
    headers = {"Accept": "application/json", "x-goog-api-key": key}
    params: dict[str, Any] = {"pageSize": 1000}
    discovered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    while True:
        response = requests.get(MODELS_LIST_URL, headers=headers, params=params, timeout=float(timeout))
        response.raise_for_status()
        payload = response.json()
        for raw in payload.get("models") or []:
            if not isinstance(raw, dict) or not _supports_generate_content(raw):
                continue
            model_id = _model_id(raw)
            if not model_id or model_id in seen_ids:
                continue
            seen_ids.add(model_id)
            normalized = dict(raw)
            normalized["id"] = model_id
            discovered.append(normalized)
        page_token = str(payload.get("nextPageToken") or "").strip()
        if not page_token:
            break
        params["pageToken"] = page_token
    return discovered
