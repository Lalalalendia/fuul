from __future__ import annotations

from typing import Any, Mapping


def advertising_title(project: Mapping[str, Any]) -> str:
    """A local advertising label never replaces the book's actual title."""
    return str(project.get("ad_title") or "").strip() or str(project.get("title_ru") or "").strip()


def ad_pool_reason(
    project: Mapping[str, Any],
    *,
    mode: str = "all",
    min_book_id: int = 0,
    require_cover: bool = True,
) -> str:
    """Single membership rule for publication, maintenance and the live preview."""
    if int(project.get("rulate_book_id") or 0) <= 0 or not str(project.get("title_ru") or "").strip():
        return "Нет ID или названия"
    if bool(project.get("ads_excluded")):
        return "Исключена из всей рекламы"
    if mode == "new":
        if bool(project.get("ads_new_excluded")):
            return "Убрана из новых книг"
        by_id = min_book_id > 0 and int(project.get("rulate_book_id") or 0) >= min_book_id
        if not (by_id or bool(project.get("ads_is_new"))):
            return "Нет тега «новая»" if min_book_id <= 0 else "Ниже порога, без тега"
    elif mode != "all":
        return "Неизвестный режим пула"
    if require_cover and not str(project.get("cover_url") or "").strip():
        return "Ожидает обложку"
    return ""
