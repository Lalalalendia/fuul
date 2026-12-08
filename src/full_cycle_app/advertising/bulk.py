from __future__ import annotations

"""Pure planning for manual advertising in first/last Rulate chapters.

No browser calls and no database writes occur here.  The caller explicitly
confirms the resulting list of remote chapter edits before starting a worker.
"""

from typing import Any

from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.advertising.policy import ad_pool_reason


def prepare_bulk_chapter_ads(
    store: Any,
    *,
    account_id: int,
    owner_project_ids: list[int] | tuple[int, ...],
    advertised_project_ids: list[int] | tuple[int, ...],
    position: str,
) -> dict[str, Any]:
    """Build one fragment edit per chosen owner book, without side effects.

    ``first`` and ``last`` refer to the Rulate TOC order, not to numeric
    chapter titles.  The ad is placed *inside* the selected chapter as a
    separate trailing fragment, preserving title, text and access settings.
    """
    aid = int(account_id or 0)
    if aid <= 0 or store.get_account(aid) is None:
        raise ValueError("Выберите действующий Rulate-аккаунт")
    mode = str(position or "").strip().lower()
    if mode not in {"first", "last"}:
        raise ValueError("Выберите первую или последнюю главу")
    owners = list(dict.fromkeys(int(pid) for pid in owner_project_ids if int(pid or 0) > 0))
    advertised = list(dict.fromkeys(int(pid) for pid in advertised_project_ids if int(pid or 0) > 0))
    if not owners:
        raise ValueError("Не выбраны книги для размещения рекламы")
    if not advertised:
        raise ValueError("Выберите книги, которые нужно рекламировать")
    if len(advertised) > 4:
        raise ValueError("В один рекламный блок помещается не более четырёх книг")

    by_id = {
        int(row["id"]): dict(row)
        for row in store.list_account_ad_pool_projects(aid)
    }
    advertising_books: list[dict[str, Any]] = []
    for pid in advertised:
        candidate = by_id.get(pid)
        if candidate is None:
            raise ValueError(f"Рекламируемая книга {pid} не принадлежит выбранному аккаунту")
        reason = ad_pool_reason(candidate, mode="all")
        if reason:
            raise ValueError(f"{candidate.get('title_ru') or pid}: {reason}")
        advertising_books.append(candidate)

    tasks: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for owner_id in owners:
        owner = store.get_project(owner_id)
        if owner is None or int(owner.get("account_id") or 0) != aid:
            raise ValueError(f"Книга размещения {owner_id} не принадлежит выбранному аккаунту")
        title = str(owner.get("title_ru") or f"Проект {owner_id}")
        if int(owner.get("rulate_book_id") or 0) <= 0:
            skipped.append({"project_id": owner_id, "title": title, "reason": "Нет Rulate ID"})
            continue
        # Exclude advertising a book in its own chapter even if both sets overlap.
        candidates = [book for book in advertising_books if int(book["id"]) != owner_id]
        if not candidates:
            skipped.append({"project_id": owner_id, "title": title, "reason": "Нельзя рекламировать книгу в самой себе"})
            continue
        chapters = store.list_project_ad_chapter_targets(owner_id, mode="all")
        if not chapters:
            skipped.append({"project_id": owner_id, "title": title, "reason": "Нет локального оглавления Rulate"})
            continue
        chapter = dict(chapters[0] if mode == "first" else chapters[-1])
        chapter_id = int(chapter.get("rulate_chapter_id") or 0)
        chapter_url = str(chapter.get("chapter_url") or "").strip()
        if chapter_id <= 0 or not chapter_url:
            skipped.append({"project_id": owner_id, "title": title, "reason": "Некорректная ссылка на главу"})
            continue
        # Keep the existing deterministic visual order and dedup/cover safeguards.
        ad_html, chosen = build_ad_block(candidates, seed_text=chapter_url, limit=4)
        if len(chosen) != len(candidates):
            skipped.append({"project_id": owner_id, "title": title, "reason": "Совпадающие или непригодные обложки рекламируемых книг"})
            continue
        if not ad_html or not chosen:
            skipped.append({"project_id": owner_id, "title": title, "reason": "Не удалось собрать рекламный блок"})
            continue
        tasks.append({
            **chapter,
            "owner_project_id": owner_id,
            "owner_project_title": title,
            "chapter_title": str(chapter.get("chapter_title") or f"Глава {chapter_id}"),
            "chapter_url": chapter_url,
            "ad_html": ad_html,
            "chosen_projects": chosen,
            "position": mode,
        })

    if not tasks:
        detail = "; ".join(f"{item['title']}: {item['reason']}" for item in skipped[:3])
        raise ValueError("Нет глав, в которые можно поставить рекламу" + (f": {detail}" if detail else ""))
    return {"tasks": tasks, "skipped": skipped, "position": mode, "account_id": aid}
