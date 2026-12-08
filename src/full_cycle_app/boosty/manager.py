"""Persistent per-book Boosty publishing ledger.

Local evidence is deliberately distinguished from a verified remote publication.
Never infer that a post exists solely from the planned date or a browser redirect.
"""
from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

from full_cycle_app.projects.listing import project_translation_in_progress

_POST_ID = re.compile(r"[a-z0-9][a-z0-9-]{9,100}", re.I)


def canonical_boosty_post_url(value: str, *, creator_slug: str = "") -> str:
    """Accept actual post permalinks only, never login, new-post or foreign URLs."""
    raw = str(value or "").strip()
    try:
        parsed = urlsplit(raw)
        hostname = (parsed.hostname or "").lower()
        path = [part for part in parsed.path.split("/") if part]
        if (
            parsed.scheme.lower() != "https"
            or hostname not in {"boosty.to", "www.boosty.to"}
            or parsed.username or parsed.password or parsed.port
            or len(path) != 3 or path[1].lower() != "posts"
            or not _POST_ID.fullmatch(path[2])
        ):
            raise ValueError
        slug = str(creator_slug or "").strip().strip("/")
        if slug and path[0].casefold() != slug.casefold():
            raise ValueError("Ссылка относится к другому автору Boosty")
        return urlunsplit(("https", "boosty.to", "/" + "/".join(path), "", ""))
    except ValueError as exc:
        if "другому автору" in str(exc):
            raise
        raise ValueError("Нужна ссылка вида https://boosty.to/автор/posts/идентификатор") from exc


def compact_chapter_ranges(values: Iterable[int]) -> str:
    chapters = sorted({int(value) for value in values if int(value) > 0})
    if not chapters:
        return "—"
    ranges: list[str] = []
    start = last = chapters[0]
    for current in chapters[1:]:
        if current == last + 1:
            last = current
            continue
        ranges.append(str(start) if start == last else f"{start}–{last}")
        start = last = current
    ranges.append(str(start) if start == last else f"{start}–{last}")
    return ", ".join(ranges)


def next_unplanned_chapter_run(detail: dict[str, Any]) -> tuple[int, int, int]:
    """First safe contiguous segment; never cross a planned or uncertain chapter.

    The third value counts other ready/unplanned chapters outside that segment,
    which the user can plan separately after resolving the gap.
    """
    remaining = sorted({int(v) for v in detail.get("not_planned", []) if int(v) > 0})
    if not remaining:
        raise ValueError("Нет свободных готовых глав. Проверьте очередь и опубликованные части")
    first = last = remaining[0]
    for idx in remaining[1:]:
        if idx != last + 1:
            break
        last = idx
    return first, last, len(remaining) - (last - first + 1)


def boosty_book_color_kind(book: dict) -> str:
    """Same priority as the main project list: live translation, then lifecycle."""
    if project_translation_in_progress(book):
        return "translation"
    return str(book.get("lifecycle_status") or "active").strip().lower()


class BoostyManagerRepositoryMixin:
    def list_boosty_book_summaries(self, rulate_account_id: int | None = None) -> list[dict[str, Any]]:
        """Quick book list across all Rulate accounts, optionally filtered by owner.

        Boosty is one publication destination, not a book ownership boundary.
        The initial list does not touch the potentially huge chapter text tables.
        """
        filter_sql = "WHERE p.account_id=?" if rulate_account_id is not None else ""
        params = (int(rulate_account_id),) if rulate_account_id is not None else ()
        with self._read_connection() as conn:
            rows = conn.execute(
                """SELECT p.id AS project_id, p.title_ru AS title, p.rulate_book_id,
                          p.rulate_chapter_count, p.account_id AS rulate_account_id,
                          p.lifecycle_status, p.stage, p.status,
                          COALESCE(a.login,'Без аккаунта') AS rulate_account,
                          COALESCE(bp.post_total,0)+COALESCE(ep.post_total,0) AS post_total,
                          COALESCE(bp.ready_parts,0) AS ready_parts,
                          COALESCE(bp.published_parts,0)+COALESCE(ep.published_parts,0) AS published_parts,
                          COALESCE(bp.scheduled_parts,0)+COALESCE(ep.scheduled_parts,0) AS scheduled_parts,
                          COALESCE(bp.review_parts,0)+COALESCE(ep.review_parts,0) AS review_parts
                   FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id
                   LEFT JOIN (
                       SELECT project_id, COUNT(*) AS post_total,
                              SUM(CASE WHEN status='ready' THEN 1 ELSE 0 END) AS ready_parts,
                              SUM(CASE WHEN status='published' AND confirmation_method IN ('browser','manual')
                                       AND remote_url<>'' THEN 1 ELSE 0 END) AS published_parts,
                              SUM(CASE WHEN status='scheduled' AND confirmation_method IN ('browser','manual')
                                       AND remote_url<>'' THEN 1 ELSE 0 END) AS scheduled_parts,
                              SUM(CASE WHEN status IN ('uncertain','uploading','failed') OR
                                         (status IN ('published','scheduled') AND
                                          (confirmation_method NOT IN ('browser','manual') OR remote_url=''))
                                       THEN 1 ELSE 0 END) AS review_parts
                       FROM boosty_posts GROUP BY project_id
                   ) bp ON bp.project_id=p.id
                   LEFT JOIN (
                       SELECT project_id, COUNT(*) AS post_total,
                              SUM(CASE WHEN confirmation_status='confirmed' AND publication_state='published'
                                       THEN 1 ELSE 0 END) AS published_parts,
                              SUM(CASE WHEN confirmation_status='confirmed' AND publication_state='scheduled'
                                       THEN 1 ELSE 0 END) AS scheduled_parts,
                              SUM(CASE WHEN confirmation_status<>'confirmed' THEN 1 ELSE 0 END) AS review_parts
                       FROM boosty_external_posts GROUP BY project_id
                   ) ep ON ep.project_id=p.id
                   """ + filter_sql + " ORDER BY p.title_ru COLLATE NOCASE, p.id", params
            ).fetchall()
        return [dict(row) for row in rows]

    def list_boosty_post_headers(self, project_id: int, *, account_id: int | None = None) -> list[dict[str, Any]]:
        """UI-only metadata: avoid reading the multi-megabyte body_text column."""
        where = "p.project_id=?"
        args = [int(project_id)]
        if account_id is not None:
            where += " AND p.account_id=?"
            args.append(int(account_id))
        with self._read_connection() as conn:
            rows = conn.execute(
                """SELECT p.id, p.project_id, p.account_id, p.part_number, p.title,
                          p.first_chapter_index, p.last_chapter_index, p.char_count,
                          p.scheduled_at, p.access_mode, p.subscription_level_id,
                          p.status, p.remote_url, p.last_error,
                          p.confirmation_method, p.confirmed_at,
                          COALESCE(l.name,'') AS subscription_level_name
                   FROM boosty_posts p LEFT JOIN boosty_subscription_levels l
                   ON l.id=p.subscription_level_id
                   WHERE """ + where + " ORDER BY p.part_number, p.id", tuple(args)
            ).fetchall()
        return [dict(row) for row in rows]

    def list_boosty_book_overviews(self) -> list[dict[str, Any]]:
        """Compute per-book coverage in a handful of SQL queries, not N+1 fetches."""
        projects = [dict(row) for row in self.list_projects()]
        with self._read_connection() as conn:
            posts = conn.execute(
                """SELECT project_id, status, confirmation_method, COUNT(*) AS n
                   FROM boosty_posts GROUP BY project_id, status, confirmation_method"""
            ).fetchall()
            external_counts = conn.execute(
                """SELECT project_id, confirmation_status, publication_state, COUNT(*) AS n
                   FROM boosty_external_posts GROUP BY project_id, confirmation_status, publication_state"""
            ).fetchall()
            ready = conn.execute(
                """WITH chapters AS (
                     SELECT ps.project_id, sc.chapter_index AS chapter_index
                     FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
                     WHERE sc.translation_status IN ('translated','edited') AND sc.translated_text_len>0
                     UNION
                     SELECT project_id, COALESCE(NULLIF(chapter_number, 0), toc_order)
                     FROM rulate_chapters
                     WHERE text_len>0 AND TRIM(chapter_html) <> ''
                   ) SELECT DISTINCT project_id, chapter_index
                   FROM chapters WHERE chapter_index>0"""
            ).fetchall()
            chapters = conn.execute(
                """SELECT p.project_id, pc.chapter_index, p.status, p.confirmation_method,
                          p.remote_url
                   FROM boosty_posts p JOIN boosty_post_chapters pc ON pc.boosty_post_id=p.id"""
            ).fetchall()
            external_posts = conn.execute(
                """SELECT project_id, first_chapter_index, last_chapter_index,
                          confirmation_status, publication_state
                   FROM boosty_external_posts"""
            ).fetchall()
        stats: dict[int, dict[str, int]] = {}
        for record in posts:
            bucket = stats.setdefault(int(record["project_id"]), {})
            status = str(record["status"])
            method = str(record["confirmation_method"] or "")
            key = status if status not in {"published", "scheduled"} else (
                status + "_confirmed" if method in {"browser", "manual"} else status + "_legacy"
            )
            bucket[key] = bucket.get(key, 0) + int(record["n"])
        for record in external_counts:
            bucket = stats.setdefault(int(record["project_id"]), {})
            key = "external_" + str(record["confirmation_status"])
            if record["confirmation_status"] == "confirmed":
                key += "_" + str(record["publication_state"])
            bucket[key] = bucket.get(key, 0) + int(record["n"])
        ready_map: dict[int, set[int]] = {}
        for record in ready:
            ready_map.setdefault(int(record["project_id"]), set()).add(int(record["chapter_index"]))
        covered: dict[int, dict[str, set[int]]] = {}
        for record in chapters:
            pid = int(record["project_id"])
            status = str(record["status"])
            method = str(record["confirmation_method"] or "")
            if status in {"published", "scheduled"} and method in {"browser", "manual"}:
                try:
                    canonical_boosty_post_url(str(record["remote_url"] or ""))
                except ValueError:
                    status = "uncertain"
            elif status in {"published", "scheduled"}:
                status = "uncertain"
            if status in {"ready", "failed", "uploading"}:
                status = "planned"
            if status not in {"published", "scheduled", "planned"}:
                status = "uncertain"
            covered.setdefault(pid, {}).setdefault(status, set()).add(int(record["chapter_index"]))
        for record in external_posts:
            pid = int(record["project_id"])
            status = record["publication_state"] if record["confirmation_status"] == "confirmed" else "uncertain"
            values = range(int(record["first_chapter_index"]), int(record["last_chapter_index"]) + 1)
            covered.setdefault(pid, {}).setdefault(status, set()).update(values)
        output: list[dict[str, Any]] = []
        for project in projects:
            pid = int(project.get("id") or 0)
            counters = stats.get(pid, {})
            known = covered.get(pid, {})
            available = ready_map.get(pid, set())
            published = known.get("published", set())
            scheduled = known.get("scheduled", set())
            planned = known.get("planned", set())
            uncertain = known.get("uncertain", set())
            output.append({
                "project_id": pid,
                "title": str(project.get("title_ru") or f"Книга {pid}"),
                "rulate_book_id": int(project.get("rulate_book_id") or 0),
                "available_chapters": len(available),
                "planned": len(planned),
                "published": len(published),
                "scheduled": len(scheduled),
                "uncertain": len(uncertain),
                "not_on_boosty": len(available - published - scheduled),
                "not_planned": len(available - published - scheduled - planned - uncertain),
                "post_total": sum(counters.values()),
            })
        return output

    def list_boosty_external_posts(self, project_id: int, *, account_id: int | None = None) -> list[dict[str, Any]]:
        condition = ""
        params = [int(project_id)]
        if account_id is not None:
            condition = " AND lower(creator_slug)=(SELECT lower(creator_slug) FROM boosty_accounts WHERE id=?)"
            params.append(int(account_id))
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM boosty_external_posts WHERE project_id = ?"
                + condition + " ORDER BY part_number ASC, id ASC", tuple(params)
            ).fetchall()
        return [dict(row) for row in rows]

    def record_boosty_external_post(
        self, *, project_id: int, creator_slug: str, remote_url: str,
        title: str, part_number: int, first_chapter_index: int, last_chapter_index: int,
        confirmation_status: str = "linked", publication_state: str = "published",
        notes: str = "", scheduled_at: str = "",
    ) -> dict[str, Any]:
        pid = int(project_id)
        if not self.get_project(pid):
            raise ValueError("Книга отсутствует в локальной базе")
        url = canonical_boosty_post_url(remote_url, creator_slug=creator_slug)
        first, last = int(first_chapter_index), int(last_chapter_index)
        part = int(part_number)
        if min(first, last, part) <= 0 or first > last or last - first > 2000:
            raise ValueError("Номера частей должны быть положительными, диапазон — не более 2001 главы")
        if not str(title or "").strip():
            raise ValueError("Укажите название существующего поста")
        if confirmation_status not in {"linked", "confirmed"}:
            raise ValueError("Неизвестный статус проверки")
        if publication_state not in {"published", "scheduled"}:
            raise ValueError("Неизвестный тип публикации")
        scheduled_at = str(scheduled_at or "").strip()
        if scheduled_at:
            from datetime import datetime
            try:
                scheduled_at = datetime.fromisoformat(scheduled_at.replace(" ", "T", 1)).isoformat(timespec="minutes")
            except ValueError as exc:
                raise ValueError("Дата внешнего поста должна быть в формате ГГГГ-ММ-ДД ЧЧ:ММ") from exc
        with self._lock, self._conn:
            duplicate = self._conn.execute(
                "SELECT project_id FROM boosty_external_posts WHERE remote_url=?", (url,)
            ).fetchone()
            if duplicate:
                raise ValueError("Такая ссылка уже есть в менеджере Boosty")
            duplicate = self._conn.execute(
                "SELECT id FROM boosty_posts WHERE remote_url=?", (url,)
            ).fetchone()
            if duplicate:
                raise ValueError("Ссылка уже привязана к отправленной программой части")
            if self._conn.execute(
                "SELECT id FROM boosty_posts WHERE project_id=? AND part_number=?", (pid, part)
            ).fetchone() or self._conn.execute(
                "SELECT id FROM boosty_external_posts WHERE project_id=? AND part_number=?", (pid, part)
            ).fetchone():
                raise ValueError("Номер части уже используется в этой книге; привяжите ссылку к существующей записи")
            overlapping_plan = self._conn.execute(
                """SELECT p.part_number FROM boosty_posts p
                   JOIN boosty_post_chapters pc ON pc.boosty_post_id=p.id
                   WHERE p.project_id=? AND pc.chapter_index BETWEEN ? AND ? LIMIT 1""",
                (pid, first, last),
            ).fetchone()
            if overlapping_plan:
                raise ValueError(
                    "Главы уже находятся в локальном плане. Используйте «Привязать ссылку» "
                    "к существующей части, иначе возникнет дубль."
                )
            overlapping_external = self._conn.execute(
                """SELECT id FROM boosty_external_posts
                   WHERE project_id=? AND first_chapter_index<=? AND last_chapter_index>=? LIMIT 1""",
                (pid, last, first),
            ).fetchone()
            if overlapping_external:
                raise ValueError("Диапазон глав уже привязан к другому внешнему посту")
            cursor = self._conn.execute(
                """INSERT INTO boosty_external_posts (
                   project_id, creator_slug, title, part_number,
                   first_chapter_index, last_chapter_index, remote_url,
                   confirmation_status, publication_state, scheduled_at, notes,
                   confirmed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ?='confirmed' THEN CURRENT_TIMESTAMP ELSE '' END)""",
                (pid, str(creator_slug).strip().strip("/"), str(title).strip(), part,
                 first, last, url, confirmation_status, publication_state, scheduled_at,
                 str(notes or "").strip(), confirmation_status),
            )
            record_id = int(cursor.lastrowid)
        return next(row for row in self.list_boosty_external_posts(pid) if row["id"] == record_id)

    def confirm_boosty_external_post(self, external_id: int) -> None:
        """Explicit human confirmation only. Never treat just a pasted URL as proof."""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """UPDATE boosty_external_posts
                   SET confirmation_status='confirmed', confirmed_at=CURRENT_TIMESTAMP,
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""", (int(external_id),)
            )
            if not cursor.rowcount:
                raise ValueError("Пост не найден")

    def link_boosty_planned_post(
        self, post_id: int, *, remote_url: str, creator_slug: str,
        manually_confirmed: bool = False,
        publication_state: str = "published",
    ) -> None:
        post = self.get_boosty_post(post_id)
        if not post:
            raise ValueError("Пост не найден")
        url = canonical_boosty_post_url(remote_url, creator_slug=creator_slug)
        if publication_state not in {"published", "scheduled"}:
            raise ValueError("Неизвестный статус публикации")
        with self._lock, self._conn:
            if post["confirmation_method"] == "browser" and not manually_confirmed:
                raise ValueError("Подтверждённую браузером ссылку можно менять только с ручным подтверждением")
            dup = self._conn.execute(
                "SELECT id FROM boosty_posts WHERE remote_url=? AND id<>?", (url, int(post_id))
            ).fetchone()
            if dup or self._conn.execute(
                "SELECT id FROM boosty_external_posts WHERE remote_url=?", (url,)
            ).fetchone():
                raise ValueError("Ссылка уже закреплена за другой записью")
            status = publication_state
            if not manually_confirmed:
                status = "uncertain"
            self._conn.execute(
                """UPDATE boosty_posts
                   SET remote_url=?, status=?, confirmation_method=?,
                       confirmed_at=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE '' END,
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (url, status, "manual" if manually_confirmed else "", int(manually_confirmed), int(post_id)),
            )
            self._conn.execute(
                """INSERT INTO boosty_publish_events(boosty_post_id, event, details, remote_url)
                   VALUES (?, 'manual_link', ?, ?)""",
                (int(post_id), "confirmed" if manually_confirmed else "linked_unverified", url),
            )

    def recover_interrupted_boosty_posts(self) -> int:
        """On opening the manager: never blind-retry a possibly submitted post."""
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT id FROM boosty_posts WHERE status='uploading'").fetchall()
            for row in rows:
                pid = int(row["id"])
                self._conn.execute(
                    """UPDATE boosty_posts SET status='uncertain',
                       last_error='Программа завершилась во время отправки; проверьте Boosty перед повтором',
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""", (pid,)
                )
                self._conn.execute(
                    "INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES (?, 'recovered_uncertain', 'interrupted')",
                    (pid,),
                )
        return len(rows)

    def get_boosty_book_detail(self, project_id: int, *, account_id: int | None = None) -> dict[str, Any]:
        """Ready, planned, confirmed, scheduled and unresolved chapter indices."""
        pid = int(project_id)
        if account_id is not None:
            self.require_boosty_book_account(pid, int(account_id))
        account_condition = " AND p.account_id=?" if account_id is not None else ""
        link_args = (pid, int(account_id)) if account_id is not None else (pid,)
        with self._read_connection() as conn:
            rows = conn.execute(
                """SELECT DISTINCT sc.chapter_index AS idx FROM source_chapters sc
                   JOIN project_sources ps ON ps.id=sc.project_source_id
                   WHERE ps.project_id=? AND sc.translation_status IN ('translated','edited')
                     AND sc.translated_text_len>0
                   UNION
                   SELECT COALESCE(NULLIF(chapter_number,0), toc_order) FROM rulate_chapters
                   WHERE project_id=? AND text_len>0 AND chapter_html<>''""", (pid, pid)
            ).fetchall()
            links = conn.execute(
                """SELECT pc.chapter_index AS idx, p.status, p.remote_url,
                          p.confirmation_method, p.confirmed_at
                   FROM boosty_post_chapters pc JOIN boosty_posts p ON p.id=pc.boosty_post_id
                   WHERE p.project_id=?""" + account_condition, link_args
            ).fetchall()
        ready = {int(r["idx"]) for r in rows if r["idx"] and int(r["idx"])>0}
        confirmed: set[int] = set()
        scheduled: set[int] = set()
        queued: set[int] = set()
        needs_review: set[int] = set()
        for item in links:
            idx = int(item["idx"])
            status = str(item["status"])
            method = str(item["confirmation_method"] or "")
            if status in {"published", "scheduled"} and method in {"browser", "manual"}:
                try:
                    canonical_boosty_post_url(str(item["remote_url"] or ""))
                except ValueError:
                    needs_review.add(idx)
                    continue
                (confirmed if status == "published" else scheduled).add(idx)
            elif status in {"ready", "failed"}:
                queued.add(idx)
            else:
                needs_review.add(idx)
        for item in self.list_boosty_external_posts(pid, account_id=account_id):
            dest = (scheduled if item["publication_state"] == "scheduled" else confirmed) \
                if str(item["confirmation_status"]) == "confirmed" else needs_review
            dest.update(range(int(item["first_chapter_index"]), int(item["last_chapter_index"])+1))
        on_boosty = confirmed | scheduled
        return {
            "project_id": pid,
            "ready": sorted(ready),
            "published": sorted(confirmed),
            "scheduled": sorted(scheduled),
            "queued": sorted(queued),
            "needs_review": sorted(needs_review),
            "not_on_boosty": sorted(ready-on_boosty),
            "not_planned": sorted(ready-on_boosty-queued-needs_review),
            "post_rows": self.list_boosty_post_headers(pid, account_id=account_id),
            "external_rows": self.list_boosty_external_posts(pid, account_id=account_id),
        }

    def merge_boosty_post_plan(self, *, project_id: int, posts: Iterable[Any]) -> list[dict[str, Any]]:
        """Append non-overlapping chapters only, retaining every existing remote record."""
        pid = int(project_id)
        plan = list(posts)
        if not plan:
            return self.list_boosty_posts(project_id=pid)
        if len({int(post.account_id) for post in plan}) != 1:
            raise ValueError("Нельзя объединять в одну очередь части разных Boosty-аккаунтов")
        with self._lock, self._conn:
            if not self._conn.execute(
                "SELECT 1 FROM boosty_accounts WHERE id=?", (int(plan[0].account_id),)
            ).fetchone():
                raise ValueError("Укажите существующий Boosty-аккаунт для отправки")
            existing = self._conn.execute(
                "SELECT * FROM boosty_posts WHERE project_id=?", (pid,)
            ).fetchall()
            by_part = {int(row["part_number"]): row for row in existing}
            coverage = {
                int(row["chapter_index"]): int(row["part_number"])
                for row in self._conn.execute(
                    """SELECT pc.chapter_index, p.part_number
                       FROM boosty_post_chapters pc JOIN boosty_posts p ON p.id=pc.boosty_post_id
                       WHERE p.project_id=?""", (pid,)
                )
            }
            external = self._conn.execute(
                """SELECT first_chapter_index, last_chapter_index, part_number
                   FROM boosty_external_posts WHERE project_id=?""", (pid,)
            ).fetchall()
            inserted: set[int] = set()
            for post in plan:
                if int(post.project_id) != pid:
                    raise ValueError("Часть относится к другой книге")
                part = int(post.part_number)
                indices = [int(ch.chapter_index) for ch in post.chapters]
                if not indices or len(set(indices)) != len(indices):
                    raise ValueError(f"Некорректный набор глав для части {part}")
                if part in inserted:
                    raise ValueError(f"Номер части {part} повторяется в новой очереди")
                previous = by_part.get(part)
                if previous is not None:
                    old_indices = [int(r["chapter_index"]) for r in self._conn.execute(
                        "SELECT chapter_index FROM boosty_post_chapters WHERE boosty_post_id=? ORDER BY position",
                        (int(previous["id"]),),
                    ).fetchall()]
                    if (str(previous["body_text"]) == str(post.body_text)
                        and old_indices == indices
                        and str(previous["scheduled_at"]) == post.scheduled_at.isoformat(timespec="minutes")
                        and str(previous["access_mode"]) == str(post.access_mode)
                        and (previous["subscription_level_id"] or None) == (post.subscription_level_id or None)):
                        continue
                    raise ValueError(
                        f"Часть {part} уже существует. Существующие записи не перезаписываются; "
                        "выберите следующий номер части или удалите ещё не отправленный план вручную."
                    )
                if any(int(row["part_number"]) == part for row in external):
                    raise ValueError(f"Часть {part} уже записана как внешняя публикация")
                overlap = next(((chapter, coverage[chapter]) for chapter in indices if chapter in coverage), None)
                if overlap:
                    raise ValueError(f"Глава {overlap[0]} уже включена в часть {overlap[1]}; дубль запрещён")
                for external_post in external:
                    if any(int(external_post["first_chapter_index"]) <= idx <= int(external_post["last_chapter_index"]) for idx in indices):
                        raise ValueError(
                            f"Главы из части {part} пересекаются с привязанным существующим постом "
                            f"№{int(external_post['part_number'])}; сначала разрешите расхождение"
                        )
                cursor = self._conn.execute(
                    """INSERT INTO boosty_posts(
                       project_id, account_id, project_source_id, part_number, title,
                       first_chapter_index, last_chapter_index, body_text, char_count,
                       scheduled_at, access_mode, subscription_level_id, status
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready')""",
                    (pid, int(post.account_id), int(post.project_source_id), part,
                     str(post.title), int(post.first_chapter_index), int(post.last_chapter_index),
                     str(post.body_text), int(post.char_count), post.scheduled_at.isoformat(timespec="minutes"),
                     str(post.access_mode), post.subscription_level_id),
                )
                post_id = int(cursor.lastrowid)
                self._conn.executemany(
                    """INSERT INTO boosty_post_chapters(
                       boosty_post_id, project_source_id, chapter_index, position, block_char_count
                    ) VALUES(?, ?, ?, ?, ?)""",
                    [(post_id, int(ch.project_source_id), int(ch.chapter_index), pos, int(ch.char_count))
                     for pos, ch in enumerate(post.chapters, start=1)],
                )
                self._conn.execute(
                    "INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES (?, 'planned', ?)",
                    (post_id, f"part={part}"),
                )
                by_part[part] = {"id": post_id, "part_number": part}
                inserted.add(part)
                for idx in indices:
                    coverage[idx] = part
        return self.list_boosty_posts(project_id=pid)

    def reschedule_boosty_unpublished_post(self, post_id: int, when) -> None:
        """Change a local plan only, never alter an already scheduled Boosty post."""
        from datetime import datetime, timedelta
        value = when if isinstance(when, datetime) else datetime.fromisoformat(str(when))
        current = datetime.now(value.tzinfo)
        if value <= current + timedelta(minutes=1):
            raise ValueError("Выберите время как минимум на две минуты позже текущего")
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT status, remote_url FROM boosty_posts WHERE id=?", (int(post_id),)
            ).fetchone()
            if not row or row["status"] not in {"ready", "failed"} or row["remote_url"]:
                raise ValueError("Дату можно менять только у ещё не отправленной части")
            self._conn.execute(
                """UPDATE boosty_posts SET scheduled_at=?, updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""", (value.isoformat(timespec="minutes"), int(post_id))
            )
            self._conn.execute(
                "INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES (?, 'rescheduled', ?)",
                (int(post_id), value.isoformat(timespec="minutes")),
            )

    def retry_boosty_post_after_review(self, post_id: int) -> None:
        """Explicit human determination that there is no remote post; never automatic."""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT status, remote_url FROM boosty_posts WHERE id=?", (int(post_id),)
            ).fetchone()
            if not row or row["status"] not in {"failed", "uncertain"} or row["remote_url"]:
                raise ValueError("Повтор возможен только для ошибки/неопределённого поста без ссылки")
            self._conn.execute(
                """UPDATE boosty_posts SET status='ready', last_error='',
                   confirmation_method='', confirmed_at='', updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""", (int(post_id),)
            )
            self._conn.execute(
                "INSERT INTO boosty_publish_events(boosty_post_id,event,details) VALUES (?, 'manual_retry_after_review', 'user-confirmed-not-on-boosty')",
                (int(post_id),),
            )

    def delete_boosty_ready_post(self, post_id: int) -> None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT status, retry_count, remote_url FROM boosty_posts WHERE id=?", (int(post_id),)
            ).fetchone()
            if not row or row["status"] != "ready" or row["retry_count"] or row["remote_url"]:
                raise ValueError("Удалять можно только не отправленную часть в статусе «Готов»")
            self._conn.execute("DELETE FROM boosty_posts WHERE id=?", (int(post_id),))



__all__ = ["BoostyManagerRepositoryMixin", "canonical_boosty_post_url", "compact_chapter_ranges", "next_unplanned_chapter_run"]
