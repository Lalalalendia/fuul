from __future__ import annotations

from urllib.parse import urlparse

from full_cycle_app.sources.urls import normalize_source_url


def normalize_alt_titles(values) -> list[str]:
    """Normalize alternative titles while preserving page order and removing duplicates."""
    out: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        text = " ".join(str(value or "").split()).strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def source_domain(source_url: str) -> str:
    parsed = urlparse(str(source_url or "").strip())
    host = str(parsed.netloc or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def sort_projects_by_rulate_id_desc(projects: list[dict]) -> list[dict]:
    """Scan newest Rulate books first, exactly as requested by the source discovery workflow."""
    return sorted(
        [dict(item) for item in projects if int(item.get("rulate_book_id") or 0) > 0],
        key=lambda item: (int(item.get("rulate_book_id") or 0), int(item.get("id") or 0)),
        reverse=True,
    )
