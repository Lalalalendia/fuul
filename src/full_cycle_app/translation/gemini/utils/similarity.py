# -*- coding: utf-8 -*-
"""Fast fuzzy-similarity primitives with a stdlib fallback.

RapidFuzz is the primary backend.  The fallback deliberately keeps this module
usable when a source overlay is copied into an existing venv before dependencies
are reinstalled.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

try:
    from rapidfuzz import fuzz as _rapidfuzz
except ImportError:  # pragma: no cover - exercised only in legacy environments
    _rapidfuzz = None

FUZZY_BACKEND = "rapidfuzz" if _rapidfuzz is not None else "difflib"
_TOKEN_CLEAN_RE = re.compile(r"[^\w]+", flags=re.UNICODE)


def similarity_ratio(left: str, right: str) -> float:
    """Return a normalized similarity score in the inclusive 0..1 range."""
    a = str(left or "")
    b = str(right or "")
    if a == b:
        return 1.0
    if _rapidfuzz is not None:
        return float(_rapidfuzz.ratio(a, b)) / 100.0
    return SequenceMatcher(None, a, b).ratio()


def token_set_ratio(left: str, right: str) -> float:
    """Return token-set similarity in the inclusive 0..100 range."""
    a = str(left or "")
    b = str(right or "")
    if _rapidfuzz is not None:
        return float(_rapidfuzz.token_set_ratio(a, b))

    # FuzzyWuzzy-compatible shape without importing fuzzywuzzy (and therefore
    # without its slow-backend warning).  Production installs use RapidFuzz.
    tokens_a = set(_TOKEN_CLEAN_RE.sub(" ", a.casefold()).split())
    tokens_b = set(_TOKEN_CLEAN_RE.sub(" ", b.casefold()).split())
    intersection = tokens_a & tokens_b
    only_a = tokens_a - intersection
    only_b = tokens_b - intersection
    sorted_intersection = " ".join(sorted(intersection))
    combined_a = " ".join(part for part in (sorted_intersection, " ".join(sorted(only_a))) if part)
    combined_b = " ".join(part for part in (sorted_intersection, " ".join(sorted(only_b))) if part)
    return 100.0 * max(
        similarity_ratio(sorted_intersection, combined_a),
        similarity_ratio(sorted_intersection, combined_b),
        similarity_ratio(combined_a, combined_b),
    )
