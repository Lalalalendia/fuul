from __future__ import annotations

from collections import Counter
import re


def analyze_rulate_toc_numbering(entries: list[dict]) -> dict:
    """Annotate ordinary numbered Rulate chapters with continuity problems.

    Special/non-numbered rows are ignored. The check follows Rulate TOC order and
    reports gaps, duplicates and backwards jumps between ordinary ``Глава N`` rows.
    """
    rows = [dict(item) for item in (entries or []) if isinstance(item, dict)]
    issues: list[dict] = []
    by_row: dict[int, list[str]] = {}
    numbered: list[tuple[int, int]] = []

    for row_index, row in enumerate(rows):
        value = row.get("chapter_number")
        if value is None:
            title = str(row.get("chapter_title") or "").strip()
            if re.match(r"^\s*глава\b", title, flags=re.IGNORECASE):
                message = f"Не удалось распознать номер в заголовке: {title or 'Глава'}"
                issues.append({"type": "malformed", "row": row_index, "message": message})
                by_row.setdefault(row_index, []).append(message)
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        numbered.append((row_index, number))

    first_row_for_number: dict[int, int] = {}
    previous_row = None
    previous_number = None
    for row_index, number in numbered:
        if number in first_row_for_number:
            first_row = first_row_for_number[number]
            message = f"Дубликат номера главы {number}"
            issues.append({"type": "duplicate", "row": row_index, "number": number, "message": message})
            by_row.setdefault(row_index, []).append(message)
            by_row.setdefault(first_row, []).append(message)
        else:
            first_row_for_number[number] = row_index

        if previous_number is not None:
            if number > previous_number + 1:
                missing_from = previous_number + 1
                missing_to = number - 1
                missing_text = str(missing_from) if missing_from == missing_to else f"{missing_from}–{missing_to}"
                message = f"Пропуск нумерации: после {previous_number} идёт {number}; отсутствует {missing_text}"
                issues.append({
                    "type": "gap",
                    "row": row_index,
                    "previous_row": previous_row,
                    "from": previous_number,
                    "to": number,
                    "missing_from": missing_from,
                    "missing_to": missing_to,
                    "message": message,
                })
                by_row.setdefault(row_index, []).append(message)
            elif number < previous_number:
                message = f"Нумерация идёт назад: {previous_number} → {number}"
                issues.append({
                    "type": "backwards",
                    "row": row_index,
                    "previous_row": previous_row,
                    "from": previous_number,
                    "to": number,
                    "message": message,
                })
                by_row.setdefault(row_index, []).append(message)
        previous_row = row_index
        previous_number = number

    for row_index, messages in by_row.items():
        rows[row_index]["numbering_issue"] = "\n".join(dict.fromkeys(messages))
        rows[row_index]["numbering_severity"] = "error"

    counts = Counter(issue["type"] for issue in issues)
    return {
        "entries": rows,
        "issues": issues,
        "issue_count": len(issues),
        "affected_rows": len(by_row),
        "numbered_count": len(numbered),
        "counts": dict(counts),
    }
