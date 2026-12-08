from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

# Google AI Studio currently issues two Gemini Developer API credential shapes:
#   * legacy/standard traffic keys: AIza + 35 URL-safe chars (39 total)
#   * authorization keys:          AQ. + a longer URL-safe token
# Google documents both key types but does not publish a fixed AQ token length.  We therefore
# keep the exact legacy validator and use a conservative floor for AQ auth keys.  The native
# Gemini REST transport sends both through x-goog-api-key; provider response is the final
# authority for whether a structurally plausible credential is actually usable.
_STANDARD_KEY_RE = re.compile(r"AIza[A-Za-z0-9_-]{35}")
_STANDARD_KEY_FULL_RE = re.compile(r"AIza[A-Za-z0-9_-]{35}\Z")
_STANDARD_KEY_LIKE_RE = re.compile(r"AIza[A-Za-z0-9_-]*")

_AUTH_KEY_MIN_BODY = 40
_AUTH_KEY_MAX_BODY = 256
_AUTH_KEY_RE = re.compile(rf"AQ\.[A-Za-z0-9_-]{{{_AUTH_KEY_MIN_BODY},{_AUTH_KEY_MAX_BODY}}}")
_AUTH_KEY_FULL_RE = re.compile(rf"AQ\.[A-Za-z0-9_-]{{{_AUTH_KEY_MIN_BODY},{_AUTH_KEY_MAX_BODY}}}\Z")
_AUTH_KEY_LIKE_RE = re.compile(r"AQ\.[A-Za-z0-9_-]*")

_ENV_ASSIGNMENT_RE = re.compile(
    r"(?i)(?:^|[\s,;])(?:export\s+)?(?:API_KEY|GEMINI_API_KEY|GOOGLE_API_KEY)\s*=\s*([^\s,;]+)"
)
_ENV_NAME_RE = re.compile(r"(?i)\b(?:export\s+)?(?:API_KEY|GEMINI_API_KEY|GOOGLE_API_KEY)\b\s*=?")


@dataclass(frozen=True)
class GeminiKeyParseResult:
    keys: tuple[str, ...]
    duplicate_count: int = 0
    invalid_candidate_count: int = 0
    ignored_text: bool = False


def _strip_wrapping(value: object) -> str:
    return str(value or "").strip().strip('"\'`')


def gemini_api_key_kind(value: object) -> str | None:
    """Return ``standard``/``authorization`` for supported Gemini key shapes."""
    key = _strip_wrapping(value)
    if _STANDARD_KEY_FULL_RE.fullmatch(key):
        return "standard"
    if _AUTH_KEY_FULL_RE.fullmatch(key):
        return "authorization"
    return None


def is_valid_gemini_api_key(value: object) -> bool:
    """Structural gate only; real provider authentication remains authoritative."""
    return gemini_api_key_kind(value) is not None


def filter_valid_api_keys(values: Iterable[object], provider_id: str = "gemini") -> list[str]:
    """Normalize/deduplicate keys and reject obvious garbage at the storage/runtime boundary."""
    provider = str(provider_id or "").strip().lower()
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        key = _strip_wrapping(raw)
        if not key or key in seen:
            continue
        if provider == "gemini" and not is_valid_gemini_api_key(key):
            continue
        seen.add(key)
        result.append(key)
    return result


def _iter_structural_matches(text: str):
    # Standard keys have a fixed length and are intentionally boundary-free, so a key can be
    # recovered even from garbage glued directly before/after it. AQ keys have no published
    # fixed length; they are therefore captured as the complete URL-safe token after AQ.
    matches = []
    matches.extend((m.start(), m.group(0)) for m in _STANDARD_KEY_RE.finditer(text))
    matches.extend((m.start(), m.group(0)) for m in _AUTH_KEY_RE.finditer(text))
    matches.sort(key=lambda item: item[0])
    return matches


def parse_gemini_api_key_text(content: str) -> GeminiKeyParseResult:
    """Extract standard ``AIza…`` and authorization ``AQ.…`` keys from arbitrary pasted text.

    AIza extraction remains fixed-window/boundary-free.  AQ keys are variable-length according to
    current public documentation, so extraction consumes the URL-safe AQ token until a delimiter.
    JSON, logs, URLs, shell output and .env assignments are therefore supported without treating
    unrelated prose as credentials.
    """
    text = str(content or "")
    matches = _iter_structural_matches(text)

    keys: list[str] = []
    seen: set[str] = set()
    duplicate_count = 0
    for _, key in matches:
        if key in seen:
            duplicate_count += 1
            continue
        seen.add(key)
        keys.append(key)

    invalid_values: set[str] = set()
    for pattern, minimum_length in (
        (_STANDARD_KEY_LIKE_RE, 39),
        (_AUTH_KEY_LIKE_RE, len("AQ.") + _AUTH_KEY_MIN_BODY),
    ):
        for match in pattern.finditer(text):
            candidate = _strip_wrapping(match.group(0))
            if candidate and len(candidate) < minimum_length:
                invalid_values.add(candidate)
    for match in _ENV_ASSIGNMENT_RE.finditer(text):
        candidate = _strip_wrapping(match.group(1))
        if candidate and not is_valid_gemini_api_key(candidate):
            invalid_values.add(candidate)

    residue = text
    for _, key in reversed(matches):
        # ``str.replace`` is sufficient for a UI hint and also removes duplicates.
        residue = residue.replace(key, "")
    residue = _ENV_NAME_RE.sub("", residue)
    residue = re.sub(r"[\s,;:=\[\]{}()<>\"'`]+", "", residue)
    ignored_text = bool(residue)

    return GeminiKeyParseResult(
        keys=tuple(keys),
        duplicate_count=duplicate_count,
        invalid_candidate_count=len(invalid_values),
        ignored_text=ignored_text,
    )
