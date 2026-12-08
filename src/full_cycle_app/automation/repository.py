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

class AutomationRepositoryMixin:
    def list_automation_project_overview(self) -> list[dict[str, Any]]:
        # Build the autorun chooser in one query instead of sources/state/rulate N+1 reads per project.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                WITH ranked_sources AS (
                    SELECT
                        ps.id AS project_source_id, ps.project_id, ps.source_book_id, ps.toc_count,
                        ROW_NUMBER() OVER (
                            PARTITION BY ps.project_id ORDER BY ps.is_primary DESC, ps.id ASC
                        ) AS rn
                    FROM project_sources ps
                ),
                rulate_numbered AS (
                    SELECT project_id, COALESCE(MAX(chapter_number), 0) AS max_chapter_number
                    FROM rulate_chapters
                    WHERE chapter_number IS NOT NULL AND chapter_number > 0
                    GROUP BY project_id
                ),
                source_stats AS (
                    SELECT
                        project_source_id,
                        COUNT(*) AS observed_chapters,
                        CAST(AVG(
                            CASE
                                WHEN COALESCE(edited_text_len, 0) > 0 THEN edited_text_len
                                WHEN COALESCE(normalized_text_len, 0) > 0 THEN normalized_text_len
                                WHEN COALESCE(text_len, 0) > 0 THEN text_len
                                ELSE NULL
                            END
                        ) AS INTEGER) AS avg_source_chars
                    FROM source_chapters
                    WHERE COALESCE(edited_text_len, 0) > 0 OR COALESCE(normalized_text_len, 0) > 0 OR COALESCE(text_len, 0) > 0
                    GROUP BY project_source_id
                )
                SELECT
                    p.*,
                    COALESCE(a.login, '') AS account_login,
                    COALESCE(rs.project_source_id, 0) AS project_source_id,
                    COALESCE(rs.source_book_id, 0) AS source_book_id,
                    COALESCE(rs.toc_count, 0) AS source_toc_count,
                    COALESCE(st.last_auto_chapter_index, 0) AS last_auto_chapter_index,
                    COALESCE(st.last_auto_rulate_id, 0) AS last_auto_rulate_id,
                    COALESCE(rn.max_chapter_number, 0) AS max_rulate_chapter_number,
                    COALESCE(ss.observed_chapters, 0) AS observed_source_chapters,
                    COALESCE(ss.avg_source_chars, 0) AS avg_source_chars
                FROM projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                LEFT JOIN ranked_sources rs ON rs.project_id = p.id AND rs.rn = 1
                LEFT JOIN automation_project_state st ON st.project_id = p.id
                LEFT JOIN rulate_numbered rn ON rn.project_id = p.id
                LEFT JOIN source_stats ss ON ss.project_source_id = rs.project_source_id
                ORDER BY p.id ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_automation_project_state(self, project_id: int) -> dict[str, Any]:
        # Возвращает durable cursor авторежима; отсутствие строки эквивалентно первому запуску.
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM automation_project_state WHERE project_id = ?", (pid,)
            ).fetchone()
        return dict(row) if row else {
            "project_id": pid,
            "last_auto_chapter_index": 0,
            "last_auto_rulate_id": 0,
            "updated_at": "",
        }

    def set_automation_cursor(self, project_id: int, chapter_index: int, *, rulate_chapter_id: int = 0) -> None:
        # Двигает cursor только вперёд; это позволяет безопасно повторять chapter-published callbacks.
        pid = int(project_id or 0)
        index = max(0, int(chapter_index or 0))
        rid = max(0, int(rulate_chapter_id or 0))
        if pid <= 0 or index <= 0:
            return
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO automation_project_state(project_id, last_auto_chapter_index, last_auto_rulate_id)
                VALUES (?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    last_auto_chapter_index = CASE
                        WHEN excluded.last_auto_chapter_index > automation_project_state.last_auto_chapter_index
                        THEN excluded.last_auto_chapter_index ELSE automation_project_state.last_auto_chapter_index END,
                    last_auto_rulate_id = CASE
                        WHEN excluded.last_auto_chapter_index >= automation_project_state.last_auto_chapter_index
                        THEN excluded.last_auto_rulate_id ELSE automation_project_state.last_auto_rulate_id END,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (pid, index, rid),
            )
            self._conn.commit()

    def create_automation_run(self, plan: list[dict[str, Any]]) -> int:
        # Создаёт один durable run. API keys намеренно не сохраняются в project DB.
        clean_plan = [dict(item) for item in plan if isinstance(item, dict)]
        if not clean_plan:
            raise ValueError("Пустой план авторежима")
        with self._lock:
            active = self._conn.execute(
                "SELECT id FROM automation_runs WHERE status IN ('running', 'paused', 'failed') ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if active is not None:
                raise RuntimeError("Уже существует незавершённый запуск авторежима")
            cur = self._conn.execute(
                """
                INSERT INTO automation_runs(status, current_project_id, current_stage, current_chapter, plan_json, last_error)
                VALUES ('running', 0, 'created', 0, ?, '')
                """,
                (json.dumps(clean_plan, ensure_ascii=False, separators=(",", ":")),),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_automation_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        # История запусков нужна отдельному журналу autorun, включая уже completed/cancelled runs.
        clean_limit = max(1, min(500, int(limit or 50)))
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM automation_runs ORDER BY id DESC LIMIT ?",
                (clean_limit,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            try:
                data["plan"] = json.loads(str(data.get("plan_json") or "[]"))
            except Exception:
                data["plan"] = []
            result.append(data)
        return result

    def append_automation_event(
        self,
        run_id: int,
        *,
        project_id: int = 0,
        stage: str = "",
        chapter_index: int = 0,
        level: str = "info",
        message: str,
    ) -> int:
        # Append-only durable journal: resume после crash не теряет историю того, что autorun уже сделал/пропустил.
        rid = int(run_id or 0)
        text = str(message or "").strip()
        if rid <= 0 or not text:
            return 0
        clean_level = str(level or "info").strip().lower() or "info"
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO automation_run_events(run_id, project_id, stage, chapter_index, level, message)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    max(0, int(project_id or 0)),
                    str(stage or "").strip(),
                    max(0, int(chapter_index or 0)),
                    clean_level,
                    text,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_automation_events(self, run_id: int, *, limit: int = 1000) -> list[dict[str, Any]]:
        # Возвращает chronological event stream для выбранного autorun.
        rid = int(run_id or 0)
        if rid <= 0:
            return []
        clean_limit = max(1, min(5000, int(limit or 1000)))
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                FROM (
                    SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                    FROM automation_run_events
                    WHERE run_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (rid, clean_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_automation_events_after(
        self, run_id: int, after_id: int, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        # Hot-path journal polling: fetch only rows appended after the last rendered event.
        rid = int(run_id or 0)
        if rid <= 0:
            return []
        clean_after = max(0, int(after_id or 0))
        clean_limit = max(1, min(5000, int(limit or 1000)))
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                FROM automation_run_events
                WHERE run_id = ? AND id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (rid, clean_after, clean_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_automation_run_status(self, run_id: int) -> AutomationRunRow | None:
        # Timer-friendly status projection; deliberately skips plan_json parsing.
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT id, status, current_project_id, current_stage, current_chapter, last_error,
                       created_at, updated_at
                FROM automation_runs
                WHERE id = ?
                """,
                (int(run_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def get_automation_run(self, run_id: int) -> AutomationRunRow | None:
        with self._read_connection() as conn:
            row = conn.execute("SELECT * FROM automation_runs WHERE id = ?", (int(run_id or 0),)).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            data["plan"] = json.loads(str(data.get("plan_json") or "[]"))
        except Exception:
            data["plan"] = []
        return data

    def get_active_automation_run(self) -> AutomationRunRow | None:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM automation_runs
                WHERE status IN ('running', 'paused', 'failed')
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            data["plan"] = json.loads(str(data.get("plan_json") or "[]"))
        except Exception:
            data["plan"] = []
        return data

    def update_automation_run(
        self,
        run_id: int,
        *,
        status: str | None = None,
        current_project_id: int | None = None,
        current_stage: str | None = None,
        current_chapter: int | None = None,
        plan: list[dict[str, Any]] | None = None,
        last_error: str | None = None,
    ) -> None:
        # Частично обновляет resume checkpoint после каждой границы pipeline stage/chapter.
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?"); values.append(str(status))
        if current_project_id is not None:
            fields.append("current_project_id = ?"); values.append(max(0, int(current_project_id or 0)))
        if current_stage is not None:
            fields.append("current_stage = ?"); values.append(str(current_stage))
        if current_chapter is not None:
            fields.append("current_chapter = ?"); values.append(max(0, int(current_chapter or 0)))
        if plan is not None:
            fields.append("plan_json = ?")
            values.append(json.dumps([dict(item) for item in plan], ensure_ascii=False, separators=(",", ":")))
        if last_error is not None:
            fields.append("last_error = ?"); values.append(str(last_error or ""))
        if not fields:
            return
        fields.append("updated_at = CURRENT_TIMESTAMP")
        values.append(int(run_id or 0))
        with self._lock:
            self._conn.execute(f"UPDATE automation_runs SET {', '.join(fields)} WHERE id = ?", tuple(values))
            self._conn.commit()

    def finish_automation_run(self, run_id: int, *, cancelled: bool = False) -> None:
        self.update_automation_run(
            run_id,
            status="cancelled" if cancelled else "completed",
            current_stage="cancelled" if cancelled else "completed",
            last_error="",
        )

