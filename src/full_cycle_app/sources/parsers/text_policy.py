from __future__ import annotations

from typing import Any


def configured_short_text_warning_len(selectors: Any, default: int = 0) -> int:
    """Return the configured short-text warning threshold, preserving an explicit zero."""
    if selectors is None:
        raw = default
    elif isinstance(selectors, dict):
        raw = selectors.get("min_text_len", default)
    else:
        raw = getattr(selectors, "min_text_len", default)
    if raw is None:
        raw = default
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return max(0, int(default or 0))


def chapter_text_is_present(text: object) -> bool:
    """A chapter is valid for length purposes when its extracted body is non-empty."""
    return bool(str(text or "").strip())


def is_short_chapter_text(text: object, selectors: Any, default: int = 0) -> bool:
    """Report short non-empty text without turning it into a parse failure."""
    body = str(text or "").strip()
    threshold = configured_short_text_warning_len(selectors, default=default)
    return bool(body) and threshold > 0 and len(body) < threshold
