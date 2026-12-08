from __future__ import annotations

from .schema_sql import (
    AD_POLICY_REPAIR_SQL,
    COMPATIBILITY_OPERATIONS,
    BOOSTY_SCHEMA_SQL,
    EDITED_TRANSLATION_BACKFILL_SQL,
    INITIAL_SCHEMA_SQL,
    BOOK_LINKS_SCHEMA_SQL,
    BOOK_SOURCE_LINKS_SCHEMA_SQL,
    BOOK_FUNNEL_SCHEMA_SQL,
    TRANSLATOR_SCHEMA_SQL,
)


class SchemaRepositoryMixin:
    def _init_schema(self) -> None:
        # Создаёт ту же SQLite-схему и выполняет те же compatibility-операции в прежнем порядке.
        with self._lock:
            self._conn.executescript(INITIAL_SCHEMA_SQL)
            self._conn.executescript(BOOK_LINKS_SCHEMA_SQL)
            self._conn.executescript(BOOK_SOURCE_LINKS_SCHEMA_SQL)
            self._conn.executescript(BOOK_FUNNEL_SCHEMA_SQL)
            self._conn.executescript(TRANSLATOR_SCHEMA_SQL)
            self._conn.executescript(BOOSTY_SCHEMA_SQL)
            # Compatibility contains many columns from the same tables. Read a
            # table layout once per startup rather than issuing PRAGMA table_info
            # again for every individual column.
            columns_by_table: dict[str, set[str]] = {}
            for operation in COMPATIBILITY_OPERATIONS:
                kind = operation[0]
                if kind == "column":
                    _, table_name, column_name, sql_type = operation
                    columns = columns_by_table.get(table_name)
                    if columns is None:
                        columns = {
                            str(row[1])
                            for row in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()
                        }
                        columns_by_table[table_name] = columns
                    if column_name not in columns:
                        self._conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {sql_type}")
                        columns.add(column_name)
                    continue
                _, sql = operation
                self._conn.execute(sql)
            self._conn.execute(AD_POLICY_REPAIR_SQL)
            self._conn.execute(EDITED_TRANSLATION_BACKFILL_SQL)
            self._backfill_project_runtime_summary_locked()
            self._conn.commit()

    def _backfill_project_runtime_summary_locked(self) -> None:
        # Заполняет отсутствующие/устаревшие project-summary один раз после миграции вместо агрегации всех Rulate-глав при каждом UI refresh.
        missing = self._conn.execute(
            """
            SELECT 1
            FROM projects p
            LEFT JOIN project_runtime_summary prs ON prs.project_id = p.id
            WHERE prs.project_id IS NULL OR prs.summary_version < 2
            LIMIT 1
            """
        ).fetchone()
        if missing is None:
            return
        self._conn.execute(
            """
            WITH bounds AS (
                SELECT project_id,
                       COALESCE(MAX(CASE WHEN is_delayed = 0 THEN toc_order END), 0) AS last_non_delayed_order
                FROM rulate_chapters
                GROUP BY project_id
            ),
            summary AS (
                SELECT rc.project_id,
                       COALESCE(MAX(CASE
                           WHEN rc.is_delayed = 1
                            AND rc.toc_order > COALESCE(b.last_non_delayed_order, 0)
                            AND rc.scheduled_at <> ''
                           THEN rc.scheduled_at END), '') AS delayed_until,
                       COALESCE(SUM(CASE
                           WHEN rc.is_delayed = 1
                            AND rc.toc_order > COALESCE(b.last_non_delayed_order, 0)
                           THEN 1 ELSE 0 END), 0) AS delayed_chapter_count,
                       COUNT(*) AS rulate_local_total_count,
                       SUM(CASE WHEN rc.sync_status = 'synced' AND rc.text_len > 0 THEN 1 ELSE 0 END)
                           AS rulate_synced_chapter_count
                FROM rulate_chapters rc
                LEFT JOIN bounds b ON b.project_id = rc.project_id
                GROUP BY rc.project_id
            )
            INSERT INTO project_runtime_summary(
                project_id, delayed_until, delayed_chapter_count,
                rulate_local_total_count, rulate_synced_chapter_count, summary_version, updated_at
            )
            SELECT p.id,
                   COALESCE(s.delayed_until, ''),
                   COALESCE(s.delayed_chapter_count, 0),
                   COALESCE(s.rulate_local_total_count, 0),
                   COALESCE(s.rulate_synced_chapter_count, 0),
                   2, CURRENT_TIMESTAMP
            FROM projects p
            LEFT JOIN summary s ON s.project_id = p.id
            WHERE NOT EXISTS (
                SELECT 1 FROM project_runtime_summary prs
                WHERE prs.project_id = p.id AND prs.summary_version >= 2
            )
            ON CONFLICT(project_id) DO UPDATE SET
                delayed_until = excluded.delayed_until,
                delayed_chapter_count = excluded.delayed_chapter_count,
                rulate_local_total_count = excluded.rulate_local_total_count,
                rulate_synced_chapter_count = excluded.rulate_synced_chapter_count,
                summary_version = excluded.summary_version,
                updated_at = CURRENT_TIMESTAMP
            """
        )


    def _refresh_project_runtime_summary_locked(self, project_id: int) -> None:
        # Пересчитывает только summary изменившегося проекта после записи Rulate TOC/публикации/удаления.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        row = self._conn.execute(
            """
            WITH bounds AS (
                SELECT COALESCE(MAX(CASE WHEN is_delayed = 0 THEN toc_order END), 0) AS last_non_delayed_order
                FROM rulate_chapters
                WHERE project_id = ?
            )
            SELECT
                COALESCE(MAX(CASE
                    WHEN rc.is_delayed = 1
                     AND rc.toc_order > b.last_non_delayed_order
                     AND rc.scheduled_at <> ''
                    THEN rc.scheduled_at END), '') AS delayed_until,
                COALESCE(SUM(CASE
                    WHEN rc.is_delayed = 1 AND rc.toc_order > b.last_non_delayed_order
                    THEN 1 ELSE 0 END), 0) AS delayed_chapter_count,
                COUNT(rc.id) AS rulate_local_total_count,
                COALESCE(SUM(CASE
                    WHEN rc.sync_status = 'synced' AND rc.text_len > 0 THEN 1 ELSE 0
                END), 0) AS rulate_synced_chapter_count
            FROM rulate_chapters rc
            CROSS JOIN bounds b
            WHERE rc.project_id = ?
            """,
            (pid, pid),
        ).fetchone()
        self._conn.execute(
            """
            INSERT INTO project_runtime_summary(
                project_id, delayed_until, delayed_chapter_count,
                rulate_local_total_count, rulate_synced_chapter_count, summary_version, updated_at
            ) VALUES (?, ?, ?, ?, ?, 2, CURRENT_TIMESTAMP)
            ON CONFLICT(project_id) DO UPDATE SET
                delayed_until = excluded.delayed_until,
                delayed_chapter_count = excluded.delayed_chapter_count,
                rulate_local_total_count = excluded.rulate_local_total_count,
                rulate_synced_chapter_count = excluded.rulate_synced_chapter_count,
                summary_version = 2,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                pid,
                str((row["delayed_until"] if row else "") or ""),
                int((row["delayed_chapter_count"] if row else 0) or 0),
                int((row["rulate_local_total_count"] if row else 0) or 0),
                int((row["rulate_synced_chapter_count"] if row else 0) or 0),
            ),
        )


    def _ensure_column_locked(self, table_name: str, column_name: str, sql_type: str) -> None:
        # Добавляет колонку в существующую SQLite-БД без отдельной миграции для раннего локального проекта.
        columns = {str(row[1]) for row in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
        if column_name not in columns:
            self._conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {sql_type}")
            self._conn.commit()
