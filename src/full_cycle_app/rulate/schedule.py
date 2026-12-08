from __future__ import annotations

import re
from datetime import datetime


_RU_MONTHS = {
    "янв": 1, "январ": 1,
    "фев": 2, "феврал": 2,
    "мар": 3, "март": 3,
    "апр": 4, "апрел": 4,
    "май": 5, "мая": 5,
    "июн": 6, "июня": 6,
    "июл": 7, "июля": 7,
    "авг": 8, "август": 8,
    "сен": 9, "сент": 9, "сентябр": 9,
    "окт": 10, "октябр": 10,
    "ноя": 11, "ноябр": 11,
    "дек": 12, "декабр": 12,
}


def parse_rulate_schedule_text(text: str, *, now: datetime | None = None) -> str:
    """Parse Rulate's visible delayed-publication date into a local ISO timestamp."""
    raw = re.sub(r"\s+", " ", str(text or "")).strip().lower().replace("ё", "е")
    if not raw:
        return ""
    month_names = "|".join(sorted((re.escape(key) for key in _RU_MONTHS), key=len, reverse=True))
    match = re.search(
        rf"\b(\d{{1,2}})\s+({month_names})[а-я]*[.,]?"
        r"(?:\s+(\d{4}))?"
        r"(?:\s*(?:в|,)\s*(\d{1,2})(?::(\d{2}))?\s*(?:ч|час(?:а|ов)?)?)?\b",
        raw,
        flags=re.IGNORECASE,
    )
    if not match:
        return ""
    day = int(match.group(1))
    month_token = match.group(2).lower()
    month = next((value for stem, value in _RU_MONTHS.items() if month_token.startswith(stem)), 0)
    if month <= 0:
        return ""
    current = now or datetime.now()
    explicit_year = int(match.group(3)) if match.group(3) else 0
    year = explicit_year or current.year
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    try:
        candidate = datetime(year, month, day, hour, minute)
    except ValueError:
        return ""
    if not explicit_year and candidate < current:
        try:
            candidate = candidate.replace(year=year + 1)
        except ValueError:
            return ""
    return candidate.isoformat(timespec="minutes")
