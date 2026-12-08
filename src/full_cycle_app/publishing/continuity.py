from __future__ import annotations

from full_cycle_app.sources.chapter_titles import classify_chapter_title, format_chapter_title_type
from full_cycle_app.sources.parsers.site_profiles import SiteParserProfileStore


def publish_gap_reason(entry: dict) -> str:
    # Объясняет, почему непубликованный TOC-элемент образует пропуск в текущей выкладке.
    translation_status = str(entry.get("translation_status") or "").strip()
    if translation_status == "failed":
        error = str(entry.get("translation_error") or "").strip()
        return f"ошибка перевода: {error}" if error else "ошибка перевода"
    if translation_status == "stale":
        return "перевод устарел"
    if str(entry.get("parse_status") or "").strip() != "saved":
        return "source не собран"
    if translation_status not in {"translated", "edited"} or int(entry.get("translated_text_len") or 0) <= 0:
        return "перевод не готов"
    return "не выбрана для текущей выкладки"


def analyze_publish_selection(entries: list[dict], chapter_indexes: list[int] | tuple[int, ...]) -> dict:
    # Находит непубликованные TOC-элементы, через которые текущий выбор сознательно или случайно перескакивает.
    rows = [dict(entry) for entry in entries if int(entry.get("chapter_index") or 0) > 0]
    rows.sort(key=lambda entry: int(entry.get("chapter_index") or 0))
    selected = {int(value) for value in chapter_indexes if int(value or 0) > 0}
    selected_positions = [position for position, entry in enumerate(rows) if int(entry.get("chapter_index") or 0) in selected]
    if not selected_positions:
        return {"broken": False, "gaps": [], "frontier_index": 0, "last_selected_index": 0}
    first_selected_position = min(selected_positions)
    last_selected_position = max(selected_positions)
    start_position = 0
    frontier_index = 0
    for position in range(first_selected_position - 1, -1, -1):
        entry = rows[position]
        if str(entry.get("publish_status") or "").strip() == "published":
            start_position = position + 1
            frontier_index = int(entry.get("chapter_index") or 0)
            break
    gaps = []
    title_rules = SiteParserProfileStore().load_title_rules()
    for entry in rows[start_position:last_selected_position + 1]:
        chapter_index = int(entry.get("chapter_index") or 0)
        if chapter_index in selected or str(entry.get("publish_status") or "").strip() == "published":
            continue
        chapter_title = str(entry.get("chapter_title") or "").strip()
        gap = {
            "chapter_index": chapter_index,
            "chapter_title": chapter_title,
            "reason": publish_gap_reason(entry),
        }
        classification = classify_chapter_title(chapter_title, title_rules)
        if classification.get("category") != "normal":
            gap["chapter_type"] = str(classification.get("category") or "")
            gap["chapter_type_label"] = format_chapter_title_type(str(classification.get("category") or ""))
        gaps.append(gap)
    return {
        "broken": bool(gaps),
        "gaps": gaps,
        "frontier_index": frontier_index,
        "last_selected_index": int(rows[last_selected_position].get("chapter_index") or 0),
    }


def format_publish_gap_summary(analysis: dict, *, limit: int = 8) -> str:
    # Форматирует короткий список пропущенных глав для предупреждения перед Rulate-выкладкой.
    gaps = [dict(item) for item in list(analysis.get("gaps") or []) if isinstance(item, dict)]
    lines = []
    for gap in gaps[:max(1, int(limit or 1))]:
        chapter_index = int(gap.get("chapter_index") or 0)
        title = str(gap.get("chapter_title") or "").strip()
        reason = str(gap.get("reason") or "пропущена").strip()
        type_label = str(gap.get("chapter_type_label") or "").strip()
        label = f"#{chapter_index}" + (f" — {title}" if title else "")
        if type_label:
            label = f"{label} [{type_label}]"
        lines.append(f"{label}: {reason}")
    if len(gaps) > len(lines):
        lines.append(f"… ещё {len(gaps) - len(lines)}")
    return "\n".join(lines)
