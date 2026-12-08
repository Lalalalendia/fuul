"""Deterministic, read-only planning for Erolate migration advertising."""
from __future__ import annotations

from full_cycle_app.erolate.core import (
    build_migration_notice, notice_hash, select_target_chapters,
)


def prepare_erolate_ad_tasks(project_store, erolate_store, link_id: int, *,
                             mode: str = "last_free", project_ids: set[int] | None = None,
                             force_refresh: bool = False) -> dict:
    link = erolate_store.get_link(link_id)
    if not link:
        raise ValueError("Не найдена связь аккаунтов")
    owner_id = int(link["rulate_account_id"])
    projects = {int(p["id"]): p for p in project_store.list_projects(account_id=owner_id)}
    matches = erolate_store.list_matches(link_id, active_only=True)
    pool = [
        {
            "book_id": int(m["book_id"]), "title": str(m["title"]),
            "cover_url": str(projects[int(m["project_id"])].get("cover_url") or ""),
        }
        for m in matches if int(m["project_id"]) in projects
    ]
    existing = erolate_store.get_ad_states(link_id)
    tasks, skipped = [], []
    for entry in matches:
        pid = int(entry["project_id"])
        if project_ids is not None and pid not in project_ids:
            continue
        owner = projects.get(pid)
        if not owner:
            skipped.append({"project_id": pid, "reason": "Книга больше не принадлежит выбранному Rulate-аккаунту"})
            continue
        try:
            choices = select_target_chapters(
                project_store.list_project_ad_chapter_targets(pid, mode="all"), mode
            )
        except (ValueError, TypeError) as exc:
            skipped.append({"project_id": pid, "reason": str(exc)})
            continue
        for chapter in choices:
            rid = int(chapter.get("rulate_chapter_id") or 0)
            url = str(chapter.get("chapter_url") or "").strip()
            if rid <= 0 or not url.startswith("https://tl.rulate.ru/book/"):
                skipped.append({"project_id": pid, "chapter_id": rid, "reason": "Некорректная ссылка на главу Rulate"})
                continue
            try:
                html, advertised_ids = build_migration_notice(
                    {"book_id": entry["book_id"]}, pool, max_books=4, seed_text=url,
                )
            except (ValueError, TypeError, KeyError) as exc:
                skipped.append({"project_id": pid, "chapter_id": rid, "reason": str(exc)})
                continue
            digest = notice_hash(html)
            states = [item for item in existing.get(pid, [])
                      if int(item["rulate_chapter_id"]) == rid]
            if not force_refresh and any(str(item["status"]) == "review" for item in states):
                skipped.append({"project_id": pid, "chapter_id": rid, "reason": "Неопределённая отправка: сначала сверить Rulate"})
                continue
            if not force_refresh and any(
                str(item["status"]) == "done"
                and int(item["erolate_book_id"]) == int(entry["book_id"])
                and str(item["html_hash"]) == digest
                for item in states
            ):
                skipped.append({"project_id": pid, "chapter_id": rid, "reason": "Реклама уже подтверждена и актуальна"})
                continue
            tasks.append({
                "link_id": int(link_id), "project_id": pid,
                "project_title": str(owner.get("title_ru") or ""),
                "erolate_book_id": int(entry["book_id"]), "chapter_id": rid,
                "chapter_title": str(chapter.get("chapter_title") or ""),
                "chapter_url": url, "html": html, "html_hash": digest,
                "advertised_book_ids": advertised_ids,
            })
    return {"link_id": int(link_id), "tasks": tasks, "skipped": skipped, "pool_size": len(pool)}
