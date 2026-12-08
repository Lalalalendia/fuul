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

class QualityRepositoryMixin:
    def save_translation_qc(
        self,
        *,
        project_source_id: int,
        chapter_index: int,
        qc: dict[str, Any],
    ) -> None:
        # Сохраняет builder-QC одной переведённой главы в project SQLite.
        source_id = int(project_source_id or 0)
        index = int(chapter_index or 0)
        if source_id <= 0 or index <= 0:
            raise ValueError("Некорректная глава для QC")
        payload = qc if isinstance(qc, dict) else {}
        qc_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET translation_qc_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text <> ''
                """,
                (qc_json, source_id, index),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Переведённая глава для QC не найдена")
            self._conn.commit()


    def save_translation_qc_batch(
        self,
        *,
        project_source_id: int,
        qc_by_chapter_index: dict[int, dict[str, Any]],
    ) -> int:
        # Сохраняет полный builder-QC проекта одной batch-транзакцией по индексам переведённых глав.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id для QC")
        rows: list[tuple[str, int, int]] = []
        for raw_index, qc in qc_by_chapter_index.items():
            index = int(raw_index or 0)
            if index <= 0:
                continue
            payload = qc if isinstance(qc, dict) else {}
            rows.append((json.dumps(payload, ensure_ascii=False, separators=(",", ":")), source_id, index))
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                """
                UPDATE source_chapters
                SET translation_qc_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text <> ''
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)

