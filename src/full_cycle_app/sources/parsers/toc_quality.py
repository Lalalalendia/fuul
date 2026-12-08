from __future__ import annotations

from collections import defaultdict
import re
import unicodedata


_WS_RE = re.compile(r"\s+")


def normalize_source_toc_title(title: str) -> str:
    # Нормализует заголовок только для точного поиска дублей без изменения отображаемого текста.
    normalized = unicodedata.normalize("NFKC", str(title or "")).strip()
    return _WS_RE.sub(" ", normalized).casefold()


def analyze_source_toc_titles(entries: list[dict]) -> dict:
    # Находит одинаковые названия глав и аннотирует все затронутые строки TOC.
    rows = [dict(item) for item in (entries or []) if isinstance(item, dict)]
    groups: dict[str, list[int]] = defaultdict(list)
    for row_index, row in enumerate(rows):
        row.pop("duplicate_title_issue", None)
        row.pop("duplicate_title_group", None)
        signature = normalize_source_toc_title(str(row.get("chapter_title") or ""))
        if signature:
            groups[signature].append(row_index)

    issues: list[dict] = []
    affected_rows: set[int] = set()
    for row_indexes in groups.values():
        if len(row_indexes) <= 1:
            continue
        first_row = rows[row_indexes[0]]
        title = str(first_row.get("chapter_title") or "").strip()
        chapter_indexes = [int(rows[row].get("chapter_index") or row + 1) for row in row_indexes]
        chapter_text = ", ".join(f"#{index}" for index in chapter_indexes)
        message = f"Одинаковое название «{title}»: {chapter_text}"
        issue = {
            "type": "duplicate_title",
            "title": title,
            "rows": list(row_indexes),
            "chapter_indexes": chapter_indexes,
            "message": message,
        }
        issues.append(issue)
        for row_index in row_indexes:
            rows[row_index]["duplicate_title_issue"] = message
            rows[row_index]["duplicate_title_group"] = list(chapter_indexes)
            affected_rows.add(row_index)

    return {
        "entries": rows,
        "issues": issues,
        "issue_count": len(issues),
        "affected_rows": len(affected_rows),
        "checked_count": len(rows),
    }
