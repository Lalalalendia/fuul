from __future__ import annotations

from full_cycle_app.storage.primitives import (
    annotations,
    copy,
    json,
    sqlite3,
    bisect_left,
    bisect_right,
    datetime,
    timedelta,
    html_escape,
    contextmanager,
    Path,
    Empty,
    Full,
    LifoQueue,
    Lock,
    Any,
    AccountRow,
    AutomationRunRow,
    FullSyncRunRow,
    ProjectRow,
    ProjectSourceRow,
    RulateChapterRow,
    SourceChapterRow,
    profiled_sqlite_connect,
)

from .pool_repository import AdPoolSettingsRepositoryMixin
from .policy import ad_pool_reason


class AdvertisingRepositoryMixin(AdPoolSettingsRepositoryMixin):
    def list_ad_cover_candidates(
        self,
        *,
        account_id: int | None = None,
        exclude_project_id: int = 0,
    ) -> list[dict[str, Any]]:
        return self._list_ad_pool_candidates(
            account_id=account_id, exclude_project_id=exclude_project_id, require_cover=False,
        )

    def list_ad_projects(
        self,
        *,
        account_id: int | None = None,
        exclude_project_id: int = 0,
    ) -> list[dict[str, Any]]:
        return self._list_ad_pool_candidates(
            account_id=account_id, exclude_project_id=exclude_project_id, require_cover=True,
        )

    def update_project_cover_verified(self, project_id: int, cover_url: str) -> bool:
        # Authoritative cover update after the project's own Rulate page was
        # successfully recognized.  Empty is allowed and clears a stale cover.
        # Any real cover change invalidates every saved ad fragment that uses
        # this project, because the ordered project IDs alone are not enough to
        # prove the rendered HTML is still current.
        pid = int(project_id or 0)
        if pid <= 0:
            return False
        clean = str(cover_url or "").strip()
        with self._lock:
            current = self._conn.execute(
                "SELECT cover_url FROM projects WHERE id = ?",
                (pid,),
            ).fetchone()
            if current is None:
                return False
            old = str(current[0] or "").strip()
            if old == clean:
                return False
            self._conn.execute(
                "UPDATE projects SET cover_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (clean, pid),
            )
            self._conn.execute(
                """
                UPDATE chapter_ads
                SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP
                WHERE id IN (
                    SELECT chapter_ad_id
                    FROM chapter_ad_projects
                    WHERE advertised_project_id = ?
                )
                """,
                (pid,),
            )
            self._conn.commit()
        return True

    def update_project_cover(self, project_id: int, cover_url: str) -> bool:
        # Opportunistic browser snapshots may add/replace a non-empty cover.
        # Empty values are ignored here; only a verified page preflight may
        # clear a cached cover via update_project_cover_verified().
        clean = str(cover_url or "").strip()
        if not clean:
            return False
        return self.update_project_cover_verified(project_id, clean)

    def get_rulate_chapter_maintenance_payloads(self, project_id: int, rulate_chapter_ids: list[int]) -> list[dict[str, Any]]:
        # Bulk-подготавливает выбранные Rulate-главы и их локальные переводы без N+1 SQL на массовой перевыкладке.
        pid = int(project_id or 0)
        ordered_ids = list(dict.fromkeys(int(value) for value in rulate_chapter_ids if int(value or 0) > 0))
        if pid <= 0 or not ordered_ids:
            return []
        chapter_by_id: dict[int, dict[str, Any]] = {}
        linked_by_id: dict[int, list[dict[str, Any]]] = {rid: [] for rid in ordered_ids}
        with self._read_connection() as conn:
            for offset in range(0, len(ordered_ids), 800):
                chunk = ordered_ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT r.*, p.account_id, p.rulate_book_id, p.title_ru AS project_title,
                           p.cover_url AS project_cover_url
                    FROM rulate_chapters r
                    JOIN projects p ON p.id = r.project_id
                    WHERE r.project_id = ? AND r.rulate_chapter_id IN ({placeholders})
                    """,
                    (pid, *chunk),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    chapter_by_id[int(item.get("rulate_chapter_id") or 0)] = item

                linked_rows = conn.execute(
                    f"""
                    SELECT l.rulate_chapter_id AS linked_rulate_chapter_id,
                           sc.project_source_id, sc.chapter_index, sc.chapter_title,
                           sc.translated_html, sc.translated_text, sc.translated_text_len,
                           sc.translation_status
                    FROM source_rulate_links l
                    JOIN source_chapters sc
                      ON sc.project_source_id = l.project_source_id
                     AND sc.chapter_index = l.source_chapter_index
                    WHERE l.project_id = ? AND l.rulate_chapter_id IN ({placeholders})
                    ORDER BY l.rulate_chapter_id ASC, sc.project_source_id ASC, sc.chapter_index ASC
                    """,
                    (pid, *chunk),
                ).fetchall()
                for row in linked_rows:
                    item = dict(row)
                    linked_by_id.setdefault(int(item.pop("linked_rulate_chapter_id") or 0), []).append(item)

            fallback_ids = [rid for rid in ordered_ids if not linked_by_id.get(rid)]
            for offset in range(0, len(fallback_ids), 800):
                chunk = fallback_ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT sc.rulate_chapter_id AS linked_rulate_chapter_id,
                           sc.project_source_id, sc.chapter_index, sc.chapter_title,
                           sc.translated_html, sc.translated_text, sc.translated_text_len,
                           sc.translation_status
                    FROM source_chapters sc
                    JOIN project_sources ps ON ps.id = sc.project_source_id
                    WHERE ps.project_id = ? AND sc.rulate_chapter_id IN ({placeholders})
                    ORDER BY sc.rulate_chapter_id ASC, sc.project_source_id ASC, sc.chapter_index ASC
                    """,
                    (pid, *chunk),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    linked_by_id.setdefault(int(item.pop("linked_rulate_chapter_id") or 0), []).append(item)

        payloads: list[dict[str, Any]] = []
        for rid in ordered_ids:
            chapter = chapter_by_id.get(rid)
            if chapter is None:
                continue
            payload = dict(chapter)
            payload["translated_parts"] = list(linked_by_id.get(rid) or [])
            payloads.append(payload)
        return payloads

    def get_rulate_chapter_maintenance_payload(self, project_id: int, rulate_chapter_id: int) -> dict[str, Any] | None:
        # Возвращает совместимый one-chapter payload через общий bulk-loader.
        payloads = self.get_rulate_chapter_maintenance_payloads(project_id, [int(rulate_chapter_id or 0)])
        return payloads[0] if payloads else None

    def mark_rulate_chapter_reuploaded(
        self,
        project_id: int,
        rulate_chapter_id: int,
        *,
        chapter_title: str = "",
        chapter_html: str = "",
        mark_source_published: bool = True,
    ) -> None:
        # Обновляет remote snapshot; импорт из файла НЕ помечает чужой local translation опубликованным.
        pid = int(project_id or 0)
        rid = int(rulate_chapter_id or 0)
        if pid <= 0 or rid <= 0:
            return
        title = str(chapter_title or "").strip()
        html_text = str(chapter_html or "")
        from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart
        chapter_number = extract_chapter_number_smart(title)
        with self._lock:
            if title or html_text:
                self._conn.execute(
                    """
                    UPDATE rulate_chapters
                    SET chapter_title = CASE WHEN ? <> '' THEN ? ELSE chapter_title END,
                        chapter_number = CASE WHEN ? > 0 THEN ? ELSE chapter_number END,
                        chapter_html = CASE WHEN ? <> '' THEN ? ELSE chapter_html END,
                        text_len = CASE WHEN ? <> '' THEN ? ELSE text_len END,
                        sync_status = 'synced', last_error = '', fetched_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE project_id = ? AND rulate_chapter_id = ?
                    """,
                    (title, title, chapter_number or 0, chapter_number or 0, html_text, html_text, html_text, len(html_text), pid, rid),
                )
            if mark_source_published:
                self._conn.execute(
                    """
                    UPDATE source_chapters
                    SET publish_status = 'published', publish_error = '', published_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE rulate_chapter_id = ?
                      AND project_source_id IN (SELECT id FROM project_sources WHERE project_id = ?)
                    """,
                    (rid, pid),
                )
                self._conn.execute(
                    """
                    UPDATE source_chapters
                    SET publish_status = 'published', publish_error = '', published_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE (project_source_id, chapter_index) IN (
                        SELECT project_source_id, source_chapter_index
                        FROM source_rulate_links
                        WHERE project_id = ? AND rulate_chapter_id = ?
                    )
                    """,
                    (pid, rid),
                )
            self._conn.execute(
                """
                UPDATE chapter_ads
                SET needs_regen = 1,
                    last_error = 'chapter was reuploaded; verify ad fragment',
                    updated_at = CURRENT_TIMESTAMP
                WHERE owner_project_id = ? AND rulate_chapter_id = ?
                """,
                (pid, rid),
            )
            if title or html_text:
                self._refresh_project_runtime_summary_locked(pid)
            self._conn.commit()

    def mark_rulate_chapter_deleted(self, project_id: int, rulate_chapter_id: int) -> dict[str, int]:
        # Локально отражает подтверждённое удаление ОДНОЙ Rulate-главы. Исходник и
        # перевод сохраняются, чтобы главу можно было затем опубликовать заново.
        pid = int(project_id or 0)
        rid = int(rulate_chapter_id or 0)
        if pid <= 0 or rid <= 0:
            return {"chapters": 0, "links": 0, "source_rows": 0}
        with self._lock:
            linked_rows = self._conn.execute(
                """
                SELECT project_source_id, source_chapter_index
                FROM source_rulate_links
                WHERE project_id = ? AND rulate_chapter_id = ?
                """,
                (pid, rid),
            ).fetchall()
            source_keys = {(int(row[0] or 0), int(row[1] or 0)) for row in linked_rows}
            direct_rows = self._conn.execute(
                """
                SELECT sc.project_source_id, sc.chapter_index
                FROM source_chapters sc
                JOIN project_sources ps ON ps.id = sc.project_source_id
                WHERE ps.project_id = ? AND sc.rulate_chapter_id = ?
                """,
                (pid, rid),
            ).fetchall()
            source_keys.update((int(row[0] or 0), int(row[1] or 0)) for row in direct_rows)
            links_cur = self._conn.execute(
                "DELETE FROM source_rulate_links WHERE project_id = ? AND rulate_chapter_id = ?",
                (pid, rid),
            )
            self._conn.execute(
                "DELETE FROM chapter_ads WHERE owner_project_id = ? AND rulate_chapter_id = ?",
                (pid, rid),
            )
            chapters_cur = self._conn.execute(
                "DELETE FROM rulate_chapters WHERE project_id = ? AND rulate_chapter_id = ?",
                (pid, rid),
            )
            source_rows = 0
            for source_id, chapter_index in sorted(source_keys):
                if source_id <= 0 or chapter_index <= 0:
                    continue
                cur = self._conn.execute(
                    """
                    UPDATE source_chapters
                    SET publish_status = '', publish_error = '', rulate_chapter_id = 0,
                        published_at = '', updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id = ? AND chapter_index = ?
                    """,
                    (source_id, chapter_index),
                )
                source_rows += max(0, int(cur.rowcount or 0))
            count_row = self._conn.execute(
                "SELECT COUNT(*) FROM rulate_chapters WHERE project_id = ?",
                (pid,),
            ).fetchone()
            self._conn.execute(
                "UPDATE projects SET rulate_chapter_count = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (int((count_row[0] if count_row else 0) or 0), pid),
            )
            self._refresh_project_runtime_summary_locked(pid)
            self._conn.commit()
        return {
            "chapters": max(0, int(chapters_cur.rowcount or 0)),
            "links": max(0, int(links_cur.rowcount or 0)),
            "source_rows": source_rows,
        }

    @staticmethod
    def _chapter_ad_project_ids(chosen_projects: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None) -> list[int]:
        # Нормализует mapping генератора рекламы в устойчивую последовательность project_id.
        result: list[int] = []
        seen: set[int] = set()
        for item in chosen_projects or []:
            if not isinstance(item, dict):
                continue
            pid = int(item.get("id") or item.get("project_id") or item.get("advertised_project_id") or 0)
            if pid <= 0 or pid in seen:
                continue
            seen.add(pid)
            result.append(pid)
        return result

    def get_project_ad_summary(self, project_id: int) -> dict[str, Any]:
        # Возвращает состояние книги как рекламируемого проекта и её собственных рекламных fragment-ов.
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            project = conn.execute(
                """SELECT p.account_id, p.rulate_book_id, p.title_ru, p.cover_url, p.ads_excluded,
                          p.ad_title, p.ads_is_new, p.ads_new_excluded, a.ads_pool_mode, a.ads_new_min_book_id
                   FROM projects p LEFT JOIN rulate_accounts a ON a.id = p.account_id
                   WHERE p.id = ?""",
                (pid,),
            ).fetchone()
            usage = conn.execute(
                "SELECT COUNT(*) FROM chapter_ad_projects WHERE advertised_project_id = ?",
                (pid,),
            ).fetchone()
            own = conn.execute(
                """
                SELECT COUNT(*) AS mapped,
                       SUM(CASE WHEN needs_regen <> 0 THEN 1 ELSE 0 END) AS pending
                FROM chapter_ads
                WHERE owner_project_id = ?
                """,
                (pid,),
            ).fetchone()
        return {
            "project_id": pid,
            "account_id": int((project["account_id"] if project else 0) or 0),
            "ads_excluded": bool(int((project["ads_excluded"] if project else 0) or 0)),
            "has_cover": bool(str((project["cover_url"] if project else "") or "").strip()),
            "usage_count": int((usage[0] if usage else 0) or 0),
            "mapped_chapters": int((own["mapped"] if own else 0) or 0),
            "pending_regen": int((own["pending"] if own else 0) or 0),
            "usage_projects": self.list_project_ad_usage_projects(pid),
            "ad_title": str(project["ad_title"] or "") if project else "",
            "ads_is_new": bool(project["ads_is_new"]) if project else False,
            "ads_new_excluded": bool(project["ads_new_excluded"]) if project else False,
            "ads_pool_mode": str(project["ads_pool_mode"] or "all") if project else "all",
            "ads_new_min_book_id": int(project["ads_new_min_book_id"] or 0) if project else 0,
            "pool_reason": ad_pool_reason(
                dict(project), mode=str(project["ads_pool_mode"] or "all"),
                min_book_id=int(project["ads_new_min_book_id"] or 0),
            ) if project else "Книга не найдена",
        }

    def list_project_ad_usage_projects(self, advertised_project_id: int) -> list[dict[str, Any]]:
        # Агрегирует, в каких проектах и скольких их главах сейчас рекламируется выбранная книга.
        pid = int(advertised_project_id or 0)
        if pid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT owner.id AS owner_project_id,
                       owner.title_ru AS owner_title,
                       owner.rulate_book_id AS owner_rulate_book_id,
                       owner.rulate_url AS owner_rulate_url,
                       owner.account_id AS owner_account_id,
                       COUNT(DISTINCT ads.id) AS chapter_count,
                       SUM(CASE WHEN COALESCE(ads.needs_regen, 0) <> 0 THEN 1 ELSE 0 END) AS pending_regen,
                       MAX(COALESCE(ads.updated_at, '')) AS last_updated,
                       GROUP_CONCAT(ads.rulate_chapter_id, ',') AS chapter_ids
                FROM chapter_ad_projects mapping
                JOIN chapter_ads ads ON ads.id = mapping.chapter_ad_id
                JOIN projects owner ON owner.id = ads.owner_project_id
                WHERE mapping.advertised_project_id = ?
                GROUP BY owner.id, owner.title_ru, owner.rulate_book_id, owner.rulate_url, owner.account_id
                ORDER BY chapter_count DESC, owner.title_ru COLLATE NOCASE ASC, owner.id ASC
                """,
                (pid,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            chapter_ids = []
            for raw in str(item.pop("chapter_ids", "") or "").split(','):
                try:
                    value = int(raw or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    chapter_ids.append(value)
            item["chapter_ids"] = sorted(set(chapter_ids))
            item["chapter_count"] = int(item.get("chapter_count") or 0)
            item["pending_regen"] = int(item.get("pending_regen") or 0)
            item["owner_project_id"] = int(item.get("owner_project_id") or 0)
            item["owner_rulate_book_id"] = int(item.get("owner_rulate_book_id") or 0)
            item["owner_account_id"] = int(item.get("owner_account_id") or 0)
            result.append(item)
        return result

    def mark_project_ad_usages_for_regen(self, advertised_project_id: int) -> int:
        # Помечает только те главы, где конкретная книга реально присутствует в сохранённом mapping.
        pid = int(advertised_project_id or 0)
        if pid <= 0:
            return 0
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE chapter_ads
                SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP
                WHERE id IN (
                    SELECT chapter_ad_id
                    FROM chapter_ad_projects
                    WHERE advertised_project_id = ?
                )
                """,
                (pid,),
            )
            self._conn.commit()
        return max(0, int(cur.rowcount or 0))

    def set_project_ads_excluded(self, project_id: int, excluded: bool) -> dict[str, int | bool]:
        # Меняет участие книги в рекламном пуле и при исключении точечно инвалидирует все её использования.
        pid = int(project_id or 0)
        if pid <= 0:
            raise ValueError("Проект не найден")
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone()
            if row is None:
                raise ValueError("Проект не найден")
            usage_row = self._conn.execute(
                "SELECT COUNT(*) FROM chapter_ad_projects WHERE advertised_project_id = ?",
                (pid,),
            ).fetchone()
            usage_count = int((usage_row[0] if usage_row else 0) or 0)
            self._conn.execute(
                "UPDATE projects SET ads_excluded = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (1 if excluded else 0, pid),
            )
            marked = 0
            if excluded:
                cur = self._conn.execute(
                    """
                    UPDATE chapter_ads
                    SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP
                    WHERE id IN (
                        SELECT chapter_ad_id
                        FROM chapter_ad_projects
                        WHERE advertised_project_id = ?
                    )
                    """,
                    (pid,),
                )
                marked = max(0, int(cur.rowcount or 0))
            self._conn.commit()
        return {"excluded": bool(excluded), "usage_count": usage_count, "marked_regen": marked}

    def upsert_chapter_ad(
        self,
        *,
        owner_project_id: int,
        rulate_chapter_id: int,
        chapter_url: str,
        ad_html: str,
        chosen_projects: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        needs_regen: bool = False,
        last_action: str = "",
        last_error: str = "",
    ) -> int:
        # После подтверждённого Rulate save атомарно заменяет mapping рекламного fragment-а.
        owner_id = int(owner_project_id or 0)
        chapter_id = int(rulate_chapter_id or 0)
        if owner_id <= 0 or chapter_id <= 0:
            raise ValueError("Некорректная глава для рекламного mapping")
        project_ids = self._chapter_ad_project_ids(chosen_projects)
        with self._lock:
            owner = self._conn.execute(
                """SELECT p.account_id, a.ads_settings_revision
                   FROM projects p LEFT JOIN rulate_accounts a ON a.id = p.account_id
                   WHERE p.id = ?""",
                (owner_id,),
            ).fetchone()
            owner_account_id = int((owner[0] if owner else 0) or 0)
            current_revision = int((owner[1] if owner else 0) or 0)
            # A different project card may edit the account pool while a browser
            # worker is saving an already prepared block. Keep that real mapping,
            # but do not clear the pending update for an obsolete snapshot.
            if any(
                isinstance(item, dict) and "ads_settings_revision" in item
                and int(item["ads_settings_revision"]) != current_revision
                for item in chosen_projects
            ):
                needs_regen = True
            if project_ids and owner_account_id > 0:
                placeholders = ",".join("?" for _ in project_ids)
                valid_rows = self._conn.execute(
                    f"""
                    SELECT id
                    FROM projects
                    WHERE id IN ({placeholders})
                      AND account_id = ?
                      AND COALESCE(ads_excluded, 0) = 0
                      AND TRIM(COALESCE(cover_url, '')) <> ''
                    """,
                    (*project_ids, owner_account_id),
                ).fetchall()
                valid_ids = {int(row[0] or 0) for row in valid_rows}
                project_ids = [candidate for candidate in project_ids if candidate in valid_ids]
            else:
                project_ids = []
            self._conn.execute(
                """
                INSERT INTO chapter_ads(
                    owner_project_id, rulate_chapter_id, chapter_url, ad_html, needs_regen,
                    last_action, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(owner_project_id, rulate_chapter_id) DO UPDATE SET
                    chapter_url = excluded.chapter_url,
                    ad_html = excluded.ad_html,
                    needs_regen = excluded.needs_regen,
                    last_action = excluded.last_action,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    owner_id, chapter_id, str(chapter_url or "").strip(), str(ad_html or ""),
                    1 if needs_regen else 0, str(last_action or "")[:80], str(last_error or "")[:4000],
                ),
            )
            row = self._conn.execute(
                "SELECT id FROM chapter_ads WHERE owner_project_id = ? AND rulate_chapter_id = ?",
                (owner_id, chapter_id),
            ).fetchone()
            chapter_ad_id = int(row[0] or 0) if row else 0
            self._conn.execute("DELETE FROM chapter_ad_projects WHERE chapter_ad_id = ?", (chapter_ad_id,))
            if project_ids:
                self._conn.executemany(
                    """
                    INSERT INTO chapter_ad_projects(chapter_ad_id, advertised_project_id, position)
                    VALUES (?, ?, ?)
                    """,
                    [(chapter_ad_id, pid, pos) for pos, pid in enumerate(project_ids)],
                )
            self._conn.commit()
        return chapter_ad_id

    def mark_chapter_ad_regen(
        self,
        *,
        owner_project_id: int,
        rulate_chapter_id: int,
        chapter_url: str = "",
        error: str = "",
    ) -> int:
        # Создаёт/обновляет stub даже если рекламный fragment не удалось сохранить, чтобы глава не потерялась.
        owner_id = int(owner_project_id or 0)
        chapter_id = int(rulate_chapter_id or 0)
        if owner_id <= 0 or chapter_id <= 0:
            return 0
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chapter_ads(
                    owner_project_id, rulate_chapter_id, chapter_url, needs_regen, last_error, updated_at
                ) VALUES (?, ?, ?, 1, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(owner_project_id, rulate_chapter_id) DO UPDATE SET
                    chapter_url = CASE WHEN TRIM(excluded.chapter_url) <> '' THEN excluded.chapter_url ELSE chapter_ads.chapter_url END,
                    needs_regen = 1,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (owner_id, chapter_id, str(chapter_url or "").strip(), str(error or "")[:4000]),
            )
            row = self._conn.execute(
                "SELECT id FROM chapter_ads WHERE owner_project_id = ? AND rulate_chapter_id = ?",
                (owner_id, chapter_id),
            ).fetchone()
            self._conn.commit()
        return int(row[0] or 0) if row else 0

    def clear_chapter_ad_regen_flag(self, owner_project_id: int, rulate_chapter_id: int) -> bool:
        # Снимает needs_regen без перезаписи mapping, когда проверка показала, что блок уже актуален.
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE chapter_ads
                SET needs_regen = 0, last_error = '', updated_at = CURRENT_TIMESTAMP
                WHERE owner_project_id = ? AND rulate_chapter_id = ?
                """,
                (int(owner_project_id or 0), int(rulate_chapter_id or 0)),
            )
            self._conn.commit()
        return int(cur.rowcount or 0) > 0

    def is_chapter_ad_mapping_same(
        self,
        owner_project_id: int,
        rulate_chapter_id: int,
        chosen_projects: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        *,
        ad_html: str | None = None,
    ) -> bool:
        # Compare both ordered project IDs and, when available, the rendered
        # HTML.  A cover change can leave the same four project IDs while the
        # fragment itself is stale, so mapping-only equality is insufficient.
        expected = self._chapter_ad_project_ids(chosen_projects)
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT id, ad_html FROM chapter_ads WHERE owner_project_id = ? AND rulate_chapter_id = ?",
                (int(owner_project_id or 0), int(rulate_chapter_id or 0)),
            ).fetchone()
            if row is None:
                return False
            rows = conn.execute(
                """
                SELECT advertised_project_id
                FROM chapter_ad_projects
                WHERE chapter_ad_id = ?
                ORDER BY position ASC, advertised_project_id ASC
                """,
                (int(row[0] or 0),),
            ).fetchall()
        actual = [int(item[0] or 0) for item in rows if int(item[0] or 0) > 0]
        if actual != expected:
            return False
        if ad_html is not None and str(row[1] or "") != str(ad_html or ""):
            return False
        return True

    def list_project_ad_chapter_targets(
        self,
        project_id: int,
        *,
        mode: str = "regen",
        rulate_chapter_ids: list[int] | tuple[int, ...] | None = None,
    ) -> list[dict[str, Any]]:
        # Возвращает browser targets для текущей книги: selected / regen / free / all.
        pid = int(project_id or 0)
        wanted = {int(value) for value in (rulate_chapter_ids or []) if int(value or 0) > 0}
        normalized_mode = str(mode or "regen").strip().lower()
        if normalized_mode not in {"selected", "regen", "free", "all"}:
            normalized_mode = "regen"
        conditions = ["r.project_id = ?", "r.rulate_chapter_id > 0"]
        params: list[Any] = [pid]
        if normalized_mode == "regen":
            conditions.append("COALESCE(a.needs_regen, 0) <> 0")
        elif normalized_mode == "free":
            conditions.append("COALESCE(r.is_paid, 0) = 0")
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT r.rulate_chapter_id, r.toc_order, r.chapter_number, r.chapter_title,
                       r.chapter_url, r.is_paid, r.is_delayed,
                       COALESCE(a.needs_regen, 0) AS needs_regen,
                       p.rulate_book_id
                FROM rulate_chapters r
                JOIN projects p ON p.id = r.project_id
                LEFT JOIN chapter_ads a
                  ON a.owner_project_id = r.project_id
                 AND a.rulate_chapter_id = r.rulate_chapter_id
                WHERE {' AND '.join(conditions)}
                ORDER BY r.toc_order ASC, r.rulate_chapter_id ASC
                """,
                tuple(params),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            rid = int(item.get("rulate_chapter_id") or 0)
            if normalized_mode == "selected" and rid not in wanted:
                continue
            url = str(item.get("chapter_url") or "").strip()
            if not url:
                book_id = int(item.get("rulate_book_id") or 0)
                url = f"https://tl.rulate.ru/book/{book_id}/{rid}" if book_id > 0 and rid > 0 else ""
            item["chapter_url"] = url
            result.append(item)
        return result

