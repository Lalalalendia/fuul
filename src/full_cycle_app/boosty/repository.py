from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .models import BoostyPlannedPost, BoostySubscriptionLevel


class BoostyRepositoryMixin:
    def list_boosty_accounts(self) -> list[dict[str, Any]]:
        """Only existing Boosty identities; never infer one from a Rulate account."""
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM boosty_accounts ORDER BY creator_slug COLLATE NOCASE, id"
            ).fetchall()
        return [dict(row) for row in rows]

    def require_boosty_book_account(self, project_id: int, account_id: int) -> None:
        """Legacy entrypoint: validate a publishing target, not Rulate ownership.

        Multiple Rulate accounts feed the same Boosty creator. No per-book
        assignment is needed merely to prepare or upload a new part.
        """
        with self._read_connection() as conn:
            if not conn.execute("SELECT 1 FROM projects WHERE id=?", (int(project_id),)).fetchone():
                raise ValueError("Книга не найдена")
            if not conn.execute("SELECT 1 FROM boosty_accounts WHERE id=?", (int(account_id),)).fetchone():
                raise ValueError("Boosty-аккаунт не найден")

    def assign_boosty_book_account(self, project_id: int, account_id: int) -> None:
        """Backward-compatible default publisher selection, not an exclusive lock."""
        self.require_boosty_book_account(project_id, account_id)
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO boosty_project_settings(project_id, account_id)
                   VALUES (?, ?) ON CONFLICT(project_id) DO UPDATE
                   SET account_id=excluded.account_id, updated_at=CURRENT_TIMESTAMP""",
                (int(project_id), int(account_id)),
            )

    def list_boosty_unassigned_books(self, account_id: int) -> list[dict[str, Any]]:
        """Legacy caller: every book is eligible for the common Boosty profile."""
        if not self.get_boosty_account(account_id):
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT id, title_ru, rulate_book_id, account_id FROM projects "
                "ORDER BY title_ru COLLATE NOCASE, id"
            ).fetchall()
        return [dict(row) for row in rows]

    def ensure_boosty_account(self, *, creator_slug: str, profile_dir: str | Path) -> dict[str, Any]:
        slug = str(creator_slug or "").strip().strip("/")
        if not slug:
            raise ValueError("creator_slug не задан")
        profile = str(Path(profile_dir))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO boosty_accounts(creator_slug, profile_dir)
                VALUES (?, ?)
                ON CONFLICT(creator_slug) DO UPDATE SET
                    profile_dir = excluded.profile_dir,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (slug, profile),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM boosty_accounts WHERE creator_slug = ?",
                (slug,),
            ).fetchone()
        return dict(row)

    def get_boosty_account(self, account_id: int) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM boosty_accounts WHERE id = ?",
                (int(account_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def get_boosty_account_by_slug(self, creator_slug: str) -> dict[str, Any] | None:
        slug = str(creator_slug or "").strip().strip("/")
        if not slug:
            return None
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM boosty_accounts WHERE creator_slug = ?",
                (slug,),
            ).fetchone()
        return dict(row) if row else None

    def set_boosty_account_auth_status(self, account_id: int, status: str) -> None:
        value = str(status or "").strip().lower()
        if value not in {"new", "authorized", "auth_required", "failed"}:
            raise ValueError(f"Неизвестный Boosty auth_status: {status}")
        with self._lock:
            self._conn.execute(
                "UPDATE boosty_accounts SET auth_status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (value, int(account_id or 0)),
            )
            self._conn.commit()

    def replace_boosty_subscription_levels(
        self,
        *,
        account_id: int,
        levels: Iterable[BoostySubscriptionLevel | dict[str, Any]],
    ) -> list[dict[str, Any]]:
        aid = int(account_id or 0)
        normalized: list[BoostySubscriptionLevel] = []
        seen: set[str] = set()
        for index, raw in enumerate(levels):
            if isinstance(raw, BoostySubscriptionLevel):
                level = raw
            else:
                level = BoostySubscriptionLevel(
                    name=str(raw.get("name") or "").strip(),
                    price_text=str(raw.get("price_text") or "").strip(),
                    remote_key=str(raw.get("remote_key") or "").strip(),
                    sort_order=int(raw.get("sort_order") or index),
                )
            key = level.name.casefold()
            if not level.name or key in seen:
                continue
            seen.add(key)
            normalized.append(level)
        if aid <= 0:
            raise ValueError("Некорректный Boosty account_id")
        if not normalized:
            raise ValueError("Boosty не вернул ни одного уровня подписки")

        with self._lock:
            self._conn.execute(
                "UPDATE boosty_subscription_levels SET active = 0, updated_at = CURRENT_TIMESTAMP WHERE account_id = ?",
                (aid,),
            )
            for index, level in enumerate(normalized):
                self._conn.execute(
                    """
                    INSERT INTO boosty_subscription_levels(
                        account_id, name, price_text, remote_key, sort_order, active, discovered_at
                    ) VALUES (?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(account_id, name) DO UPDATE SET
                        price_text = excluded.price_text,
                        remote_key = excluded.remote_key,
                        sort_order = excluded.sort_order,
                        active = 1,
                        discovered_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        aid,
                        level.name,
                        level.price_text,
                        level.remote_key,
                        int(level.sort_order if level.sort_order is not None else index),
                    ),
                )
            self._conn.execute(
                "UPDATE boosty_accounts SET last_level_sync_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (aid,),
            )
            self._conn.commit()
        return self.list_boosty_subscription_levels(aid)

    def list_boosty_subscription_levels(self, account_id: int, *, active_only: bool = True) -> list[dict[str, Any]]:
        conditions = "account_id = ?"
        if active_only:
            conditions += " AND active = 1"
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM boosty_subscription_levels
                WHERE {conditions}
                ORDER BY sort_order ASC, id ASC
                """,
                (int(account_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_boosty_subscription_level(self, level_id: int) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM boosty_subscription_levels WHERE id = ?",
                (int(level_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def save_boosty_project_settings(
        self,
        *,
        project_id: int,
        account_id: int,
        start_chapter_index: int,
        first_part_number: int,
        subscription_level_id: int | None,
        first_publish_at: datetime,
        interval_days: int,
        char_limit: int = 90_000,
        access_mode: str = "subscribers",
        enabled: bool = True,
    ) -> dict[str, Any]:
        pid = int(project_id or 0)
        aid = int(account_id or 0)
        start = int(start_chapter_index or 0)
        part = int(first_part_number or 0)
        limit = int(char_limit or 0)
        interval = int(interval_days or 0)
        if min(pid, aid, start, part, limit, interval) <= 0:
            raise ValueError("Некорректные настройки Boosty-проекта")
        scheduled = first_publish_at.isoformat(timespec="minutes")
        level_id = int(subscription_level_id) if subscription_level_id else None
        with self._lock:
            account = self._conn.execute(
                "SELECT creator_slug FROM boosty_accounts WHERE id=?", (aid,)
            ).fetchone()
            if not account:
                raise ValueError("Boosty-аккаунт не найден")
            if level_id:
                level = self._conn.execute(
                    "SELECT account_id FROM boosty_subscription_levels WHERE id=?", (level_id,)
                ).fetchone()
                if not level or int(level["account_id"]) != aid:
                    raise ValueError("Уровень подписки принадлежит другому Boosty-аккаунту")
            self._conn.execute(
                """
                INSERT INTO boosty_project_settings(
                    project_id, account_id, start_chapter_index, first_part_number,
                    char_limit, access_mode, subscription_level_id, first_publish_at,
                    interval_days, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    account_id = excluded.account_id,
                    start_chapter_index = excluded.start_chapter_index,
                    first_part_number = excluded.first_part_number,
                    char_limit = excluded.char_limit,
                    access_mode = excluded.access_mode,
                    subscription_level_id = excluded.subscription_level_id,
                    first_publish_at = excluded.first_publish_at,
                    interval_days = excluded.interval_days,
                    enabled = excluded.enabled,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (pid, aid, start, part, limit, str(access_mode or "subscribers"), level_id, scheduled, interval, int(bool(enabled))),
            )
            self._conn.commit()
        return self.get_boosty_project_settings(pid) or {}

    def get_boosty_project_settings(self, project_id: int) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT s.*, COALESCE(l.name, '') AS subscription_level_name,
                       COALESCE(l.price_text, '') AS subscription_level_price
                FROM boosty_project_settings s
                LEFT JOIN boosty_subscription_levels l ON l.id = s.subscription_level_id
                WHERE s.project_id = ?
                """,
                (int(project_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def get_boosty_project_source(self, project_id: int, *, start_chapter_index: int = 1) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT ps.* FROM project_sources ps
                WHERE ps.project_id = ?
                  AND EXISTS (
                      SELECT 1 FROM source_chapters sc
                      WHERE sc.project_source_id = ps.id AND sc.chapter_index >= ?
                        AND sc.translation_status IN ('translated', 'edited')
                        AND sc.translated_text_len > 0
                  )
                ORDER BY is_primary DESC, toc_count DESC, id ASC
                LIMIT 1
                """,
                (int(project_id or 0), max(1, int(start_chapter_index or 1))),
            ).fetchone()
        return dict(row) if row else None

    def list_boosty_rulate_chapters(self, project_id: int) -> list[dict[str, Any]]:
        # Ready Russian book text can exist solely in the collected Rulate
        # snapshot when the book was originally created/uploaded from a file.
        with self._read_connection() as conn:
            rows = conn.execute(
                """SELECT rulate_chapter_id, chapter_number, toc_order, chapter_title, chapter_html
                   FROM rulate_chapters WHERE project_id = ?
                     AND text_len > 0 AND TRIM(chapter_html) <> ''
                   ORDER BY toc_order ASC, id ASC""",
                (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_boosty_ready_chapters(self, *, project_source_id: int, start_chapter_index: int) -> list[dict[str, Any]]:
        source_id = int(project_source_id or 0)
        start = int(start_chapter_index or 0)
        if source_id <= 0 or start <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, chapter_title, translated_html, translated_text,
                       translated_text_len, translation_status
                FROM source_chapters
                WHERE project_source_id = ?
                  AND chapter_index >= ?
                  AND translation_status IN ('translated', 'edited')
                  AND translated_text_len > 0
                ORDER BY chapter_index ASC
                """,
                (source_id, start),
            ).fetchall()
        return [dict(row) for row in rows]

    def replace_boosty_post_plan(self, *, project_id: int, posts: Iterable[BoostyPlannedPost]) -> list[dict[str, Any]]:
        pid = int(project_id or 0)
        plan = list(posts)
        with self._lock:
            locked = self._conn.execute(
                """
                SELECT COUNT(*) AS c FROM boosty_posts
                WHERE project_id = ? AND status IN ('uploading', 'scheduled', 'published', 'uncertain')
                """,
                (pid,),
            ).fetchone()
            if int(locked["c"] if locked else 0) > 0:
                raise ValueError("Для проекта уже есть загруженные/запланированные Boosty-посты; сначала синхронизируйте или очистите очередь")

            self._conn.execute("DELETE FROM boosty_posts WHERE project_id = ?", (pid,))
            for post in plan:
                cur = self._conn.execute(
                    """
                    INSERT INTO boosty_posts(
                        project_id, account_id, project_source_id, part_number, title,
                        first_chapter_index, last_chapter_index, body_text, char_count,
                        scheduled_at, access_mode, subscription_level_id, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready')
                    """,
                    (
                        post.project_id,
                        post.account_id,
                        post.project_source_id,
                        post.part_number,
                        post.title,
                        post.first_chapter_index,
                        post.last_chapter_index,
                        post.body_text,
                        post.char_count,
                        post.scheduled_at.isoformat(timespec="minutes"),
                        post.access_mode,
                        post.subscription_level_id,
                    ),
                )
                post_id = int(cur.lastrowid)
                self._conn.executemany(
                    """
                    INSERT INTO boosty_post_chapters(
                        boosty_post_id, project_source_id, chapter_index, position, block_char_count
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (post_id, chapter.project_source_id, chapter.chapter_index, position, chapter.char_count)
                        for position, chapter in enumerate(post.chapters, start=1)
                    ],
                )
            self._conn.commit()
        return self.list_boosty_posts(project_id=pid)

    def list_boosty_posts(self, *, project_id: int | None = None, statuses: Iterable[str] | None = None) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            where.append("p.project_id = ?")
            params.append(int(project_id))
        status_values = [str(value) for value in (statuses or []) if str(value).strip()]
        if status_values:
            placeholders = ",".join("?" for _ in status_values)
            where.append(f"p.status IN ({placeholders})")
            params.extend(status_values)
        clause = " WHERE " + " AND ".join(where) if where else ""
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT p.*, COALESCE(l.name, '') AS subscription_level_name
                FROM boosty_posts p
                LEFT JOIN boosty_subscription_levels l ON l.id = p.subscription_level_id
                {clause}
                ORDER BY p.scheduled_at ASC, p.project_id ASC, p.part_number ASC
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_boosty_post(self, post_id: int) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT p.*, COALESCE(l.name, '') AS subscription_level_name
                FROM boosty_posts p
                LEFT JOIN boosty_subscription_levels l ON l.id = p.subscription_level_id
                WHERE p.id = ?
                """,
                (int(post_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def set_boosty_post_status(
        self,
        post_id: int,
        *,
        status: str,
        remote_url: str = "",
        last_error: str = "",
        increment_retry: bool = False,
        confirmation_method: str = "",
    ) -> None:
        allowed = {"ready", "uploading", "scheduled", "published", "failed", "uncertain"}
        normalized = str(status or "").strip().lower()
        if normalized not in allowed:
            raise ValueError(f"Неизвестный Boosty status: {status}")
        method = str(confirmation_method or "").strip().lower()
        if method not in {"", "manual", "browser"}:
            raise ValueError("Неизвестное происхождение подтверждения")
        if method and normalized not in {"published", "scheduled"}:
            raise ValueError("Подтверждение допустимо только для записанного поста")
        if method:
            from .manager import canonical_boosty_post_url
            remote_url = canonical_boosty_post_url(remote_url)
        published_at = "CURRENT_TIMESTAMP" if normalized == "published" else "published_at"
        retry_expr = "retry_count + 1" if increment_retry else "retry_count"
        with self._lock, self._conn:
            self._conn.execute(
                f"""
                UPDATE boosty_posts
                SET status = ?, remote_url = CASE WHEN ? <> '' THEN ? ELSE remote_url END,
                    last_error = ?, retry_count = {retry_expr},
                    published_at = {published_at},
                    confirmation_method = CASE WHEN ?<>'' THEN ? ELSE confirmation_method END,
                    confirmed_at = CASE WHEN ?<>'' THEN CURRENT_TIMESTAMP ELSE confirmed_at END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (normalized, str(remote_url or ""), str(remote_url or ""), str(last_error or ""),
                 method, method, method, int(post_id or 0)),
            )
            self._conn.execute(
                """INSERT INTO boosty_publish_events(boosty_post_id, event, details, remote_url)
                   VALUES(?, ?, ?, ?)""",
                (int(post_id or 0), normalized, str(last_error or ""), str(remote_url or "")),
            )
