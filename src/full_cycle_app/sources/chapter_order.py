from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart


@dataclass(frozen=True, slots=True)
class ChapterSequenceAnalysis:
    parsed_count: int
    total_count: int
    numbers: tuple[int, ...]
    is_strictly_increasing: bool
    is_unique: bool
    is_contiguous: bool
    has_high_confidence_order_violation: bool
    safe_reorder: bool


def _entry_title(entry: Mapping[str, object]) -> str:
    return str(entry.get("title") or entry.get("chapter_title") or "").strip()


def analyze_numbered_chapter_sequence(entries: Sequence[Mapping[str, object]]) -> ChapterSequenceAnalysis:
    """Classify how safely source-title numbers can act as an order authority.

    High-confidence order violation requires every row to expose a positive chapter number,
    all numbers to be unique, and the sequence to contain an inversion.  This is safe enough
    for a translation preflight block even when only a gapped subset has been collected.

    Automatic reordering is narrower: in addition, the numeric set must be contiguous.  That
    covers a pure permutation caused by a broken TOC/spine while refusing volume resets,
    duplicate numbers, side stories, mixed numbered/non-numbered books, and ambiguous gaps.
    """
    rows = list(entries or [])
    numbers: list[int] = []
    parsed_count = 0
    for entry in rows:
        number = extract_chapter_number_smart(_entry_title(entry))
        if number is None or int(number) <= 0:
            numbers.append(-1)
            continue
        parsed_count += 1
        numbers.append(int(number))

    parsed_numbers = [value for value in numbers if value > 0]
    is_unique = len(parsed_numbers) == len(set(parsed_numbers))
    increasing = all(left < right for left, right in zip(parsed_numbers, parsed_numbers[1:]))
    sorted_numbers = sorted(parsed_numbers)
    is_contiguous = bool(sorted_numbers) and sorted_numbers == list(range(sorted_numbers[0], sorted_numbers[-1] + 1))
    high_confidence_violation = (
        len(rows) >= 2
        and parsed_count == len(rows)
        and is_unique
        and not increasing
    )
    safe_reorder = len(rows) >= 3 and high_confidence_violation and is_contiguous
    return ChapterSequenceAnalysis(
        parsed_count=parsed_count,
        total_count=len(rows),
        numbers=tuple(numbers),
        is_strictly_increasing=increasing,
        is_unique=is_unique,
        is_contiguous=is_contiguous,
        has_high_confidence_order_violation=high_confidence_violation,
        safe_reorder=safe_reorder,
    )


def canonicalize_numbered_chapter_sequence(entries: Iterable[Mapping[str, object]]) -> tuple[list[dict], ChapterSequenceAnalysis]:
    """Repair only a provable contiguous numeric permutation; otherwise preserve source order."""
    rows = [dict(entry) for entry in (entries or [])]
    analysis = analyze_numbered_chapter_sequence(rows)
    if not analysis.safe_reorder:
        return rows, analysis
    rows.sort(key=lambda entry: int(extract_chapter_number_smart(_entry_title(entry)) or 0))
    return rows, analysis


def source_sequence_error(entries: Sequence[Mapping[str, object]]) -> str:
    """Return a fail-closed translation preflight message for a high-confidence inversion."""
    analysis = analyze_numbered_chapter_sequence(entries)
    if not analysis.has_high_confidence_order_violation:
        return ""
    pairs: list[str] = []
    for position, entry in enumerate(entries, start=1):
        chapter_index = int(entry.get("chapter_index") or position)
        title_number = extract_chapter_number_smart(_entry_title(entry))
        if title_number is not None and int(title_number) != chapter_index:
            pairs.append(f"#{chapter_index}->глава {int(title_number)}")
        if len(pairs) >= 8:
            break
    sample = ", ".join(pairs) or "нарушен числовой порядок заголовков"
    return (
        "Нарушен порядок source-глав: обнаружена перестановка уникальных числовых заголовков "
        f"({sample}). Перевод остановлен до исправления TOC/source order."
    )
