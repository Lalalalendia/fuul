from __future__ import annotations

import json
from datetime import date
from typing import Any


class TranslatorStatisticsRepositoryMixin:
    """Persistence and income allocation for Rulate book teams.

    Team composition is stored as dated snapshots. Daily income is allocated
    only when a snapshot existed on or before that statistic date. Missing
    shares stay unallocated instead of being guessed.
    """

    @staticmethod
    def _clean_share(value: Any) -> float | None:
        if value is None or str(value).strip() == "":
            return None
        try:
            number = float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return None
        if not 0.0 <= number <= 100.0:
            return None
        return round(number, 4)

    def _upsert_translator_profile_locked(self, raw: dict[str, Any]) -> int:
        site_user_id = int(raw.get("site_user_id") or 0)
        login = str(raw.get("login") or "").strip()
        display_name = str(raw.get("display_name") or login).strip() or login
        profile_url = str(raw.get("profile_url") or "").strip()
        if not login and site_user_id <= 0:
            raise ValueError("У переводчика нет ни login, ни site_user_id")

        row = None
        if site_user_id > 0:
            row = self._conn.execute(
                "SELECT * FROM rulate_translator_profiles WHERE site_user_id = ? LIMIT 1",
                (site_user_id,),
            ).fetchone()
        if row is None and login:
            row = self._conn.execute(
                "SELECT * FROM rulate_translator_profiles WHERE login = ? COLLATE NOCASE ORDER BY id ASC LIMIT 1",
                (login,),
            ).fetchone()

        if row is None:
            cur = self._conn.execute(
                """
                INSERT INTO rulate_translator_profiles(
                    site_user_id, login, display_name, profile_url, first_seen_at, last_seen_at
                ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """,
                (site_user_id if site_user_id > 0 else None, login, display_name, profile_url),
            )
            return int(cur.lastrowid)

        translator_id = int(row["id"] or 0)
        existing_site_id = int(row["site_user_id"] or 0)
        next_site_id = existing_site_id or site_user_id
        self._conn.execute(
            """
            UPDATE rulate_translator_profiles
            SET site_user_id = ?,
                login = CASE WHEN ? <> '' THEN ? ELSE login END,
                display_name = CASE WHEN ? <> '' THEN ? ELSE display_name END,
                profile_url = CASE WHEN ? <> '' THEN ? ELSE profile_url END,
                last_seen_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                next_site_id if next_site_id > 0 else None,
                login, login,
                display_name, display_name,
                profile_url, profile_url,
                translator_id,
            ),
        )
        return translator_id

    def save_rulate_book_team_snapshot(
        self,
        project_id: int,
        members: list[dict[str, Any]],
        *,
        observed_date: str | None = None,
        source: str = "rulate_members",
    ) -> dict[str, Any]:
        pid = int(project_id or 0)
        if pid <= 0:
            raise ValueError("Некорректный project_id")
        clean_date = str(observed_date or date.today().isoformat()).strip()
        try:
            date.fromisoformat(clean_date)
        except ValueError as exc:
            raise ValueError("Некорректная дата снимка состава") from exc
        payload = [dict(item) for item in (members or []) if isinstance(item, dict)]
        if not payload:
            raise ValueError("Пустой состав переводчиков не сохраняется")

        with self._lock:
            if self._conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is None:
                raise ValueError("Проект не найден")

            resolved: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            for raw in payload:
                translator_id = self._upsert_translator_profile_locked(raw)
                if translator_id <= 0 or translator_id in seen_ids:
                    continue
                seen_ids.add(translator_id)
                share = self._clean_share(raw.get("share_percent"))
                share_source = str(raw.get("share_source") or ("site" if share is not None else "unknown")).strip().lower()
                if share is None:
                    share_source = "unknown"
                resolved.append(
                    {
                        "translator_id": translator_id,
                        "share_percent": share,
                        "share_source": share_source or "unknown",
                        "is_creator": 1 if bool(raw.get("is_creator")) else 0,
                        "role": str(raw.get("role") or "").strip().lower(),
                        "raw_label": str(raw.get("raw_label") or "").strip()[:2000],
                    }
                )
            if not resolved:
                raise ValueError("Не удалось распознать ни одного переводчика")

            resolved.sort(key=lambda item: int(item["translator_id"]))
            known_total = round(sum(float(item["share_percent"] or 0.0) for item in resolved if item["share_percent"] is not None), 4)
            unknown_count = sum(1 for item in resolved if item["share_percent"] is None)
            if known_total > 100.0001:
                share_status = "invalid"
            elif unknown_count == 0 and abs(known_total - 100.0) <= 0.01:
                share_status = "complete"
            elif known_total > 0:
                share_status = "partial"
            else:
                share_status = "unknown"

            canonical = [
                [
                    int(item["translator_id"]),
                    item["share_percent"],
                    str(item["share_source"]),
                    int(item["is_creator"]),
                    str(item["role"]),
                ]
                for item in resolved
            ]
            fingerprint = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
            latest = self._conn.execute(
                """
                SELECT id, fingerprint, observed_date
                FROM rulate_book_team_snapshots
                WHERE project_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (pid,),
            ).fetchone()
            if latest is not None and str(latest["fingerprint"] or "") == fingerprint:
                snapshot_id = int(latest["id"] or 0)
                created = False
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO rulate_book_team_snapshots(
                        project_id, observed_date, fingerprint, source,
                        member_count, known_share_total, unknown_share_count, share_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        clean_date,
                        fingerprint,
                        str(source or "rulate_members").strip() or "rulate_members",
                        len(resolved),
                        known_total,
                        unknown_count,
                        share_status,
                    ),
                )
                snapshot_id = int(cur.lastrowid)
                self._conn.executemany(
                    """
                    INSERT INTO rulate_book_team_members(
                        snapshot_id, translator_id, share_percent, share_source,
                        is_creator, role, raw_label
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            snapshot_id,
                            int(item["translator_id"]),
                            item["share_percent"],
                            str(item["share_source"]),
                            int(item["is_creator"]),
                            str(item["role"]),
                            str(item["raw_label"]),
                        )
                        for item in resolved
                    ],
                )
                created = True

            self._conn.execute(
                """
                INSERT INTO rulate_book_team_sync_state(project_id, last_synced_at, last_error, updated_at)
                VALUES (?, CURRENT_TIMESTAMP, '', CURRENT_TIMESTAMP)
                ON CONFLICT(project_id) DO UPDATE SET
                    last_synced_at = CURRENT_TIMESTAMP,
                    last_error = '',
                    updated_at = CURRENT_TIMESTAMP
                """,
                (pid,),
            )
            self._conn.commit()

        return {
            "snapshot_id": snapshot_id,
            "created": created,
            "member_count": len(resolved),
            "known_share_total": known_total,
            "unknown_share_count": unknown_count,
            "share_status": share_status,
            "observed_date": clean_date,
        }

    def mark_rulate_team_sync(self, project_id: int, *, error: str = "") -> None:
        pid = int(project_id or 0)
        if pid <= 0:
            return
        clean_error = str(error or "").strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rulate_book_team_sync_state(project_id, last_synced_at, last_error, updated_at)
                VALUES (?, CASE WHEN ? = '' THEN CURRENT_TIMESTAMP ELSE '' END, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(project_id) DO UPDATE SET
                    last_synced_at = CASE WHEN excluded.last_error = '' THEN CURRENT_TIMESTAMP ELSE rulate_book_team_sync_state.last_synced_at END,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (pid, clean_error, clean_error),
            )
            self._conn.commit()

    def get_rulate_team_sync_state(self, project_id: int) -> dict[str, Any]:
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM rulate_book_team_sync_state WHERE project_id = ?",
                (pid,),
            ).fetchone()
        return dict(row) if row else {
            "project_id": pid,
            "last_synced_at": "",
            "last_error": "",
        }

    def get_project_translator_team(self, project_id: int) -> dict[str, Any]:
        pid = int(project_id or 0)
        if pid <= 0:
            return {"project_id": pid, "members": []}
        with self._read_connection() as conn:
            snapshot = conn.execute(
                """
                SELECT * FROM rulate_book_team_snapshots
                WHERE project_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (pid,),
            ).fetchone()
            if snapshot is None:
                return {"project_id": pid, "members": []}
            rows = conn.execute(
                """
                SELECT m.*, p.site_user_id, p.login, p.display_name, p.profile_url,
                       p.first_seen_at, p.last_seen_at
                FROM rulate_book_team_members m
                JOIN rulate_translator_profiles p ON p.id = m.translator_id
                WHERE m.snapshot_id = ?
                ORDER BY m.is_creator DESC,
                         CASE WHEN m.share_percent IS NULL THEN 1 ELSE 0 END ASC,
                         m.share_percent DESC,
                         p.display_name COLLATE NOCASE ASC
                """,
                (int(snapshot["id"] or 0),),
            ).fetchall()
        out = dict(snapshot)
        out["members"] = [dict(row) for row in rows]
        return out

    def list_translator_overview(self, account_id: int) -> list[dict[str, Any]]:
        aid = int(account_id or 0)
        if aid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                WITH scoped_projects AS (
                    SELECT id, lifecycle_status FROM projects WHERE account_id = ?
                ),
                latest_team AS (
                    SELECT s.project_id, MAX(s.id) AS snapshot_id
                    FROM rulate_book_team_snapshots s
                    JOIN scoped_projects p ON p.id = s.project_id
                    GROUP BY s.project_id
                ),
                current_books AS (
                    SELECT m.translator_id,
                           COUNT(*) AS book_count,
                           SUM(CASE WHEN p.lifecycle_status = 'active' THEN 1 ELSE 0 END) AS active_book_count
                    FROM latest_team lt
                    JOIN rulate_book_team_members m ON m.snapshot_id = lt.snapshot_id
                    JOIN scoped_projects p ON p.id = lt.project_id
                    GROUP BY m.translator_id
                ),
                stats_with_snapshot AS (
                    SELECT ds.project_id, ds.stat_date, ds.income,
                           (
                               SELECT s.id
                               FROM rulate_book_team_snapshots s
                               WHERE s.project_id = ds.project_id
                                 AND s.observed_date <= ds.stat_date
                               ORDER BY s.observed_date DESC, s.id DESC
                               LIMIT 1
                           ) AS snapshot_id
                    FROM rulate_daily_stats ds
                    JOIN scoped_projects p ON p.id = ds.project_id
                ),
                allocated AS (
                    SELECT m.translator_id,
                           SUM(CASE WHEN sws.stat_date = date('now','localtime')
                                    THEN sws.income * m.share_percent / 100.0 ELSE 0 END) AS income_today,
                           SUM(CASE WHEN sws.stat_date >= date('now','localtime','-29 day')
                                    THEN sws.income * m.share_percent / 100.0 ELSE 0 END) AS income_30d,
                           SUM(sws.income * m.share_percent / 100.0) AS income_all,
                           MIN(sws.stat_date) AS first_allocated_date,
                           MAX(sws.stat_date) AS last_allocated_date
                    FROM stats_with_snapshot sws
                    JOIN rulate_book_team_snapshots snap ON snap.id = sws.snapshot_id AND snap.share_status <> 'invalid'
                    JOIN rulate_book_team_members m ON m.snapshot_id = sws.snapshot_id AND m.share_percent IS NOT NULL
                    GROUP BY m.translator_id
                )
                SELECT tp.id AS translator_id, tp.site_user_id, tp.login, tp.display_name, tp.profile_url,
                       tp.first_seen_at, tp.last_seen_at,
                       COALESCE(cb.book_count, 0) AS book_count,
                       COALESCE(cb.active_book_count, 0) AS active_book_count,
                       COALESCE(a.income_today, 0) AS income_today,
                       COALESCE(a.income_30d, 0) AS income_30d,
                       COALESCE(a.income_all, 0) AS income_all,
                       COALESCE(a.first_allocated_date, '') AS first_allocated_date,
                       COALESCE(a.last_allocated_date, '') AS last_allocated_date
                FROM rulate_translator_profiles tp
                LEFT JOIN current_books cb ON cb.translator_id = tp.id
                LEFT JOIN allocated a ON a.translator_id = tp.id
                WHERE COALESCE(cb.book_count, 0) > 0 OR COALESCE(a.income_all, 0) <> 0
                ORDER BY income_30d DESC, book_count DESC, tp.display_name COLLATE NOCASE ASC
                """,
                (aid,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_translator_books(self, account_id: int, translator_id: int) -> list[dict[str, Any]]:
        aid = int(account_id or 0)
        tid = int(translator_id or 0)
        if aid <= 0 or tid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                WITH scoped_projects AS (
                    SELECT id, title_ru, rulate_book_id, lifecycle_status
                    FROM projects
                    WHERE account_id = ?
                ),
                latest_team AS (
                    SELECT s.project_id, MAX(s.id) AS snapshot_id
                    FROM rulate_book_team_snapshots s
                    JOIN scoped_projects p ON p.id = s.project_id
                    GROUP BY s.project_id
                ),
                current_membership AS (
                    SELECT lt.project_id, lt.snapshot_id,
                           m.share_percent, m.share_source, m.is_creator, m.role,
                           s.observed_date, s.share_status
                    FROM latest_team lt
                    JOIN rulate_book_team_snapshots s ON s.id = lt.snapshot_id
                    JOIN rulate_book_team_members m ON m.snapshot_id = lt.snapshot_id
                    WHERE m.translator_id = ?
                ),
                stats_with_snapshot AS (
                    SELECT ds.project_id, ds.stat_date, ds.income,
                           (
                               SELECT s.id
                               FROM rulate_book_team_snapshots s
                               WHERE s.project_id = ds.project_id
                                 AND s.observed_date <= ds.stat_date
                               ORDER BY s.observed_date DESC, s.id DESC
                               LIMIT 1
                           ) AS snapshot_id
                    FROM rulate_daily_stats ds
                    JOIN scoped_projects p ON p.id = ds.project_id
                ),
                allocated AS (
                    SELECT sws.project_id,
                           SUM(CASE WHEN sws.stat_date >= date('now','localtime','-29 day')
                                    THEN sws.income * m.share_percent / 100.0 ELSE 0 END) AS income_30d,
                           SUM(sws.income * m.share_percent / 100.0) AS income_all
                    FROM stats_with_snapshot sws
                    JOIN rulate_book_team_snapshots snap ON snap.id = sws.snapshot_id AND snap.share_status <> 'invalid'
                    JOIN rulate_book_team_members m
                      ON m.snapshot_id = sws.snapshot_id
                     AND m.translator_id = ?
                     AND m.share_percent IS NOT NULL
                    GROUP BY sws.project_id
                )
                SELECT p.id AS project_id, p.title_ru, p.rulate_book_id, p.lifecycle_status,
                       cm.share_percent, cm.share_source, cm.is_creator, cm.role,
                       cm.observed_date, cm.share_status,
                       COALESCE(a.income_30d, 0) AS income_30d,
                       COALESCE(a.income_all, 0) AS income_all
                FROM scoped_projects p
                JOIN current_membership cm ON cm.project_id = p.id
                LEFT JOIN allocated a ON a.project_id = p.id
                ORDER BY income_30d DESC, p.title_ru COLLATE NOCASE ASC
                """,
                (aid, tid, tid),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_account_translator_distribution_summary(self, account_id: int) -> dict[str, Any]:
        aid = int(account_id or 0)
        if aid <= 0:
            return {"income_all": 0.0, "income_with_snapshot": 0.0, "allocated_income": 0.0}
        with self._read_connection() as conn:
            row = conn.execute(
                """
                WITH scoped_projects AS (
                    SELECT id FROM projects WHERE account_id = ?
                ),
                stats_with_snapshot AS (
                    SELECT ds.project_id, ds.stat_date, ds.income,
                           (
                               SELECT s.id
                               FROM rulate_book_team_snapshots s
                               WHERE s.project_id = ds.project_id
                                 AND s.observed_date <= ds.stat_date
                               ORDER BY s.observed_date DESC, s.id DESC
                               LIMIT 1
                           ) AS snapshot_id
                    FROM rulate_daily_stats ds
                    JOIN scoped_projects p ON p.id = ds.project_id
                ),
                per_day AS (
                    SELECT sws.project_id, sws.stat_date, sws.income, sws.snapshot_id,
                           CASE WHEN snap.id IS NOT NULL AND snap.share_status <> 'invalid'
                                THEN COALESCE(SUM(CASE WHEN m.share_percent IS NOT NULL THEN m.share_percent ELSE 0 END), 0)
                                ELSE 0 END AS allocated_percent
                    FROM stats_with_snapshot sws
                    LEFT JOIN rulate_book_team_snapshots snap ON snap.id = sws.snapshot_id
                    LEFT JOIN rulate_book_team_members m ON m.snapshot_id = sws.snapshot_id
                    GROUP BY sws.project_id, sws.stat_date, sws.income, sws.snapshot_id, snap.id, snap.share_status
                )
                SELECT COALESCE(SUM(income), 0) AS income_all,
                       COALESCE(SUM(CASE WHEN snapshot_id IS NOT NULL THEN income ELSE 0 END), 0) AS income_with_snapshot,
                       COALESCE(SUM(income * allocated_percent / 100.0), 0) AS allocated_income,
                       COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN income ELSE 0 END), 0) AS income_30d,
                       COALESCE(SUM(CASE WHEN stat_date >= date('now','localtime','-29 day') THEN income * allocated_percent / 100.0 ELSE 0 END), 0) AS allocated_income_30d
                FROM per_day
                """,
                (aid,),
            ).fetchone()
        return dict(row) if row else {
            "income_all": 0.0,
            "income_with_snapshot": 0.0,
            "allocated_income": 0.0,
            "income_30d": 0.0,
            "allocated_income_30d": 0.0,
        }


__all__ = ["TranslatorStatisticsRepositoryMixin"]
