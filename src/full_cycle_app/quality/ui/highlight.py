from __future__ import annotations

import re
from typing import Iterable


_SYNTHETIC_KEYS = {
    "empty_body",
    "too_short",
    "title_num_mismatch",
    "overcompress",
    "too_long_paragraph",
    "too_many_short_lines",
    "duplicate_body",
    "len_outlier",
    "gap",
    "jump_back",
    "duplicate_num",
}


def _line_range(text: str, position: int) -> tuple[int, int] | None:
    # Возвращает диапазон непустой строки, содержащей позицию QC-проблемы.
    source = str(text or "")
    if not source:
        return None
    pos = max(0, min(int(position or 0), len(source) - 1))
    start = source.rfind("\n", 0, pos + 1) + 1
    end = source.find("\n", pos)
    if end < 0:
        end = len(source)
    while start < end and source[start].isspace():
        start += 1
    while end > start and source[end - 1].isspace():
        end -= 1
    if end <= start:
        return (pos, min(len(source), pos + 1))
    return (start, end)


def _find_excerpt_range(target_text: str, excerpt: str) -> tuple[int, int] | None:
    # Ищет QC-фрагмент в редакторе с мягкой нормализацией пробелов и возвращает всю строку.
    target = str(target_text or "")
    needle = str(excerpt or "").strip()
    if not target or not needle:
        return None
    direct = target.find(needle)
    if direct >= 0:
        return _line_range(target, direct)
    compact = re.sub(r"\s+", " ", needle).strip()
    if len(compact) < 8:
        return None
    prefix = compact[: min(80, len(compact))]
    pattern = re.compile(re.escape(prefix).replace(r"\ ", r"\s+"), re.IGNORECASE)
    match = pattern.search(target)
    if match is None:
        return None
    return _line_range(target, match.start())


def qc_highlight_ranges(target_text: str, qc_body: str, issues: Iterable[dict]) -> list[tuple[int, int]]:
    # Преобразует локальные QC-проблемы в постоянные диапазоны подсветки строк редактора.
    target = str(target_text or "")
    body = str(qc_body or "")
    ranges: set[tuple[int, int]] = set()
    for raw in issues or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or "").strip()
        found: tuple[int, int] | None = None
        pos = raw.get("pos")
        if isinstance(pos, int) and body:
            body_range = _line_range(body, pos)
            if body_range is not None:
                excerpt = body[body_range[0] : body_range[1]].strip()
                found = _find_excerpt_range(target, excerpt)
        if found is None and key not in _SYNTHETIC_KEYS:
            found = _find_excerpt_range(target, str(raw.get("hit") or ""))
        if found is not None and found[1] > found[0]:
            ranges.add(found)
    return sorted(ranges)
