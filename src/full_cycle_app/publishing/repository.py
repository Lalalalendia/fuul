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

class PublishingRepositoryMixin:
    def mark_publish_pending(self, *, project_source_id: int, chapter_indexes: list[int]) -> int:
        # Помечает только готовые переводы как ожидающие existing uploader.
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if not indexes:
            return 0
        placeholders = ",".join("?" for _ in indexes)
        with self._lock:
            cur = self._conn.execute(
                f"""
                UPDATE source_chapters
                SET publish_status = 'publishing', publish_error = '', updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index IN ({placeholders})
                  AND translation_status IN ('translated', 'edited') AND translated_text <> ''
                  AND publish_status <> 'published'
                """,
                (int(project_source_id or 0), *indexes),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)


    def record_published_rulate_chapter(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_index: int,
        rulate_chapter_id: int,
        chapter_number: int | None,
        chapter_title: str,
        chapter_html: str,
        is_paid: bool,
        is_delayed: bool,
    ) -> None:
        # Атомарно фиксирует provenance выкладки: source state + локальный Rulate TOC/text + точную source↔Rulate связь.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        source_index = int(chapter_index or 0)
        rid = int(rulate_chapter_id or 0)
        if pid <= 0 or source_id <= 0 or source_index <= 0 or rid <= 0:
            raise ValueError("Некорректный результат выкладки")
        title = str(chapter_title or "").strip() or f"Глава {source_index}"
        html_text = str(chapter_html or "")
        number_value = int(chapter_number) if isinstance(chapter_number, int) and chapter_number > 0 else None

        with self._lock:
            project = self._conn.execute(
                "SELECT rulate_book_id, rulate_url FROM projects WHERE id = ?", (pid,)
            ).fetchone()
            source = self._conn.execute(
                "SELECT 1 FROM project_sources WHERE id = ? AND project_id = ?", (source_id, pid)
            ).fetchone()
            if project is None or source is None:
                raise ValueError("Проект или источник для выкладки не найден")

            source_row = self._conn.execute(
                "SELECT 1 FROM source_chapters WHERE project_source_id = ? AND chapter_index = ?",
                (source_id, source_index),
            ).fetchone()
            if source_row is None:
                raise ValueError("Source-глава для фиксации выкладки не найдена")

            existing = self._conn.execute(
                "SELECT toc_order FROM rulate_chapters WHERE project_id = ? AND rulate_chapter_id = ?",
                (pid, rid),
            ).fetchone()
            if existing is not None:
                toc_order = max(1, int(existing["toc_order"] or 0))
            else:
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(toc_order), 0) + 1 AS next_order FROM rulate_chapters WHERE project_id = ?",
                    (pid,),
                ).fetchone()
                toc_order = max(1, int((row["next_order"] if row else 1) or 1))

            base_url = str(project["rulate_url"] or "").rstrip("/")
            chapter_url = f"{base_url}/{rid}" if base_url else f"https://tl.rulate.ru/book/{int(project['rulate_book_id'] or 0)}/{rid}"

            try:
                self._conn.execute(
                    """
                    UPDATE source_chapters
                    SET publish_status = 'published', publish_error = '', rulate_chapter_id = ?,
                        published_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id = ? AND chapter_index = ?
                    """,
                    (rid, source_id, source_index),
                )
                self._conn.execute(
                    """
                    INSERT INTO rulate_chapters(
                        project_id, toc_order, rulate_chapter_id, chapter_number, chapter_title, chapter_url,
                        is_paid, is_delayed, chapter_status, chapter_html, text_len, sync_status, last_error, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '3', ?, ?, 'synced', '', CURRENT_TIMESTAMP)
                    ON CONFLICT(project_id, rulate_chapter_id) DO UPDATE SET
                        toc_order = excluded.toc_order,
                        chapter_number = excluded.chapter_number,
                        chapter_title = excluded.chapter_title,
                        chapter_url = excluded.chapter_url,
                        is_paid = excluded.is_paid,
                        is_delayed = excluded.is_delayed,
                        chapter_status = '3',
                        chapter_html = excluded.chapter_html,
                        text_len = excluded.text_len,
                        sync_status = 'synced',
                        last_error = '',
                        fetched_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        pid, toc_order, rid, number_value, title, chapter_url,
                        1 if is_paid else 0, 1 if is_delayed else 0, html_text, len(html_text),
                    ),
                )
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO source_rulate_links(
                        project_id, project_source_id, source_chapter_index, rulate_chapter_id
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (pid, source_id, source_index, rid),
                )
                count_row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM rulate_chapters WHERE project_id = ?", (pid,)
                ).fetchone()
                self._conn.execute(
                    "UPDATE projects SET rulate_chapter_count = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (int((count_row["cnt"] if count_row else 0) or 0), pid),
                )
                self._refresh_project_runtime_summary_locked(pid)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise


    def mark_chapter_remote_created(self, *, project_source_id: int, chapter_index: int, rulate_chapter_id: int) -> None:
        # Сохраняет Rulate ID сразу после create, не объявляя выкладку успешной.
        # Если edit/save упадёт, следующий retry/run сможет продолжить эту же
        # удалённую главу и не создаст дубль.
        rid = int(rulate_chapter_id or 0)
        if rid <= 0:
            raise ValueError("Некорректный Rulate ID созданной главы")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET rulate_chapter_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                  AND publish_status <> 'published'
                """,
                (rid, int(project_source_id or 0), int(chapter_index or 0)),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Глава для фиксации Rulate ID не найдена")
            self._conn.commit()


    def mark_chapter_published(self, *, project_source_id: int, chapter_index: int, rulate_chapter_id: int) -> None:
        # Сохраняет terminal успешную выкладку одной главы и созданный site chapter ID.
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET publish_status = 'published', publish_error = '', rulate_chapter_id = ?,
                    published_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                (max(0, int(rulate_chapter_id or 0)), int(project_source_id or 0), int(chapter_index or 0)),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Глава для фиксации выкладки не найдена")
            self._conn.commit()


    def mark_chapter_publish_failed(self, *, project_source_id: int, chapter_index: int, error: str) -> None:
        # Сохраняет terminal ошибку existing uploader для одной главы.
        with self._lock:
            self._conn.execute(
                """
                UPDATE source_chapters
                SET publish_status = 'failed', publish_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                (str(error or ""), int(project_source_id or 0), int(chapter_index or 0)),
            )
            self._conn.commit()


    def finish_publish_pending(self, *, project_source_id: int, chapter_indexes: list[int], stopped: bool) -> int:
        # Закрывает незавершённые publishing rows после stop/critical worker exit.
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if not indexes:
            return 0
        placeholders = ",".join("?" for _ in indexes)
        status = "stopped" if stopped else "failed"
        error = "Выкладка остановлена пользователем" if stopped else "Uploader завершился до terminal результата главы"
        with self._lock:
            cur = self._conn.execute(
                f"""
                UPDATE source_chapters
                SET publish_status = ?, publish_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index IN ({placeholders}) AND publish_status = 'publishing'
                """,
                (status, error, int(project_source_id or 0), *indexes),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

