"""Export a faithful local Boosty ledger without claiming remote synchronization."""
from __future__ import annotations

import csv
from pathlib import Path


FIELDS = (
    "Книга", "Аккаунт Rulate", "Rulate ID", "Готовых глав", "Не подтверждено на Boosty", "Часть",
    "Главы", "Заголовок", "Статус", "Дата", "Ссылка на Boosty",
    "Источник", "Подтверждение", "Ошибка / комментарий",
)


def export_boosty_ledger_csv(store, destination: str | Path, *, rulate_account_id: int | None = None,
                            account_id: int | None = None) -> int:
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, delimiter=";")
        writer.writeheader()
        # account_id is a legacy parameter; it never filters out Rulate owners.
        books = store.list_boosty_book_summaries(rulate_account_id)
        for book in books:
            pid = int(book["project_id"])
            detail = store.get_boosty_book_detail(pid)
            base = {
                "Книга": book["title"], "Аккаунт Rulate": book["rulate_account"],
                "Rulate ID": book["rulate_book_id"],
                "Готовых глав": len(detail["ready"]),
                "Не подтверждено на Boosty": len(detail["not_on_boosty"]),
            }
            rows = []
            for post in detail["post_rows"]:
                status = str(post.get("status") or "")
                method = str(post.get("confirmation_method") or "")
                if status in {"published", "scheduled"} and not method:
                    status += " (старый статус, требует проверки)"
                rows.append({
                    "Часть": post.get("part_number") or "",
                    "Главы": f"{post.get('first_chapter_index')}–{post.get('last_chapter_index')}",
                    "Заголовок": post.get("title") or "",
                    "Статус": status,
                    "Дата": post.get("scheduled_at") or "",
                    "Ссылка на Boosty": post.get("remote_url") or "",
                    "Источник": "Программа",
                    "Подтверждение": post.get("confirmation_method") or "не подтверждено",
                    "Ошибка / комментарий": post.get("last_error") or "",
                })
            for post in detail["external_rows"]:
                rows.append({
                    "Часть": post.get("part_number") or "",
                    "Главы": f"{post.get('first_chapter_index')}–{post.get('last_chapter_index')}",
                    "Заголовок": post.get("title") or "",
                    "Статус": post.get("publication_state") or "",
                    "Дата": post.get("scheduled_at") or "",
                    "Ссылка на Boosty": post.get("remote_url") or "",
                    "Источник": "Добавлено вручную",
                    "Подтверждение": post.get("confirmation_status") or "не подтверждено",
                    "Ошибка / комментарий": post.get("notes") or "",
                })
            for item in rows or [{}]:
                writer.writerow({**base, **item})
                count += 1
    return count
