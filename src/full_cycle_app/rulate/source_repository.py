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
from full_cycle_app.sources.urls import normalize_source_url, source_url_identity

class SourceDiscoveryRepositoryMixin:
    def save_rulate_source_discovery(
        self,
        *,
        account_id: int,
        project_id: int | None,
        rulate_book_id: int,
        source_url: str,
        alt_titles: list[str] | tuple[str, ...] | None = None,
        scan_status: str,
        last_error: str = "",
    ) -> None:
        # Durable result of /book/<id>/edit/info -> Book[source_url] discovery.
        from urllib.parse import urlparse

        aid = int(account_id or 0)
        pid = int(project_id or 0) or None
        book_id = int(rulate_book_id or 0)
        url = normalize_source_url(source_url)
        status = str(scan_status or "").strip().lower()
        error = str(last_error or "").strip()
        titles: list[str] = []
        seen_titles: set[str] = set()
        for item in alt_titles or []:
            title = " ".join(str(item or "").split()).strip()
            if not title:
                continue
            key = title.casefold()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            titles.append(title)
        alt_titles_json = json.dumps(titles, ensure_ascii=False, separators=(",", ":"))
        host = str(urlparse(url).netloc or "").strip().lower()
        if host.startswith("www."):
            host = host[4:]
        if aid <= 0 or book_id <= 0:
            raise ValueError("Некорректный результат сбора источника Rulate")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rulate_source_discovery(
                    account_id, project_id, rulate_book_id, source_url, source_domain, alt_titles_json,
                    scan_status, last_error, scanned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(account_id, rulate_book_id) DO UPDATE SET
                    project_id = excluded.project_id,
                    source_url = excluded.source_url,
                    source_domain = excluded.source_domain,
                    alt_titles_json = excluded.alt_titles_json,
                    scan_status = excluded.scan_status,
                    last_error = excluded.last_error,
                    scanned_at = CURRENT_TIMESTAMP
                """,
                (aid, pid, book_id, url, host, alt_titles_json, status, error),
            )
            self._conn.commit()

    def list_rulate_source_discovery(self, account_id: int) -> list[dict[str, Any]]:
        # Newest Rulate IDs first so the stored view mirrors the crawler order.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT d.*, COALESCE(p.title_ru, '') AS project_title
                FROM rulate_source_discovery d
                LEFT JOIN projects p ON p.id = d.project_id
                WHERE d.account_id = ?
                ORDER BY d.rulate_book_id DESC, d.id DESC
                """,
                (int(account_id or 0),),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                parsed = json.loads(str(item.get("alt_titles_json") or "[]"))
            except Exception:
                parsed = []
            item["alt_titles"] = [str(x) for x in parsed if str(x).strip()] if isinstance(parsed, list) else []
            result.append(item)
        return result

    def get_rulate_source_discovery_for_project(self, project_id: int) -> dict[str, Any] | None:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM rulate_source_discovery
                WHERE project_id = ?
                ORDER BY scanned_at DESC, id DESC
                LIMIT 1
                """,
                (int(project_id or 0),),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            parsed = json.loads(str(item.get("alt_titles_json") or "[]"))
        except Exception:
            parsed = []
        item["alt_titles"] = [str(x) for x in parsed if str(x).strip()] if isinstance(parsed, list) else []
        return item

    def summarize_rulate_source_domains(self, account_id: int) -> list[dict[str, Any]]:
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT source_domain, COUNT(*) AS book_count
                FROM rulate_source_discovery
                WHERE account_id = ? AND scan_status = 'found' AND source_domain <> ''
                GROUP BY source_domain
                ORDER BY book_count DESC, source_domain ASC
                """,
                (int(account_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_toc_candidates(self, account_id: int) -> list[dict[str, Any]]:
        # Строит batch TOC queue по URL identity, чтобы trailing slash/www не создавали второй source.
        aid = int(account_id or 0)
        if aid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id AS project_id,
                    p.rulate_book_id,
                    p.title_ru,
                    d.source_url,
                    d.source_domain,
                    d.scan_status
                FROM projects p
                JOIN rulate_source_discovery d
                  ON d.project_id = p.id
                 AND d.account_id = p.account_id
                 AND d.scan_status = 'found'
                 AND TRIM(d.source_url) <> ''
                WHERE p.account_id = ?
                  AND (d.source_url LIKE 'http://%' OR d.source_url LIKE 'https://%')
                ORDER BY p.rulate_book_id DESC, p.id DESC
                """,
                (aid,),
            ).fetchall()
            source_rows = conn.execute(
                """
                SELECT ps.*
                FROM project_sources ps
                JOIN projects p ON p.id = ps.project_id
                WHERE p.account_id = ?
                ORDER BY ps.project_id, ps.toc_count DESC, ps.is_primary DESC, ps.id ASC
                """,
                (aid,),
            ).fetchall()

        sources_by_project: dict[int, list[dict[str, Any]]] = {}
        for raw in source_rows:
            item = dict(raw)
            sources_by_project.setdefault(int(item.get("project_id") or 0), []).append(item)

        result: list[dict[str, Any]] = []
        for raw in rows:
            item = dict(raw)
            project_id = int(item.get("project_id") or 0)
            identity = source_url_identity(str(item.get("source_url") or ""))
            match = next(
                (source for source in sources_by_project.get(project_id, []) if source_url_identity(str(source.get("source_url") or "")) == identity),
                None,
            )
            item.update({
                "project_source_id": int((match or {}).get("id") or 0),
                "source_book_id": int((match or {}).get("source_book_id") or 0),
                "toc_count": int((match or {}).get("toc_count") or 0),
                "chrome_exe": str((match or {}).get("chrome_exe") or ""),
                "profile_dir": str((match or {}).get("profile_dir") or ""),
            })
            result.append(item)
        return result

