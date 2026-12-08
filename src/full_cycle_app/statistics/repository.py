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

class StatisticsRepositoryMixin:
    def save_rulate_daily_stats(self, project_id: int, rows: list[dict[str, Any]]) -> int:
        """Upsert daily Rulate statistics. A repeated sync only refreshes the same dates."""
        pid = int(project_id or 0)
        if pid <= 0:
            return 0
        prepared: list[tuple[Any, ...]] = []
        for raw in rows or []:
            if not isinstance(raw, dict):
                continue
            stat_date = str(raw.get("date") or raw.get("stat_date") or "").strip()
            if len(stat_date) != 10 or stat_date[4:5] != "-" or stat_date[7:8] != "-":
                continue
            try:
                year, month, day = (int(part) for part in stat_date.split("-"))
                if year < 2000 or not (1 <= month <= 12) or not (1 <= day <= 31):
                    continue
            except Exception:
                continue
            prepared.append((
                pid,
                stat_date,
                max(0, int(raw.get("views") or 0)),
                max(0, int(raw.get("likes") or 0)),
                max(0, int(raw.get("thanks") or 0)),
                max(0, int(raw.get("bookmarks") or 0)),
                float(raw.get("income") or 0.0),
                float(raw.get("author_support") or 0.0),
                max(0, int(raw.get("purchases") or 0)),
                max(0, int(raw.get("subscriptions") or 0)),
                max(0, int(raw.get("audio") or 0)),
            ))
        if not prepared:
            return 0
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO rulate_daily_stats(
                    project_id, stat_date, views, likes, thanks, bookmarks,
                    income, author_support, purchases, subscriptions, audio
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, stat_date) DO UPDATE SET
                    views = excluded.views,
                    likes = excluded.likes,
                    thanks = excluded.thanks,
                    bookmarks = excluded.bookmarks,
                    income = excluded.income,
                    author_support = excluded.author_support,
                    purchases = excluded.purchases,
                    subscriptions = excluded.subscriptions,
                    audio = excluded.audio,
                    synced_at = CURRENT_TIMESTAMP
                """,
                prepared,
            )
            self._conn.commit()
        self._invalidate_ad_analytics_cache()
        return len(prepared)

    def list_rulate_daily_stats(self, project_id: int, *, limit: int = 5000) -> list[dict[str, Any]]:
        """Return newest daily sales/stat rows for one project."""
        pid = int(project_id or 0)
        clean_limit = max(1, min(20000, int(limit or 5000)))
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT stat_date, views, likes, thanks, bookmarks, income, author_support,
                       purchases, subscriptions, audio, synced_at
                FROM rulate_daily_stats
                WHERE project_id = ?
                ORDER BY stat_date DESC
                LIMIT ?
                """,
                (pid, clean_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_rulate_daily_stats_for_projects(
        self, project_ids: list[int], *, limit_per_project: int = 20000
    ) -> dict[int, list[dict[str, Any]]]:
        # One windowed query per <=800 projects replaces the advertising analytics N+1 loop.
        ids = sorted({int(value) for value in project_ids if int(value or 0) > 0})
        if not ids:
            return {}
        clean_limit = max(1, min(20000, int(limit_per_project or 20000)))
        result: dict[int, list[dict[str, Any]]] = {pid: [] for pid in ids}
        with self._read_connection() as conn:
            for offset in range(0, len(ids), 800):
                chunk = ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    WITH ranked AS (
                        SELECT
                            project_id, stat_date, views, likes, thanks, bookmarks, income, author_support,
                            purchases, subscriptions, audio, synced_at,
                            ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY stat_date DESC) AS rn
                        FROM rulate_daily_stats
                        WHERE project_id IN ({placeholders})
                    )
                    SELECT project_id, stat_date, views, likes, thanks, bookmarks, income, author_support,
                           purchases, subscriptions, audio, synced_at
                    FROM ranked
                    WHERE rn <= ?
                    ORDER BY project_id ASC, stat_date DESC
                    """,
                    tuple(chunk) + (clean_limit,),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    result.setdefault(int(item.get("project_id") or 0), []).append(item)
        return result

    def rulate_stats_needs_full_history(self, project_id: int) -> bool:
        """First successful statistics sync fetches all-time history once; later runs refresh the month."""
        pid = int(project_id or 0)
        if pid <= 0:
            return False
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT full_history_synced FROM rulate_stats_sync_state WHERE project_id = ?",
                (pid,),
            ).fetchone()
        return row is None or not bool(int(row["full_history_synced"] or 0))

    def mark_rulate_stats_sync(self, project_id: int, *, full_history: bool = False, error: str = "") -> None:
        """Persist sync health separately from daily rows so UI can distinguish stale/failed refreshes."""
        pid = int(project_id or 0)
        if pid <= 0:
            return
        clean_error = str(error or "").strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rulate_stats_sync_state(project_id, full_history_synced, last_synced_at, last_error)
                VALUES (?, ?, CASE WHEN ? = '' THEN CURRENT_TIMESTAMP ELSE '' END, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    full_history_synced = CASE
                        WHEN excluded.full_history_synced = 1 THEN 1
                        ELSE rulate_stats_sync_state.full_history_synced
                    END,
                    last_synced_at = CASE
                        WHEN excluded.last_error = '' THEN CURRENT_TIMESTAMP
                        ELSE rulate_stats_sync_state.last_synced_at
                    END,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (pid, 1 if full_history else 0, clean_error, clean_error),
            )
            self._conn.commit()

    def get_rulate_stats_sync_state(self, project_id: int) -> dict[str, Any]:
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM rulate_stats_sync_state WHERE project_id = ?",
                (pid,),
            ).fetchone()
        return dict(row) if row else {
            "project_id": pid,
            "full_history_synced": 0,
            "last_synced_at": "",
            "last_error": "",
        }

    def get_project_statistics_summary(self, project_id: int) -> dict[str, Any]:
        """Aggregate sales, traffic and API spend for the Statistics tab."""
        pid = int(project_id or 0)
        if pid <= 0:
            return {}
        with self._read_connection() as conn:
            stats = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN stat_date = date('now','localtime') THEN income ELSE 0 END), 0) AS income_today,
                    COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-6 day') THEN income ELSE 0 END), 0) AS income_7d,
                    COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN income ELSE 0 END), 0) AS income_30d,
                    COALESCE(SUM(income), 0) AS income_all,
                    COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN views ELSE 0 END), 0) AS views_30d,
                    COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN purchases ELSE 0 END), 0) AS purchases_30d,
                    COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN subscriptions ELSE 0 END), 0) AS subscriptions_30d,
                    COALESCE(MAX(stat_date), '') AS last_stat_date,
                    COUNT(*) AS stat_days
                FROM rulate_daily_stats
                WHERE project_id = ?
                """,
                (pid,),
            ).fetchone()
            api = conn.execute(
                """
                SELECT
                    COALESCE(SUM(provider_requests), 0) AS api_requests,
                    COALESCE(SUM(total_tokens), 0) AS api_total_tokens,
                    COALESCE(SUM(input_tokens), 0) AS api_input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS api_output_tokens
                FROM project_api_usage
                WHERE project_id = ?
                """,
                (pid,),
            ).fetchone()
            pub = conn.execute(
                """
                WITH bounds AS (
                    SELECT COALESCE(MAX(CASE WHEN is_delayed = 0 THEN toc_order END), 0) AS last_non_delayed_order
                    FROM rulate_chapters
                    WHERE project_id = ?
                )
                SELECT
                    COUNT(*) AS rulate_chapters,
                    COALESCE(SUM(CASE
                        WHEN is_delayed = 1 AND toc_order > bounds.last_non_delayed_order
                        THEN 1 ELSE 0 END), 0) AS delayed_chapters,
                    COALESCE(MAX(CASE
                        WHEN is_delayed = 1
                         AND toc_order > bounds.last_non_delayed_order
                         AND scheduled_at <> ''
                        THEN scheduled_at END), '') AS delayed_until
                FROM rulate_chapters, bounds
                WHERE project_id = ?
                """,
                (pid, pid),
            ).fetchone()
        out = dict(stats) if stats else {}
        if api:
            out.update(dict(api))
        if pub:
            out.update(dict(pub))
        state = self.get_rulate_stats_sync_state(pid)
        out["last_synced_at"] = str(state.get("last_synced_at") or "")
        out["last_error"] = str(state.get("last_error") or "")
        return out

    def list_account_statistics_summary(self, account_id: int) -> list[dict[str, Any]]:
        """Return the Statistics overview without aggregating rows from unrelated accounts."""
        aid = int(account_id or 0)
        if aid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                WITH scoped_projects AS (
                    SELECT * FROM projects WHERE account_id = ?
                ),
                daily AS (
                    SELECT
                        ds.project_id,
                        COALESCE(SUM(CASE WHEN ds.stat_date = date('now','localtime') THEN ds.income ELSE 0 END), 0) AS income_today,
                        COALESCE(SUM(CASE WHEN ds.stat_date >= date('now','localtime','-6 day') THEN ds.income ELSE 0 END), 0) AS income_7d,
                        COALESCE(SUM(CASE WHEN ds.stat_date >= date('now','localtime','-29 day') THEN ds.income ELSE 0 END), 0) AS income_30d,
                        COALESCE(SUM(ds.income), 0) AS income_all,
                        COALESCE(SUM(CASE WHEN ds.stat_date >= date('now','localtime','-29 day') THEN ds.views ELSE 0 END), 0) AS views_30d,
                        COALESCE(SUM(CASE WHEN ds.stat_date >= date('now','localtime','-29 day') THEN ds.purchases ELSE 0 END), 0) AS purchases_30d,
                        COALESCE(SUM(CASE WHEN ds.stat_date >= date('now','localtime','-29 day') THEN ds.subscriptions ELSE 0 END), 0) AS subscriptions_30d,
                        COALESCE(MAX(ds.stat_date), '') AS last_stat_date,
                        COUNT(*) AS stat_days
                    FROM rulate_daily_stats ds
                    JOIN scoped_projects sp ON sp.id = ds.project_id
                    GROUP BY ds.project_id
                ),
                api AS (
                    SELECT
                        u.project_id,
                        COALESCE(SUM(u.provider_requests), 0) AS api_requests,
                        COALESCE(SUM(u.total_tokens), 0) AS api_total_tokens,
                        COALESCE(SUM(u.input_tokens), 0) AS api_input_tokens,
                        COALESCE(SUM(u.output_tokens), 0) AS api_output_tokens
                    FROM project_api_usage u
                    JOIN scoped_projects sp ON sp.id = u.project_id
                    GROUP BY u.project_id
                ),
                publication_bounds AS (
                    SELECT
                        rc.project_id,
                        COALESCE(MAX(CASE WHEN rc.is_delayed = 0 THEN rc.toc_order END), 0) AS last_non_delayed_order
                    FROM rulate_chapters rc
                    JOIN scoped_projects sp ON sp.id = rc.project_id
                    GROUP BY rc.project_id
                ),
                publication AS (
                    SELECT
                        rc.project_id,
                        COUNT(*) AS rulate_chapters,
                        COALESCE(SUM(CASE
                            WHEN rc.is_delayed = 1 AND rc.toc_order > pb.last_non_delayed_order
                            THEN 1 ELSE 0 END), 0) AS delayed_chapters,
                        COALESCE(MAX(CASE
                            WHEN rc.is_delayed = 1
                             AND rc.toc_order > pb.last_non_delayed_order
                             AND rc.scheduled_at <> ''
                            THEN rc.scheduled_at END), '') AS delayed_until
                    FROM rulate_chapters rc
                    JOIN scoped_projects sp ON sp.id = rc.project_id
                    JOIN publication_bounds pb ON pb.project_id = rc.project_id
                    GROUP BY rc.project_id
                )
                SELECT
                    p.*,
                    COALESCE(a.login, '') AS account_login,
                    COALESCE(a.site_user_id, 0) AS account_site_user_id,
                    COALESCE(d.income_today, 0) AS income_today,
                    COALESCE(d.income_7d, 0) AS income_7d,
                    COALESCE(d.income_30d, 0) AS income_30d,
                    COALESCE(d.income_all, 0) AS income_all,
                    COALESCE(d.views_30d, 0) AS views_30d,
                    COALESCE(d.purchases_30d, 0) AS purchases_30d,
                    COALESCE(d.subscriptions_30d, 0) AS subscriptions_30d,
                    COALESCE(d.last_stat_date, '') AS last_stat_date,
                    COALESCE(d.stat_days, 0) AS stat_days,
                    COALESCE(api.api_requests, 0) AS api_requests,
                    COALESCE(api.api_total_tokens, 0) AS api_total_tokens,
                    COALESCE(api.api_input_tokens, 0) AS api_input_tokens,
                    COALESCE(api.api_output_tokens, 0) AS api_output_tokens,
                    COALESCE(pub.rulate_chapters, 0) AS rulate_chapters,
                    COALESCE(pub.delayed_chapters, 0) AS delayed_chapters,
                    COALESCE(pub.delayed_until, '') AS delayed_until,
                    COALESCE(sync.last_synced_at, '') AS last_synced_at,
                    COALESCE(sync.last_error, '') AS last_error
                FROM scoped_projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                LEFT JOIN daily d ON d.project_id = p.id
                LEFT JOIN api ON api.project_id = p.id
                LEFT JOIN publication pub ON pub.project_id = p.id
                LEFT JOIN rulate_stats_sync_state sync ON sync.project_id = p.id
                ORDER BY p.id ASC
                """,
                (aid,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_rulate_stats_sync_plan(self, account_id: int, project_ids: list[int]) -> list[dict[str, Any]]:
        """Load projects + last statistics date + history state in one query for the sync worker."""
        aid = int(account_id or 0)
        ids = list(dict.fromkeys(int(value) for value in (project_ids or []) if int(value or 0) > 0))
        if aid <= 0 or not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    p.*,
                    COALESCE(MAX(ds.stat_date), '') AS last_stat_date,
                    COALESCE(sync.full_history_synced, 0) AS full_history_synced,
                    COALESCE(team.last_synced_at, '') AS team_last_synced_at,
                    COALESCE(team.last_error, '') AS team_last_error
                FROM projects p
                LEFT JOIN rulate_daily_stats ds ON ds.project_id = p.id
                LEFT JOIN rulate_stats_sync_state sync ON sync.project_id = p.id
                LEFT JOIN rulate_book_team_sync_state team ON team.project_id = p.id
                WHERE p.account_id = ? AND p.id IN ({placeholders})
                GROUP BY p.id
                """,
                (aid, *ids),
            ).fetchall()
        by_id = {int(row["id"]): dict(row) for row in rows}
        return [by_id[pid] for pid in ids if pid in by_id]

    def update_project_rulate_registered_at(self, project_id: int, registered_at: str) -> None:
        """Persist the Rulate book creation date used by advertising price rules."""
        pid = int(project_id or 0)
        value = str(registered_at or "").strip()
        if pid <= 0 or not value:
            return
        if len(value) != 10 or value[4:5] != "-" or value[7:8] != "-":
            raise ValueError("Некорректная дата создания книги Rulate")
        with self._lock:
            self._conn.execute(
                "UPDATE projects SET rulate_registered_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (value, pid),
            )
            self._conn.commit()

    def get_rulate_stats_date_bounds(self, project_ids: list[int]) -> dict[str, str]:
        ids = sorted({int(x) for x in (project_ids or []) if int(x or 0) > 0})
        if not ids:
            return {"min_date": "", "max_date": ""}
        placeholders = ",".join("?" for _ in ids)
        with self._read_connection() as conn:
            row = conn.execute(
                f"SELECT COALESCE(MIN(stat_date), '') AS min_date, COALESCE(MAX(stat_date), '') AS max_date "
                f"FROM rulate_daily_stats WHERE project_id IN ({placeholders})",
                tuple(ids),
            ).fetchone()
        return dict(row) if row else {"min_date": "", "max_date": ""}

    def get_rulate_id_growth_date_bounds(self, project_ids: list[int]) -> dict[str, str]:
        """Return bounds for catalogue-growth points.

        Prefer the explicit Rulate registration date and fall back to the
        earliest persisted statistics day, mirroring get_rulate_id_growth_points().
        """
        ids = sorted({int(x) for x in (project_ids or []) if int(x or 0) > 0})
        if not ids:
            return {"min_date": "", "max_date": ""}
        placeholders = ",".join("?" for _ in ids)
        with self._read_connection() as conn:
            row = conn.execute(
                f"""
                WITH first_stats AS (
                    SELECT project_id, MIN(stat_date) AS first_stat_date
                    FROM rulate_daily_stats
                    WHERE project_id IN ({placeholders})
                    GROUP BY project_id
                ), points AS (
                    SELECT
                        CASE
                            WHEN TRIM(COALESCE(p.rulate_registered_at, '')) <> ''
                                THEN p.rulate_registered_at
                            ELSE COALESCE(fs.first_stat_date, '')
                        END AS point_date
                    FROM projects p
                    LEFT JOIN first_stats fs ON fs.project_id = p.id
                    WHERE p.id IN ({placeholders}) AND p.rulate_book_id > 0
                )
                SELECT
                    COALESCE(MIN(NULLIF(point_date, '')), '') AS min_date,
                    COALESCE(MAX(NULLIF(point_date, '')), '') AS max_date
                FROM points
                """,
                tuple(ids) + tuple(ids),
            ).fetchone()
        return dict(row) if row else {"min_date": "", "max_date": ""}

    def get_rulate_stats_chart_series(
        self,
        project_ids: list[int],
        *,
        metric: str,
        start_date: str = "",
        end_date: str = "",
        aggregate: bool = True,
    ) -> list[dict[str, Any]]:
        """Return daily chart points from persisted statistics without browser work."""
        metric_sql = {
            "income": "income",
            "views": "views",
            "likes": "likes",
            "thanks": "thanks",
            "bookmarks": "bookmarks",
            "author_support": "author_support",
            "purchases": "purchases",
            "subscriptions": "subscriptions",
            "audio": "audio",
        }
        column = metric_sql.get(str(metric or "").strip().lower())
        if not column:
            raise ValueError("Неизвестный показатель статистики")
        ids = sorted({int(x) for x in (project_ids or []) if int(x or 0) > 0})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        where = [f"s.project_id IN ({placeholders})"]
        params: list[Any] = list(ids)
        if start_date:
            where.append("s.stat_date >= ?")
            params.append(str(start_date))
        if end_date:
            where.append("s.stat_date <= ?")
            params.append(str(end_date))
        where_sql = " AND ".join(where)
        with self._read_connection() as conn:
            if aggregate:
                rows = conn.execute(
                    f"""
                    SELECT s.stat_date, SUM(s.{column}) AS value
                    FROM rulate_daily_stats s
                    WHERE {where_sql}
                    GROUP BY s.stat_date
                    ORDER BY s.stat_date ASC
                    """,
                    tuple(params),
                ).fetchall()
                return [
                    {"stat_date": str(row["stat_date"] or ""), "series": "Всего", "value": float(row["value"] or 0)}
                    for row in rows
                ]
            rows = conn.execute(
                f"""
                SELECT s.stat_date, s.project_id, p.title_ru, s.{column} AS value
                FROM rulate_daily_stats s
                JOIN projects p ON p.id = s.project_id
                WHERE {where_sql}
                ORDER BY s.stat_date ASC, p.title_ru COLLATE NOCASE ASC, s.project_id ASC
                """,
                tuple(params),
            ).fetchall()
        return [
            {
                "stat_date": str(row["stat_date"] or ""),
                "project_id": int(row["project_id"] or 0),
                "series": str(row["title_ru"] or f"Проект {row['project_id']}"),
                "value": float(row["value"] or 0),
            }
            for row in rows
        ]

    def get_rulate_bookmark_portfolio_date_bounds(self) -> dict[str, str]:
        """Return all-account date bounds for books that exist on Rulate."""
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(MIN(s.stat_date), '') AS min_date,
                    COALESCE(MAX(s.stat_date), '') AS max_date
                FROM rulate_daily_stats s
                JOIN projects p ON p.id = s.project_id
                WHERE p.rulate_book_id > 0
                """
            ).fetchone()
        return dict(row) if row else {"min_date": "", "max_date": ""}

    def get_rulate_cumulative_bookmark_portfolio_series(
        self,
        *,
        start_date: str = "",
        end_date: str = "",
        project_ids: list[int] | None = None,
        aggregate: bool = True,
    ) -> list[dict[str, Any]]:
        """Return running bookmark totals for all accounts or selected Rulate books.

        The visible date range is applied before the window function.  A compact
        baseline sum from the hidden history is added back afterwards, preserving
        the true all-time cumulative value without sorting every historical row on
        each 90/180/365-day range switch.
        """
        ids = sorted({int(x) for x in (project_ids or []) if int(x or 0) > 0})
        project_filter = ""
        project_params: list[Any] = []
        if ids:
            placeholders = ",".join("?" for _ in ids)
            project_filter = f" AND s.project_id IN ({placeholders})"
            project_params.extend(ids)

        clean_start = str(start_date or "").strip()
        clean_end = str(end_date or "").strip()

        baseline_date_filter = ""
        baseline_date_params: list[Any] = []
        if clean_start:
            baseline_date_filter = " AND s.stat_date < ?"
            baseline_date_params.append(clean_start)

        visible_date_filter = ""
        visible_date_params: list[Any] = []
        if clean_start:
            visible_date_filter += " AND s.stat_date >= ?"
            visible_date_params.append(clean_start)
        if clean_end:
            visible_date_filter += " AND s.stat_date <= ?"
            visible_date_params.append(clean_end)

        with self._read_connection() as conn:
            if aggregate:
                if clean_start:
                    baseline_sql = f"""
                        SELECT COALESCE(SUM(CASE WHEN s.bookmarks > 0 THEN s.bookmarks ELSE 0 END), 0)
                        FROM rulate_daily_stats s
                        JOIN projects p ON p.id = s.project_id
                        WHERE p.rulate_book_id > 0{project_filter}{baseline_date_filter}
                    """
                    baseline_params = project_params + baseline_date_params
                else:
                    baseline_sql = "SELECT 0"
                    baseline_params = []

                rows = conn.execute(
                    f"""
                    WITH baseline(value) AS (
                        {baseline_sql}
                    ), daily AS (
                        SELECT
                            s.stat_date,
                            SUM(CASE WHEN s.bookmarks > 0 THEN s.bookmarks ELSE 0 END) AS new_bookmarks
                        FROM rulate_daily_stats s
                        JOIN projects p ON p.id = s.project_id
                        WHERE p.rulate_book_id > 0{project_filter}{visible_date_filter}
                        GROUP BY s.stat_date
                    )
                    SELECT
                        stat_date,
                        new_bookmarks,
                        (SELECT value FROM baseline) + SUM(new_bookmarks) OVER (
                            ORDER BY stat_date ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                        ) AS total_bookmarks
                    FROM daily
                    ORDER BY stat_date ASC
                    """,
                    tuple(baseline_params + project_params + visible_date_params),
                ).fetchall()
                return [
                    {
                        "stat_date": str(row["stat_date"] or ""),
                        "series": "Все книги",
                        "value": float(row["total_bookmarks"] or 0),
                        "bookmarks_new": int(row["new_bookmarks"] or 0),
                        "bookmarks_total": int(row["total_bookmarks"] or 0),
                    }
                    for row in rows
                ]

            if not ids:
                return []

            if clean_start:
                baseline_sql = f"""
                    SELECT
                        s.project_id,
                        COALESCE(SUM(CASE WHEN s.bookmarks > 0 THEN s.bookmarks ELSE 0 END), 0) AS value
                    FROM rulate_daily_stats s
                    JOIN projects p ON p.id = s.project_id
                    WHERE p.rulate_book_id > 0{project_filter}{baseline_date_filter}
                    GROUP BY s.project_id
                """
                baseline_params = project_params + baseline_date_params
            else:
                baseline_sql = "SELECT NULL AS project_id, 0 AS value WHERE 0"
                baseline_params = []

            rows = conn.execute(
                f"""
                WITH baseline AS (
                    {baseline_sql}
                ), daily AS (
                    SELECT
                        s.project_id,
                        s.stat_date,
                        CASE WHEN s.bookmarks > 0 THEN s.bookmarks ELSE 0 END AS new_bookmarks
                    FROM rulate_daily_stats s
                    JOIN projects p ON p.id = s.project_id
                    WHERE p.rulate_book_id > 0{project_filter}{visible_date_filter}
                ), running AS (
                    SELECT
                        d.project_id,
                        d.stat_date,
                        d.new_bookmarks,
                        COALESCE(b.value, 0) + SUM(d.new_bookmarks) OVER (
                            PARTITION BY d.project_id
                            ORDER BY d.stat_date ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                        ) AS total_bookmarks
                    FROM daily d
                    LEFT JOIN baseline b ON b.project_id = d.project_id
                )
                SELECT
                    r.stat_date,
                    r.project_id,
                    p.title_ru,
                    r.new_bookmarks,
                    r.total_bookmarks
                FROM running r
                JOIN projects p ON p.id = r.project_id
                ORDER BY r.stat_date ASC, p.title_ru COLLATE NOCASE ASC, r.project_id ASC
                """,
                tuple(baseline_params + project_params + visible_date_params),
            ).fetchall()
        return [
            {
                "stat_date": str(row["stat_date"] or ""),
                "project_id": int(row["project_id"] or 0),
                "series": str(row["title_ru"] or f"Проект {row['project_id']}"),
                "value": float(row["total_bookmarks"] or 0),
                "bookmarks_new": int(row["new_bookmarks"] or 0),
                "bookmarks_total": int(row["total_bookmarks"] or 0),
            }
            for row in rows
        ]

    def get_rulate_bookmark_dynamics(
        self,
        *,
        end_date: str,
        window_days: int = 30,
    ) -> list[dict[str, Any]]:
        """Compare recent bookmark growth with the immediately preceding window."""
        clean_end = str(end_date or "").strip()
        if not clean_end:
            return []
        days = max(1, min(3650, int(window_days or 30)))
        try:
            end_dt = datetime.strptime(clean_end[:10], "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("Некорректная дата окончания анализа") from exc
        recent_start = (end_dt - timedelta(days=days - 1)).isoformat()
        previous_end = (end_dt - timedelta(days=days)).isoformat()
        previous_start = (end_dt - timedelta(days=(days * 2) - 1)).isoformat()

        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id AS project_id,
                    p.title_ru,
                    p.rulate_book_id,
                    p.account_id,
                    COALESCE(a.login, '') AS account_login,
                    COALESCE(MIN(s.stat_date), '') AS first_stat_date,
                    COALESCE(MAX(s.stat_date), '') AS last_stat_date,
                    COALESCE(SUM(CASE WHEN s.bookmarks > 0 THEN s.bookmarks ELSE 0 END), 0) AS total_bookmarks,
                    COALESCE(SUM(CASE
                        WHEN s.stat_date BETWEEN ? AND ? AND s.bookmarks > 0 THEN s.bookmarks ELSE 0 END), 0
                    ) AS recent_growth,
                    COALESCE(SUM(CASE
                        WHEN s.stat_date BETWEEN ? AND ? AND s.bookmarks > 0 THEN s.bookmarks ELSE 0 END), 0
                    ) AS previous_growth,
                    COUNT(CASE WHEN s.stat_date BETWEEN ? AND ? THEN 1 END) AS recent_stat_days,
                    COUNT(CASE WHEN s.stat_date BETWEEN ? AND ? THEN 1 END) AS previous_stat_days
                FROM projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                LEFT JOIN rulate_daily_stats s ON s.project_id = p.id AND s.stat_date <= ?
                WHERE p.rulate_book_id > 0
                GROUP BY p.id
                ORDER BY recent_growth DESC, total_bookmarks DESC, p.title_ru COLLATE NOCASE ASC
                """,
                (
                    recent_start,
                    clean_end[:10],
                    previous_start,
                    previous_end,
                    recent_start,
                    clean_end[:10],
                    previous_start,
                    previous_end,
                    clean_end[:10],
                ),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_rulate_id_growth_points(
        self,
        project_ids: list[int],
        *,
        start_date: str = "",
        end_date: str = "",
    ) -> list[dict[str, Any]]:
        """Return book creation-date/Rulate-ID points for catalogue growth charts.

        The first all-time statistics day is the legacy fallback for books whose
        explicit registration date is not stored yet.
        """
        ids = sorted({int(x) for x in (project_ids or []) if int(x or 0) > 0})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    p.id AS project_id,
                    p.title_ru,
                    p.rulate_book_id,
                    p.rulate_registered_at,
                    COALESCE(MIN(s.stat_date), '') AS first_stat_date
                FROM projects p
                LEFT JOIN rulate_daily_stats s ON s.project_id = p.id
                WHERE p.id IN ({placeholders}) AND p.rulate_book_id > 0
                GROUP BY p.id, p.title_ru, p.rulate_book_id, p.rulate_registered_at
                """,
                tuple(ids),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            raw = dict(row)
            point_date = str(raw.get("rulate_registered_at") or raw.get("first_stat_date") or "").strip()
            if not point_date:
                continue
            if start_date and point_date < str(start_date):
                continue
            if end_date and point_date > str(end_date):
                continue
            out.append({
                "stat_date": point_date,
                "project_id": int(raw.get("project_id") or 0),
                "series": str(raw.get("title_ru") or f"Проект {raw.get('project_id') or ''}"),
                "rulate_book_id": int(raw.get("rulate_book_id") or 0),
                "value": float(raw.get("rulate_book_id") or 0),
            })
        out.sort(key=lambda item: (str(item.get("stat_date") or ""), int(item.get("rulate_book_id") or 0)))
        return out

