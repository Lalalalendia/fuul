from __future__ import annotations


def working_source_length(entry: dict) -> int:
    # Same authority order as epub_bridge.working_source_text, but using lightweight metadata only.
    if str(entry.get("edited_at") or "").strip():
        return max(0, int(entry.get("edited_text_len") or 0))
    normalized_len = max(0, int(entry.get("normalized_text_len") or 0))
    if normalized_len > 0:
        return normalized_len
    return max(0, int(entry.get("working_text_len") or entry.get("text_len") or 0))


def is_collected_translation_source(entry: dict) -> bool:
    # Считает доступной для перевода только реально сохранённую непустую source-главу.
    return (
        int(entry.get("chapter_index") or 0) > 0
        and str(entry.get("parse_status") or "").strip() == "saved"
        and working_source_length(entry) > 0
    )


def selectable_translation_entries(entries: list[dict]) -> list[dict]:
    # Отбирает для translation picker только собранные source-главы, сохраняя порядок chapter_index.
    return sorted(
        (dict(entry) for entry in entries if is_collected_translation_source(entry)),
        key=lambda entry: int(entry.get("chapter_index") or 0),
    )


def is_retryable_translation_error(entry: dict) -> bool:
    # Возвращает True только для глав, где текущий перевод явно сломан и пользователь ожидает повторного прогона.
    status = str(entry.get("translation_status") or "").strip()
    quality = str(entry.get("translation_quality_status") or "").strip()
    return status == "failed" or quality in {"rejected", "error"}


def retryable_translation_error_indexes(entries: list[dict]) -> list[int]:
    # Ограничивает retry только собранными source-главами с ошибочным переводом/QC error.
    return [
        int(entry.get("chapter_index") or 0)
        for entry in selectable_translation_entries(entries)
        if is_retryable_translation_error(entry)
    ]


def missing_translation_indexes(entries: list[dict]) -> list[int]:
    # Возвращает все пропуски в числовом диапазоне TOC, включая несобранные и отсутствующие в TOC индексы.
    toc_indexes = sorted({int(entry.get("chapter_index") or 0) for entry in entries if int(entry.get("chapter_index") or 0) > 0})
    if not toc_indexes:
        return []
    collected = {
        int(entry.get("chapter_index") or 0)
        for entry in entries
        if is_collected_translation_source(entry)
    }
    return [chapter_index for chapter_index in range(toc_indexes[0], toc_indexes[-1] + 1) if chapter_index not in collected]


def format_chapter_ranges(indexes: list[int]) -> str:
    # Сжимает список номеров глав в читаемые диапазоны вида #3, #7–9, #14.
    values = sorted({int(value) for value in indexes if int(value or 0) > 0})
    if not values:
        return ""
    ranges: list[str] = []
    start = previous = values[0]
    for value in values[1:]:
        if value == previous + 1:
            previous = value
            continue
        ranges.append(f"#{start}" if start == previous else f"#{start}–{previous}")
        start = previous = value
    ranges.append(f"#{start}" if start == previous else f"#{start}–{previous}")
    return ", ".join(ranges)
