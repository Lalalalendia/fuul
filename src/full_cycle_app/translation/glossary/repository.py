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

class GlossaryRepositoryMixin:
    def replace_project_glossary(self, project_id: int, glossary: list[dict[str, Any]]) -> int:
        # Атомарно заменяет локальную DB-копию project glossary результатом штатного Gemini glossary pipeline.
        pid = int(project_id or 0)
        rows: list[tuple] = []
        seen: set[str] = set()
        for item in glossary:
            original = str(item.get("original") or "").strip()
            if not original or original in seen:
                continue
            seen.add(original)
            rows.append((pid, original, str(item.get("rus") or item.get("translation") or ""), str(item.get("note") or "")))
        with self._lock:
            self._conn.execute("DELETE FROM project_glossary WHERE project_id = ?", (pid,))
            if rows:
                self._conn.executemany(
                    "INSERT INTO project_glossary(project_id, original, rus, note) VALUES (?, ?, ?, ?)",
                    rows,
                )
            self._conn.commit()
        return len(rows)


    def list_project_glossary(self, project_id: int) -> list[dict[str, Any]]:
        # Возвращает стабильную локальную копию project glossary в алфавитном порядке source-term.
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT original, rus, note, updated_at FROM project_glossary WHERE project_id = ? ORDER BY original COLLATE NOCASE ASC",
                (int(project_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]


    def mark_glossary_chapters_processed(
        self,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int] | set[int] | tuple[int, ...],
    ) -> int:
        # Durable coverage для autorun: manual glossary может повторять главы, а автоматический использует это как skip-set.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if pid <= 0 or source_id <= 0 or not indexes:
            return 0
        rows = [(pid, source_id, index) for index in indexes]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO project_glossary_chapters(project_id, project_source_id, source_chapter_index)
                VALUES (?, ?, ?)
                ON CONFLICT(project_id, project_source_id, source_chapter_index) DO UPDATE SET
                    processed_at = CURRENT_TIMESTAMP
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)


    def list_glossary_processed_chapter_indexes(self, project_id: int, project_source_id: int) -> set[int]:
        # Возвращает главы, успешно прошедшие terminal glossary pipeline хотя бы один раз.
        pid = int(project_id or 0)
        source_id = int(project_source_id or 0)
        if pid <= 0 or source_id <= 0:
            return set()
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT source_chapter_index
                FROM project_glossary_chapters
                WHERE project_id = ? AND project_source_id = ?
                ORDER BY source_chapter_index ASC
                """,
                (pid, source_id),
            ).fetchall()
        return {int(row["source_chapter_index"] or 0) for row in rows if int(row["source_chapter_index"] or 0) > 0}

