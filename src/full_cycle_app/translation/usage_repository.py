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

class ApiUsageRepositoryMixin:
    def record_project_api_usage(
        self,
        *,
        project_id: int,
        project_source_id: int = 0,
        session_id: str,
        operation: str,
        provider: str = "gemini",
        model: str = "",
        status: str = "",
        chapter_count: int = 0,
        api_usage: dict[str, Any] | None = None,
    ) -> int:
        # Durable per-project ledger. session_id+operation makes terminal callbacks/recovery idempotent.
        pid = int(project_id or 0)
        sid = str(session_id or "").strip()
        op = str(operation or "translation").strip() or "translation"
        if pid <= 0 or not sid:
            return 0
        usage = dict(api_usage or {})
        tokens = dict(usage.get("token_totals") or {})
        by_key = dict(usage.get("requests_by_key") or {})
        by_type = dict(usage.get("requests_by_type") or {})
        tokens_by_key = dict(usage.get("tokens_by_key") or {})
        values = (
            pid,
            max(0, int(project_source_id or 0)),
            sid,
            op,
            str(provider or "gemini"),
            str(model or ""),
            str(status or ""),
            max(0, int(chapter_count or 0)),
            max(0, int(usage.get("provider_requests") or 0)),
            max(0, int(usage.get("request_attempts") or 0)),
            max(0, int(tokens.get("prompt") or 0)),
            max(0, int(tokens.get("output") or 0)),
            max(0, int(tokens.get("thought") or 0)),
            max(0, int(tokens.get("total") or 0)),
            len([key for key, count in by_key.items() if int(count or 0) > 0]),
            json.dumps(by_key, ensure_ascii=False, separators=(",", ":")),
            json.dumps(by_type, ensure_ascii=False, separators=(",", ":")),
            json.dumps(tokens_by_key, ensure_ascii=False, separators=(",", ":")),
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO project_api_usage(
                    project_id, project_source_id, session_id, operation, provider, model, status, chapter_count,
                    provider_requests, request_attempts, input_tokens, output_tokens, thought_tokens, total_tokens,
                    key_count, requests_by_key_json, requests_by_type_json, tokens_by_key_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, operation) DO UPDATE SET
                    status = excluded.status,
                    chapter_count = excluded.chapter_count,
                    provider_requests = excluded.provider_requests,
                    request_attempts = excluded.request_attempts,
                    input_tokens = excluded.input_tokens,
                    output_tokens = excluded.output_tokens,
                    thought_tokens = excluded.thought_tokens,
                    total_tokens = excluded.total_tokens,
                    key_count = excluded.key_count,
                    requests_by_key_json = excluded.requests_by_key_json,
                    requests_by_type_json = excluded.requests_by_type_json,
                    tokens_by_key_json = excluded.tokens_by_key_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                values,
            )
            row = self._conn.execute(
                "SELECT id FROM project_api_usage WHERE session_id = ? AND operation = ?",
                (sid, op),
            ).fetchone()
            self._conn.commit()
        return int(row["id"] or 0) if row else 0


    def get_project_api_usage_summary(self, project_id: int) -> dict[str, Any]:
        # Aggregated ledger for the future Statistics tab and current project diagnostics.
        pid = int(project_id or 0)
        if pid <= 0:
            return {"sessions": 0, "provider_requests": 0, "request_attempts": 0, "input_tokens": 0, "output_tokens": 0, "thought_tokens": 0, "total_tokens": 0, "max_keys_used": 0}
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS sessions,
                    COALESCE(SUM(provider_requests), 0) AS provider_requests,
                    COALESCE(SUM(request_attempts), 0) AS request_attempts,
                    COALESCE(SUM(input_tokens), 0) AS input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(thought_tokens), 0) AS thought_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(MAX(key_count), 0) AS max_keys_used
                FROM project_api_usage
                WHERE project_id = ?
                """,
                (pid,),
            ).fetchone()
        return dict(row) if row else {}


    def list_project_api_usage(self, project_id: int, *, limit: int = 200) -> list[dict[str, Any]]:
        # Returns newest session rows; JSON fields stay compact until a caller explicitly needs them.
        pid = int(project_id or 0)
        clean_limit = max(1, min(5000, int(limit or 200)))
        with self._read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM project_api_usage WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                (pid, clean_limit),
            ).fetchall()
        return [dict(row) for row in rows]

