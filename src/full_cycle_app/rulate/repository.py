from __future__ import annotations
import hashlib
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
class RulateChaptersRepositoryMixin:
    def update_rulate_book_taxonomy(
        self, project_id: int, *, genres: list[str] | None = None, tags: list[str] | None = None,
        bookmark_count: int | None = None,
    ) -> dict[str, bool]:
        """Save only recognized taxonomy fields; never touch chapters/cover.

        None means Rulate did not expose the field, not that it was empty.
        An explicit [] is a verified empty list and may be persisted.
        """
        pid = int(project_id or 0)
        if genres is None and tags is None and bookmark_count is None:
            raise ValueError("На странице Rulate не распознаны жанры, теги и закладки")
        if bookmark_count is not None and int(bookmark_count) < 0:
            raise ValueError("Число закладок не может быть отрицательным")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is None:
                raise ValueError("Rulate-проект не найден")
            values: list[Any] = []
            set_parts = ["updated_at = CURRENT_TIMESTAMP"]
            if genres is not None or tags is not None:
                set_parts.append("rulate_metadata_checked_at = CURRENT_TIMESTAMP")
            if bookmark_count is not None:
                set_parts.extend(["rulate_bookmark_count = ?", "rulate_bookmark_checked_at = CURRENT_TIMESTAMP"])
                values.append(int(bookmark_count))
            if genres is not None:
                set_parts.extend(["rulate_genres_json = ?", "rulate_genres_seen = 1"])
                values.append(json.dumps(genres, ensure_ascii=False))
            if tags is not None:
                set_parts.extend(["rulate_tags_json = ?", "rulate_tags_seen = 1"])
                values.append(json.dumps(tags, ensure_ascii=False))
            self._conn.execute(
                f"UPDATE projects SET {', '.join(set_parts)} WHERE id = ?", (*values, pid),
            )
            self._conn.commit()
        return {"genres_updated": genres is not None, "tags_updated": tags is not None}

    def replace_rulate_chapter_snapshot(
        self,
        project_id: int,
        chapters: list[dict[str, Any]],
        *,
        cover_url: str = "",
        genres: list[str] | None = None,
        tags: list[str] | None = None,
        site_status: str = "",
        lifecycle_status: str | None = None,
        bookmark_count: int | None = None,
    ) -> int:
        # Заменяет Rulate TOC snapshot, сохраняя уже скачанный текст для неизменившихся chapter ids.
        pid = int(project_id or 0)
        rows = [dict(item) for item in chapters if isinstance(item, dict)]
        with self._lock:
            if self._conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is None:
                raise ValueError("Rulate-проект не найден")
            chapter_ids = []
            payload = []
            for order_index, item in enumerate(rows, start=1):
                chapter_id = int(item.get("rulate_chapter_id") or 0)
                chapter_url = str(item.get("chapter_url") or "").strip()
                if chapter_id <= 0 or not chapter_url:
                    continue
                chapter_ids.append(chapter_id)
                payload.append((
                    pid, int(item.get("toc_order") or order_index), chapter_id,
                    item.get("chapter_number"), str(item.get("chapter_title") or "").strip(), chapter_url,
                    1 if item.get("is_paid") else 0, 1 if item.get("is_delayed") else 0,
                    str(item.get("scheduled_at") or "").strip(), str(item.get("scheduled_text") or "").strip(),
                    str(item.get("chapter_status") or "3"),
                ))
            # До замены snapshot запоминаем исчезнувшие site chapter ids. Если главу удалили
            # вручную на Rulate, локальный source row не должен навсегда оставаться published:
            # после свежего TOC sync такой перевод снова становится доступен для обычной выкладки.
            previous_ids = {
                int(row[0] or 0)
                for row in self._conn.execute(
                    "SELECT rulate_chapter_id FROM rulate_chapters WHERE project_id = ?",
                    (pid,),
                ).fetchall()
                if int(row[0] or 0) > 0
            }
            current_ids = {int(value) for value in chapter_ids if int(value or 0) > 0}
            removed_ids = sorted(previous_ids - current_ids)
            if removed_ids:
                placeholders = ",".join("?" for _ in removed_ids)
                self._conn.execute(
                    f"""
                    INSERT INTO rulate_rescued_chapters (
                        project_id, rulate_chapter_id, toc_order, chapter_number,
                        chapter_title, chapter_url, is_paid, is_delayed,
                        chapter_html, text_len, sync_status, fetched_at
                    )
                    SELECT project_id, rulate_chapter_id, toc_order, chapter_number,
                           chapter_title, chapter_url, is_paid, is_delayed,
                           chapter_html, text_len, sync_status, fetched_at
                    FROM rulate_chapters
                    WHERE project_id = ? AND rulate_chapter_id IN ({placeholders})
                    ON CONFLICT(project_id, rulate_chapter_id) DO UPDATE SET
                        toc_order = excluded.toc_order,
                        chapter_number = excluded.chapter_number,
                        chapter_title = excluded.chapter_title,
                        chapter_url = excluded.chapter_url,
                        is_paid = excluded.is_paid,
                        is_delayed = excluded.is_delayed,
                        chapter_html = CASE WHEN LENGTH(TRIM(excluded.chapter_html)) > 0
                            THEN excluded.chapter_html ELSE rulate_rescued_chapters.chapter_html END,
                        text_len = MAX(rulate_rescued_chapters.text_len, excluded.text_len),
                        sync_status = CASE WHEN LENGTH(TRIM(excluded.chapter_html)) > 0
                            THEN excluded.sync_status ELSE rulate_rescued_chapters.sync_status END,
                        fetched_at = CASE WHEN LENGTH(TRIM(excluded.chapter_html)) > 0
                            THEN excluded.fetched_at ELSE rulate_rescued_chapters.fetched_at END,
                        rescued_at = CURRENT_TIMESTAMP
                    """,
                    (pid, *removed_ids),
                )
            if payload:
                self._conn.executemany(
                    """
                    INSERT INTO rulate_chapters(
                        project_id, toc_order, rulate_chapter_id, chapter_number, chapter_title, chapter_url,
                        is_paid, is_delayed, scheduled_at, scheduled_text, chapter_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, rulate_chapter_id) DO UPDATE SET
                        toc_order = excluded.toc_order,
                        chapter_number = excluded.chapter_number,
                        chapter_title = excluded.chapter_title,
                        chapter_url = excluded.chapter_url,
                        is_paid = excluded.is_paid,
                        is_delayed = excluded.is_delayed,
                        scheduled_at = excluded.scheduled_at,
                        scheduled_text = excluded.scheduled_text,
                        chapter_status = excluded.chapter_status,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    payload,
                )
                placeholders = ",".join("?" for _ in chapter_ids)
                self._conn.execute(
                    f"DELETE FROM rulate_chapters WHERE project_id = ? AND rulate_chapter_id NOT IN ({placeholders})",
                    (pid, *chapter_ids),
                )
            else:
                self._conn.execute("DELETE FROM rulate_chapters WHERE project_id = ?", (pid,))
            # Reconcile local publish state against the *fresh site snapshot*, not only against
            # the previous rulate_chapters cache.  The previous cache may already be empty when
            # the user installed an update after manually deleting chapters on Rulate; in that
            # case stale source_chapters.publish_status='published' rows must still be released.
            if current_ids:
                current_placeholders = ",".join("?" for _ in current_ids)
                self._conn.execute(
                    f"""
                    UPDATE source_chapters
                    SET publish_status = '', publish_error = '', rulate_chapter_id = 0,
                        published_at = '', updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id IN (SELECT id FROM project_sources WHERE project_id = ?)
                      AND publish_status IN ('published', 'publishing')
                      AND (rulate_chapter_id <= 0 OR rulate_chapter_id NOT IN ({current_placeholders}))
                    """,
                    (pid, *sorted(current_ids)),
                )
            else:
                # A successful full TOC snapshot with zero chapters means that none of the local
                # published markers can still be backed by a remote chapter.  This also repairs
                # old rows where publish_status survived but rulate_chapter_id was already lost.
                self._conn.execute(
                    """
                    UPDATE source_chapters
                    SET publish_status = '', publish_error = '', rulate_chapter_id = 0,
                        published_at = '', updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id IN (SELECT id FROM project_sources WHERE project_id = ?)
                      AND publish_status IN ('published', 'publishing')
                    """,
                    (pid,),
                )
            # Ad mappings for chapters that no longer exist remotely are stale as well.
            if removed_ids:
                removed_placeholders = ",".join("?" for _ in removed_ids)
                self._conn.execute(
                    f"DELETE FROM chapter_ads WHERE owner_project_id = ? AND rulate_chapter_id IN ({removed_placeholders})",
                    (pid, *removed_ids),
                )
            self._conn.execute(
                """
                DELETE FROM source_rulate_links
                WHERE project_id = ?
                  AND rulate_chapter_id NOT IN (
                      SELECT rulate_chapter_id FROM rulate_chapters WHERE project_id = ?
                  )
                """,
                (pid, pid),
            )
            clean_cover = str(cover_url or "").strip()
            if clean_cover:
                current_cover_row = self._conn.execute(
                    "SELECT cover_url FROM projects WHERE id = ?",
                    (pid,),
                ).fetchone()
                current_cover = str((current_cover_row[0] if current_cover_row else "") or "").strip()
                if current_cover != clean_cover:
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
            clean_site_status = str(site_status or "").strip()
            lifecycle = str(lifecycle_status or "").strip().lower()
            if lifecycle and lifecycle not in {"active", "completed", "archive"}:
                raise ValueError("Некорректное состояние проекта")
            set_parts = ["rulate_chapter_count = ?", "updated_at = CURRENT_TIMESTAMP"]
            values: list[Any] = [len(payload)]
            if bookmark_count is not None:
                if int(bookmark_count) < 0:
                    raise ValueError("Число закладок не может быть отрицательным")
                set_parts.extend(["rulate_bookmark_count = ?", "rulate_bookmark_checked_at = CURRENT_TIMESTAMP"])
                values.append(int(bookmark_count))
            if clean_cover:
                set_parts.append("cover_url = ?")
                values.append(clean_cover)
            if clean_site_status:
                set_parts.append("rulate_site_status = ?")
                values.append(clean_site_status)
            if lifecycle:
                set_parts.append("lifecycle_status = ?")
                values.append(lifecycle)
            # None signifies that taxonomy selectors were absent; do not wipe a
            # previously verified snapshot when Rulate changes its layout.
            if genres is not None:
                set_parts.extend(["rulate_genres_json = ?", "rulate_genres_seen = 1"])
                values.append(json.dumps(genres, ensure_ascii=False))
            if tags is not None:
                set_parts.extend(["rulate_tags_json = ?", "rulate_tags_seen = 1"])
                values.append(json.dumps(tags, ensure_ascii=False))
            if genres is not None or tags is not None:
                set_parts.append("rulate_metadata_checked_at = CURRENT_TIMESTAMP")
            values.append(pid)
            self._conn.execute(
                f"UPDATE projects SET {', '.join(set_parts)} WHERE id = ?",
                tuple(values),
            )
            self._refresh_project_runtime_summary_locked(pid)
            self._conn.commit()
        return len(payload)
    def list_rulate_rescued_chapters(self, project_id: int) -> list[dict[str, Any]]:
        # Local rescue copies must survive a later site TOC deletion.
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM rulate_rescued_chapters WHERE project_id = ? "
                "ORDER BY toc_order, rulate_chapter_id", (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]
    def get_rulate_book_cover(self, project_id: int, *, include_bytes: bool = True) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            columns = "*" if include_bytes else "project_id, source_url, extension, sha256, downloaded_at"
            row = conn.execute(
                f"SELECT {columns} FROM rulate_book_cover_files WHERE project_id = ?",
                (int(project_id or 0),),
            ).fetchone()
        return dict(row) if row else None
    def save_rulate_book_cover(self, project_id: int, source_url: str, data: bytes, extension: str) -> None:
        # Only validated image bytes should be passed by the network adapter.
        pid = int(project_id or 0)
        payload = bytes(data)
        ext = str(extension).strip().lower()
        if not payload or len(payload) > 12 * 1024 * 1024 or ext not in {"jpg", "png", "gif", "webp"}:
            raise ValueError("Некорректные данные обложки")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rulate_book_cover_files(project_id, source_url, extension, sha256, content)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    source_url = excluded.source_url,
                    extension = excluded.extension,
                    sha256 = excluded.sha256,
                    content = excluded.content,
                    downloaded_at = CURRENT_TIMESTAMP
                """,
                (pid, str(source_url), ext, hashlib.sha256(payload).hexdigest(), payload),
            )
            self._conn.commit()
    def list_rulate_chapters(self, project_id: int) -> list[RulateChapterRow]:
        # Возвращает Rulate-side TOC snapshot проекта в исходном порядке сайта вместе с сохранённым HTML.
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM rulate_chapters WHERE project_id = ? ORDER BY toc_order ASC, id ASC",
                (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]
    def get_rulate_chapter_local_text(self, project_id: int, rulate_chapter_id: int) -> dict[str, Any] | None:
        # Fetch one saved chapter on demand; never load the entire book into a table view.
        pid = int(project_id or 0)
        rid = int(rulate_chapter_id or 0)
        if pid <= 0 or rid <= 0:
            return None
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT rulate_chapter_id, chapter_title, chapter_html,
                       text_len, sync_status, last_error, fetched_at
                FROM rulate_chapters
                WHERE project_id = ? AND rulate_chapter_id = ?
                LIMIT 1
                """,
                (pid, rid),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_rulate_chapter_metadata(self, project_id: int) -> list[dict[str, Any]]:
        # Возвращает лёгкий Rulate TOC без chapter_html, чтобы карточка проекта не материализовала тексты всей книги.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, project_id, toc_order, rulate_chapter_id, chapter_number, chapter_title, chapter_url,
                       is_paid, is_delayed, scheduled_at, scheduled_text, chapter_status, text_len, sync_status, last_error, fetched_at, updated_at
                FROM rulate_chapters
                WHERE project_id = ?
                ORDER BY toc_order ASC, id ASC
                """,
                (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]
    def add_source_rulate_links(
        self,
        project_id: int,
        project_source_id: int,
        source_chapter_indexes: list[int],
        rulate_chapter_ids: list[int],
    ) -> int:
        # Сохраняет ручную N:M-связь source↔Rulate как множество пар; никакого автоматического выравнивания не выполняется.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        source_indexes = sorted({int(value) for value in source_chapter_indexes if int(value or 0) > 0})
        rulate_ids = sorted({int(value) for value in rulate_chapter_ids if int(value or 0) > 0})
        if pid <= 0 or source_id <= 0 or not source_indexes or not rulate_ids:
            raise ValueError("Для связи выберите главы источника и Rulate")
        with self._lock:
            source = self._conn.execute(
                "SELECT 1 FROM project_sources WHERE id = ? AND project_id = ?", (source_id, pid)
            ).fetchone()
            if source is None:
                raise ValueError("Источник не принадлежит проекту")
            placeholders = ",".join("?" for _ in rulate_ids)
            found = self._conn.execute(
                f"SELECT COUNT(*) FROM rulate_chapters WHERE project_id = ? AND rulate_chapter_id IN ({placeholders})",
                (pid, *rulate_ids),
            ).fetchone()
            if int(found[0] or 0) != len(rulate_ids):
                raise ValueError("Часть выбранных глав Rulate отсутствует в последнем TOC snapshot")
            payload = [
                (pid, source_id, source_index, rulate_id)
                for source_index in source_indexes
                for rulate_id in rulate_ids
            ]
            self._conn.executemany(
                """
                INSERT OR IGNORE INTO source_rulate_links(
                    project_id, project_source_id, source_chapter_index, rulate_chapter_id
                ) VALUES (?, ?, ?, ?)
                """,
                payload,
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT COUNT(*) FROM source_rulate_links WHERE project_id = ? AND project_source_id = ?",
                (pid, source_id),
            ).fetchone()
        return int(row[0] or 0) if row else 0
    def remove_source_rulate_links(
        self, project_id: int, project_source_id: int, rulate_chapter_ids: list[int]
    ) -> int:
        # Удаляет ручные связи выбранных Rulate-глав только для текущего source проекта.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        rulate_ids = sorted({int(value) for value in rulate_chapter_ids if int(value or 0) > 0})
        if pid <= 0 or source_id <= 0 or not rulate_ids:
            return 0
        placeholders = ",".join("?" for _ in rulate_ids)
        with self._lock:
            cur = self._conn.execute(
                f"""
                DELETE FROM source_rulate_links
                WHERE project_id = ? AND project_source_id = ?
                  AND rulate_chapter_id IN ({placeholders})
                """,
                (pid, source_id, *rulate_ids),
            )
            self._conn.commit()
        return max(0, int(cur.rowcount or 0))
    def list_source_rulate_links(self, project_id: int, project_source_id: int | None = None) -> list[dict[str, Any]]:
        # Возвращает ручные связи с Rulate toc_order/title для отображения в обеих вкладках карточки.
        pid = int(project_id or 0)
        params: list[Any] = [pid]
        source_filter = ""
        if project_source_id is not None:
            source_filter = "AND l.project_source_id = ?"
            params.append(int(project_source_id or 0))
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT l.project_id, l.project_source_id, l.source_chapter_index, l.rulate_chapter_id,
                       COALESCE(r.toc_order, 0) AS rulate_toc_order,
                       COALESCE(r.chapter_title, '') AS rulate_chapter_title
                FROM source_rulate_links l
                LEFT JOIN rulate_chapters r
                  ON r.project_id = l.project_id AND r.rulate_chapter_id = l.rulate_chapter_id
                WHERE l.project_id = ? {source_filter}
                ORDER BY l.source_chapter_index ASC, r.toc_order ASC, l.rulate_chapter_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]
    def list_rulate_chapters_pending_text(self, project_id: int) -> list[dict[str, Any]]:
        # Возвращает только Rulate-главы без durable текста; уже synced главы массовый fetch повторно не открывает.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, project_id, toc_order, rulate_chapter_id, chapter_number, chapter_title, chapter_url,
                       is_paid, is_delayed, scheduled_at, scheduled_text, chapter_status, text_len, sync_status, last_error, fetched_at, updated_at
                FROM rulate_chapters
                WHERE project_id = ?
                  AND NOT (sync_status = 'synced' AND text_len > 0)
                ORDER BY toc_order ASC, id ASC
                """,
                (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]
    def apply_rulate_text_sync_batch(
        self,
        project_id: int,
        *,
        successes: list[tuple[int, str]] | None = None,
        failures: list[tuple[int, str]] | None = None,
    ) -> dict[str, int]:
        # Фиксирует пачку Rulate text-fetch результатов одной SQLite-транзакцией вместо commit на каждую главу.
        pid = int(project_id or 0)
        ok_rows = []
        for chapter_id, chapter_html in successes or []:
            cid = int(chapter_id or 0)
            html_text = str(chapter_html or "")
            if cid > 0 and html_text:
                ok_rows.append((html_text, len(html_text), pid, cid))
        error_rows = []
        for chapter_id, error in failures or []:
            cid = int(chapter_id or 0)
            if cid > 0:
                error_rows.append((str(error or "")[:4000], pid, cid))
        if not ok_rows and not error_rows:
            return {"synced": 0, "failed": 0}
        with self._lock:
            if ok_rows:
                self._conn.executemany(
                    """
                    UPDATE rulate_chapters
                    SET chapter_html = ?, text_len = ?, sync_status = 'synced', last_error = '',
                        fetched_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                    WHERE project_id = ? AND rulate_chapter_id = ?
                    """,
                    ok_rows,
                )
            if error_rows:
                self._conn.executemany(
                    """
                    UPDATE rulate_chapters
                    SET sync_status = 'error', last_error = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE project_id = ? AND rulate_chapter_id = ?
                    """,
                    error_rows,
                )
            self._refresh_project_runtime_summary_locked(pid)
            self._conn.commit()
        return {"synced": len(ok_rows), "failed": len(error_rows)}
    def save_rulate_chapter_text(self, project_id: int, rulate_chapter_id: int, chapter_html: str) -> None:
        # Сохраняет скачанный Rulate HTML и terminal synced-state конкретной главы.
        pid = int(project_id or 0)
        chapter_id = int(rulate_chapter_id or 0)
        html_text = str(chapter_html or "")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE rulate_chapters
                SET chapter_html = ?, text_len = ?, sync_status = 'synced', last_error = '',
                    fetched_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_id = ? AND rulate_chapter_id = ?
                """,
                (html_text, len(html_text), pid, chapter_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"Rulate chapter {chapter_id} не найден в TOC snapshot")
            self._refresh_project_runtime_summary_locked(pid)
            self._conn.commit()
    def mark_rulate_chapter_text_failed(self, project_id: int, rulate_chapter_id: int, error: str) -> None:
        # Сохраняет диагностическую ошибку скачивания Rulate-главы без удаления прежнего текста.
        with self._lock:
            self._conn.execute(
                """
                UPDATE rulate_chapters
                SET sync_status = 'error', last_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_id = ? AND rulate_chapter_id = ?
                """,
                (str(error or "")[:4000], int(project_id or 0), int(rulate_chapter_id or 0)),
            )
            self._refresh_project_runtime_summary_locked(int(project_id or 0))
            self._conn.commit()
    def rulate_sync_counts(self, project_id: int) -> dict[str, int]:
        # Возвращает компактные TOC/text counters для project card без чтения HTML payload.
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN sync_status = 'synced' AND text_len > 0 THEN 1 ELSE 0 END) AS synced,
                       SUM(CASE WHEN sync_status = 'error' THEN 1 ELSE 0 END) AS failed
                FROM rulate_chapters
                WHERE project_id = ?
                """,
                (int(project_id or 0),),
            ).fetchone()
        return {
            "total": int((row["total"] if row else 0) or 0),
            "synced": int((row["synced"] if row else 0) or 0),
            "failed": int((row["failed"] if row else 0) or 0),
        }
