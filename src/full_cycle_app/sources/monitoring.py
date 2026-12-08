from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit


SUCCESS_JITTER_MINUTES = 15
FAILURE_BACKOFF_MINUTES = (30, 60, 180, 360, 720, 1440)
PREF_ENABLED = "source_monitor.enabled"
PREF_INTERVAL_HOURS = "source_monitor.interval_hours"
PREF_BATCH_SIZE = "source_monitor.batch_size"


@dataclass(frozen=True)
class TocSnapshot:
    identities: frozenset[str]
    ordered_identities: tuple[str, ...]
    digest: str
    count: int


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(value: datetime | None = None) -> str:
    dt = value or utc_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def chapter_url_identity(value: str) -> str:
    """Stable chapter identity without the book-specific URL collapsing used for source books."""
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return text.casefold()
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = str(parsed.query or "").strip()
    return f"{host}{path}?{query}" if query else f"{host}{path}"



def toc_entries_for_storage(entries: list[dict]) -> list[dict[str, str]]:
    """Mirror the Chinese TOC store's conservative URL/title de-duplication without writing anything."""
    prepared: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    last_title_norm = ""
    for row in entries or []:
        title = str(row.get("chapter_title") or row.get("title") or "").strip()
        url = str(row.get("chapter_url") or row.get("url") or "").strip()
        if not title or not url or url in seen_urls:
            continue
        title_norm = re.sub(r"\s+", "", title.casefold())
        title_norm = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`|/\\]+", "", title_norm).strip()
        if title_norm and title_norm == last_title_norm:
            seen_urls.add(url)
            continue
        seen_urls.add(url)
        last_title_norm = title_norm
        prepared.append({"title": title, "url": url})
    return prepared

def toc_snapshot(entries: list[dict]) -> TocSnapshot:
    ordered: list[str] = []
    seen: set[str] = set()
    for row in entries or []:
        identity = chapter_url_identity(str(row.get("chapter_url") or row.get("url") or ""))
        if not identity or identity in seen:
            continue
        seen.add(identity)
        ordered.append(identity)
    ordered_identities = tuple(ordered)
    payload = "\n".join(ordered_identities).encode("utf-8")
    return TocSnapshot(
        identities=frozenset(ordered_identities),
        ordered_identities=ordered_identities,
        digest=hashlib.sha256(payload).hexdigest() if ordered_identities else "",
        count=len(ordered_identities),
    )


def is_append_only_toc(before: TocSnapshot, after: TocSnapshot) -> bool:
    """True when the remote TOC preserves every old chapter in the same position and only appends."""
    old = before.ordered_identities
    new = after.ordered_identities
    if len(new) < len(old):
        return False
    return new[: len(old)] == old


def detected_new_chapter_count(
    before: TocSnapshot,
    after: TocSnapshot,
    *,
    previous_toc_count: int = 0,
    current_toc_count: int = 0,
) -> int:
    # URL identity is authoritative. Count delta is only a fallback for legacy rows whose old TOC was unavailable.
    if before.identities:
        return len(after.identities.difference(before.identities))
    return max(0, int(current_toc_count or 0) - int(previous_toc_count or 0))


def _stable_jitter_seconds(source_id: int, now: datetime, max_minutes: int = SUCCESS_JITTER_MINUTES) -> int:
    span = max(0, int(max_minutes or 0) * 60)
    if span <= 0:
        return 0
    bucket = int(now.timestamp()) // max(1, 6 * 60 * 60)
    seed = hashlib.sha256(f"{int(source_id or 0)}:{bucket}".encode("ascii")).digest()
    raw = int.from_bytes(seed[:4], "big")
    return (raw % (span * 2 + 1)) - span


def success_next_check_at(source_id: int, interval_hours: int, *, now: datetime | None = None) -> str:
    current = now or utc_now()
    hours = max(1, int(interval_hours or 6))
    jitter = _stable_jitter_seconds(source_id, current)
    # Never schedule closer than 15 minutes even if a future UI option lowers the interval.
    due = current + timedelta(hours=hours, seconds=jitter)
    minimum = current + timedelta(minutes=15)
    return utc_iso(max(due, minimum))


def failure_next_check_at(consecutive_errors: int, *, now: datetime | None = None) -> str:
    current = now or utc_now()
    failures = max(1, int(consecutive_errors or 1))
    minutes = FAILURE_BACKOFF_MINUTES[min(failures - 1, len(FAILURE_BACKOFF_MINUTES) - 1)]
    return utc_iso(current + timedelta(minutes=minutes))


__all__ = [
    "FAILURE_BACKOFF_MINUTES",
    "PREF_BATCH_SIZE",
    "PREF_ENABLED",
    "PREF_INTERVAL_HOURS",
    "SUCCESS_JITTER_MINUTES",
    "TocSnapshot",
    "chapter_url_identity",
    "detected_new_chapter_count",
    "failure_next_check_at",
    "is_append_only_toc",
    "success_next_check_at",
    "toc_entries_for_storage",
    "toc_snapshot",
    "utc_iso",
    "utc_now",
]
