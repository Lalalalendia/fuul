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

class AdAnalyticsRepositoryMixin:
    def has_overlap_rulate_ad_campaign(
        self,
        project_id: int,
        *,
        start_date: str,
        end_date: str,
        ad_type: str = "site_recommend",
    ) -> bool:
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM rulate_ad_campaigns
                WHERE project_id = ? AND ad_type = ? AND status <> 'cancelled'
                  AND NOT (end_date < ? OR start_date > ?)
                LIMIT 1
                """,
                (pid, str(ad_type), str(start_date), str(end_date)),
            ).fetchone()
        return row is not None

    def add_rulate_ad_campaign(
        self,
        *,
        project_id: int,
        account_id: int,
        rulate_book_id: int,
        start_date: str,
        end_date: str,
        days_count: int,
        price_per_day: float,
        total_price: float,
        ad_type: str = "site_recommend",
        status: str = "active",
        details: str = "",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO rulate_ad_campaigns(
                    project_id, account_id, rulate_book_id, ad_type,
                    start_date, end_date, days_count, price_per_day,
                    total_price, status, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(project_id or 0), int(account_id or 0), int(rulate_book_id or 0), str(ad_type),
                    str(start_date), str(end_date), max(1, int(days_count or 1)),
                    float(price_per_day or 0), float(total_price or 0), str(status or "active"), str(details or ""),
                ),
            )
            self._conn.commit()
            campaign_id = int(cur.lastrowid or 0)
        self._invalidate_ad_analytics_cache()
        return campaign_id

    def upsert_rulate_ad_history(self, account_id: int, rows: list[dict[str, Any]]) -> dict[str, int]:
        """Merge Rulate advert history with batched lookups/writes.

        Remote id is preferred. Legacy/local campaigns are matched by project/type/date while
        preserving price fields. The whole history page now needs O(1) lookup queries per chunk
        instead of two SELECTs per row.
        """
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Invalid Rulate account")
        clean_rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        if not clean_rows:
            return {"found": 0, "matched": 0, "inserted": 0, "updated": 0, "unmatched": 0}

        book_ids = sorted({
            int(row.get("rulate_book_id") or 0)
            for row in clean_rows if int(row.get("rulate_book_id") or 0) > 0
        })
        project_by_book: dict[int, dict[str, Any]] = {}
        with self._lock:
            for offset in range(0, len(book_ids), 800):
                chunk = book_ids[offset:offset + 800]
                if not chunk:
                    continue
                placeholders = ",".join("?" for _ in chunk)
                project_rows = self._conn.execute(
                    f"SELECT id, account_id, rulate_book_id FROM projects WHERE account_id = ? AND rulate_book_id IN ({placeholders})",
                    (aid, *chunk),
                ).fetchall()
                for project_row in project_rows:
                    item = dict(project_row)
                    project_by_book[int(item.get("rulate_book_id") or 0)] = item

            prepared: list[dict[str, Any]] = []
            unmatched = 0
            for raw in clean_rows:
                book_id = max(0, int(raw.get("rulate_book_id") or 0))
                project = project_by_book.get(book_id)
                start_date = str(raw.get("start_date") or "").strip()
                if project is None or not start_date:
                    unmatched += 1
                    continue
                remote_id = max(0, int(raw.get("remote_advert_id") or 0))
                ad_type = str(raw.get("ad_type") or "history_other").strip() or "history_other"
                end_date = str(raw.get("end_date") or start_date).strip() or start_date
                prepared.append({
                    "project_id": int(project.get("id") or 0),
                    "book_id": book_id,
                    "remote_id": remote_id,
                    "ad_type": ad_type,
                    "ad_label": str(raw.get("ad_label") or raw.get("ad_type_label") or "").strip(),
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_count": max(1, int(raw.get("days_count") or 1)),
                    "status": str(raw.get("status") or "completed").strip() or "completed",
                    "details": str(raw.get("details") or "Imported from Rulate advert history").strip(),
                })

            if not prepared:
                return {
                    "found": len(clean_rows), "matched": 0, "inserted": 0, "updated": 0,
                    "unmatched": unmatched,
                }

            remote_ids = sorted({row["remote_id"] for row in prepared if row["remote_id"] > 0})
            remote_map: dict[int, tuple[int, str]] = {}
            for offset in range(0, len(remote_ids), 800):
                chunk = remote_ids[offset:offset + 800]
                if not chunk:
                    continue
                placeholders = ",".join("?" for _ in chunk)
                found = self._conn.execute(
                    f"""SELECT id, remote_advert_id, record_source
                        FROM rulate_ad_campaigns
                        WHERE account_id = ? AND remote_advert_id IN ({placeholders})""",
                    (aid, *chunk),
                ).fetchall()
                for row in found:
                    remote_map[int(row["remote_advert_id"] or 0)] = (int(row["id"] or 0), str(row["record_source"] or "local"))

            project_ids = sorted({row["project_id"] for row in prepared if row["project_id"] > 0})
            natural_map: dict[tuple[int, str, str, str], tuple[int, str]] = {}
            # Fetch candidate campaigns once per project chunk. ORDER BY reproduces the old
            # local-first then lowest-id match preference for each natural key.
            for offset in range(0, len(project_ids), 800):
                chunk = project_ids[offset:offset + 800]
                if not chunk:
                    continue
                placeholders = ",".join("?" for _ in chunk)
                found = self._conn.execute(
                    f"""SELECT id, project_id, ad_type, start_date, end_date, record_source
                        FROM rulate_ad_campaigns
                        WHERE project_id IN ({placeholders}) AND status <> 'cancelled'
                        ORDER BY CASE WHEN record_source = 'local' THEN 0 ELSE 1 END, id ASC""",
                    tuple(chunk),
                ).fetchall()
                for row in found:
                    key = (
                        int(row["project_id"] or 0), str(row["ad_type"] or ""),
                        str(row["start_date"] or ""), str(row["end_date"] or ""),
                    )
                    natural_map.setdefault(key, (int(row["id"] or 0), str(row["record_source"] or "local")))

            update_params: list[tuple[Any, ...]] = []
            insert_params: list[tuple[Any, ...]] = []
            matched = len(prepared)
            updated = 0
            inserted = 0
            scheduled_remote: set[int] = set()
            scheduled_natural: set[tuple[int, str, str, str]] = set()
            for item in prepared:
                remote_id = int(item["remote_id"] or 0)
                natural_key = (item["project_id"], item["ad_type"], item["start_date"], item["end_date"])
                existing = remote_map.get(remote_id) if remote_id > 0 else None
                if existing is None:
                    existing = natural_map.get(natural_key)
                if existing is not None:
                    existing_id, old_source = existing
                    if old_source == "local":
                        new_source = "local+history"
                    elif "history" in old_source:
                        new_source = old_source
                    else:
                        new_source = "history"
                    update_params.append((
                        aid, item["book_id"], remote_id, remote_id, item["ad_label"], new_source,
                        item["start_date"], item["end_date"], item["days_count"], item["status"],
                        item["details"], existing_id,
                    ))
                    updated += 1
                    continue
                # The history parser normally deduplicates rows. Guard duplicate keys inside one
                # incoming batch so executemany cannot violate the unique remote-id index.
                if (remote_id > 0 and remote_id in scheduled_remote) or natural_key in scheduled_natural:
                    continue
                if remote_id > 0:
                    scheduled_remote.add(remote_id)
                scheduled_natural.add(natural_key)
                insert_params.append((
                    item["project_id"], aid, item["book_id"], item["ad_type"], remote_id,
                    item["ad_label"], item["start_date"], item["end_date"], item["days_count"],
                    item["status"], item["details"],
                ))
                inserted += 1

            if update_params:
                self._conn.executemany(
                    """
                    UPDATE rulate_ad_campaigns
                    SET account_id = ?, rulate_book_id = ?,
                        remote_advert_id = CASE WHEN ? > 0 THEN ? ELSE remote_advert_id END,
                        ad_label = ?, record_source = ?, start_date = ?, end_date = ?,
                        days_count = ?, status = ?,
                        details = CASE WHEN details = '' THEN ? ELSE details END
                    WHERE id = ?
                    """,
                    update_params,
                )
            if insert_params:
                self._conn.executemany(
                    """
                    INSERT INTO rulate_ad_campaigns(
                        project_id, account_id, rulate_book_id, ad_type,
                        remote_advert_id, ad_label, record_source,
                        start_date, end_date, days_count,
                        price_per_day, total_price, status, details
                    ) VALUES (?, ?, ?, ?, ?, ?, 'history', ?, ?, ?, 0, 0, ?, ?)
                    """,
                    insert_params,
                )
            self._conn.commit()

        if inserted or updated:
            self._invalidate_ad_analytics_cache()
        return {
            "found": len(clean_rows),
            "matched": matched,
            "inserted": inserted,
            "updated": updated,
            "unmatched": unmatched,
        }

    def list_rulate_ad_campaigns(self, *, account_id: int = 0, project_id: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if int(account_id or 0) > 0:
            where.append("c.account_id = ?")
            params.append(int(account_id))
        if int(project_id or 0) > 0:
            where.append("c.project_id = ?")
            params.append(int(project_id))
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        params.append(max(1, min(10000, int(limit or 1000))))
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*, p.title_ru
                FROM rulate_ad_campaigns c
                JOIN projects p ON p.id = c.project_id
                {where_sql}
                ORDER BY c.start_date DESC, c.id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_rulate_ad_spend_summary(self, project_id: int) -> dict[str, Any]:
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS campaigns, COALESCE(SUM(total_price), 0) AS total_spent
                FROM rulate_ad_campaigns
                WHERE project_id = ? AND status <> 'cancelled'
                """,
                (int(project_id or 0),),
            ).fetchone()
        return dict(row) if row else {"campaigns": 0, "total_spent": 0.0}

    def list_rulate_ad_campaign_periods(
        self,
        project_ids: list[int],
        *,
        start_date: str = "",
        end_date: str = "",
    ) -> list[dict[str, Any]]:
        """Return non-cancelled ad periods overlapping the requested chart range."""
        ids = sorted({int(value) for value in (project_ids or []) if int(value or 0) > 0})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        where = [f"c.project_id IN ({placeholders})", "c.status <> 'cancelled'"]
        params: list[Any] = list(ids)
        if start_date:
            where.append("c.end_date >= ?")
            params.append(str(start_date))
        if end_date:
            where.append("c.start_date <= ?")
            params.append(str(end_date))
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT c.id, c.project_id, c.start_date, c.end_date, c.status,
                       c.total_price, p.title_ru
                FROM rulate_ad_campaigns c
                JOIN projects p ON p.id = c.project_id
                WHERE {' AND '.join(where)}
                ORDER BY c.start_date ASC, c.id ASC
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_rulate_ad_campaign_analytics(
        self,
        *,
        account_id: int = 0,
        project_id: int = 0,
        baseline_days: int = 14,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        """Estimate advertising effect from persisted daily Rulate statistics.

        The hot path uses per-project prefix sums.  Earlier versions repeatedly
        scanned the complete daily history for every campaign and checked every
        date against every advertising interval.  Here each project's history is
        indexed once, advertising days are marked once, and baseline/during/post
        windows are then answered with binary searches + prefix differences.

        This remains observational analytics, not causal attribution.
        """
        clean_account_id = int(account_id or 0)
        clean_project_id = int(project_id or 0)
        clean_limit = max(1, min(10000, int(limit or 5000)))
        clean_baseline_days = max(5, min(60, int(baseline_days or 14)))
        cache_key = (clean_account_id, clean_project_id, clean_baseline_days, clean_limit)
        with self._analytics_lock:
            cached = self._ad_analytics_cache.get(cache_key)
            if cached is not None:
                return copy.deepcopy(cached)

        campaigns = self.list_rulate_ad_campaigns(
            account_id=clean_account_id,
            project_id=clean_project_id,
            limit=clean_limit,
        )
        campaigns = [row for row in campaigns if str(row.get("status") or "") != "cancelled"]
        if not campaigns:
            return []

        def parse_date(value: Any):
            try:
                return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
            except Exception:
                return None

        metrics = ("views", "bookmarks", "purchases", "subscriptions", "income")
        by_project_campaigns: dict[int, list[dict[str, Any]]] = {}
        for campaign in campaigns:
            pid = int(campaign.get("project_id") or 0)
            by_project_campaigns.setdefault(pid, []).append(campaign)

        # Baselines/post windows must exclude *all* advertising periods for the
        # project, not just campaigns included by the caller's display limit.
        all_campaigns = self.list_rulate_ad_campaigns(
            account_id=clean_account_id,
            project_id=clean_project_id,
            limit=10000,
        )
        intervals_by_project: dict[int, list[tuple[Any, Any]]] = {}
        for row in all_campaigns:
            if str(row.get("status") or "") == "cancelled":
                continue
            start = parse_date(row.get("start_date"))
            end = parse_date(row.get("end_date"))
            if start is None or end is None or end < start:
                continue
            intervals_by_project.setdefault(int(row.get("project_id") or 0), []).append((start, end))

        def merge_intervals(intervals: list[tuple[Any, Any]]) -> list[tuple[Any, Any]]:
            if not intervals:
                return []
            ordered = sorted(intervals)
            merged: list[list[Any]] = []
            for start, end in ordered:
                if not merged or start > merged[-1][1] + timedelta(days=1):
                    merged.append([start, end])
                elif end > merged[-1][1]:
                    merged[-1][1] = end
            return [(item[0], item[1]) for item in merged]

        def build_prefix(values_by_metric: dict[str, list[float]]) -> dict[str, list[float]]:
            out: dict[str, list[float]] = {}
            for key, values in values_by_metric.items():
                prefix = [0.0]
                running = 0.0
                append = prefix.append
                for value in values:
                    running += value
                    append(running)
                out[key] = prefix
            return out

        project_index: dict[int, dict[str, Any]] = {}
        daily_by_project = self.list_rulate_daily_stats_for_projects(
            list(by_project_campaigns), limit_per_project=20000
        )
        for pid in sorted(by_project_campaigns):
            dates: list[Any] = []
            values_by_metric: dict[str, list[float]] = {key: [] for key in metrics}
            for row in daily_by_project.get(pid, []):
                dt = parse_date(row.get("stat_date"))
                if dt is None:
                    continue
                dates.append(dt)
                for key in metrics:
                    values_by_metric[key].append(float(row.get(key) or 0))

            if dates:
                order = sorted(range(len(dates)), key=dates.__getitem__)
                if order != list(range(len(dates))):
                    dates = [dates[idx] for idx in order]
                    values_by_metric = {
                        key: [values[idx] for idx in order]
                        for key, values in values_by_metric.items()
                    }

            all_prefix = build_prefix(values_by_metric)
            merged_intervals = merge_intervals(intervals_by_project.get(pid, []))

            non_ad_dates: list[Any] = []
            non_ad_values: dict[str, list[float]] = {key: [] for key in metrics}
            interval_idx = 0
            for row_idx, dt in enumerate(dates):
                while interval_idx < len(merged_intervals) and merged_intervals[interval_idx][1] < dt:
                    interval_idx += 1
                is_ad = (
                    interval_idx < len(merged_intervals)
                    and merged_intervals[interval_idx][0] <= dt <= merged_intervals[interval_idx][1]
                )
                if is_ad:
                    continue
                non_ad_dates.append(dt)
                for key in metrics:
                    non_ad_values[key].append(values_by_metric[key][row_idx])

            project_index[pid] = {
                "dates": dates,
                "prefix": all_prefix,
                "non_ad_dates": non_ad_dates,
                "non_ad_prefix": build_prefix(non_ad_values),
                "max_date": dates[-1] if dates else None,
            }

        def window(
            dates: list[Any],
            prefix: dict[str, list[float]],
            left: int,
            right: int,
        ) -> tuple[int, dict[str, float], dict[str, float]]:
            left = max(0, min(left, len(dates)))
            right = max(left, min(right, len(dates)))
            count = right - left
            totals = {key: prefix[key][right] - prefix[key][left] for key in metrics}
            averages = {key: (totals[key] / count if count else 0.0) for key in metrics}
            return count, totals, averages

        def delta_pct(base: float, current: float) -> float | None:
            if abs(base) < 1e-9:
                return 0.0 if abs(current) < 1e-9 else None
            return ((current - base) / base) * 100.0

        result: list[dict[str, Any]] = []
        baseline_limit = clean_baseline_days
        for campaign in campaigns:
            pid = int(campaign.get("project_id") or 0)
            start = parse_date(campaign.get("start_date"))
            end = parse_date(campaign.get("end_date"))
            item = dict(campaign)
            if start is None or end is None or end < start:
                item.update({"analysis_status": "insufficient", "evaluation": "Недостаточно данных"})
                result.append(item)
                continue

            index = project_index.get(pid) or {
                "dates": [], "prefix": {key: [0.0] for key in metrics},
                "non_ad_dates": [], "non_ad_prefix": {key: [0.0] for key in metrics},
                "max_date": None,
            }
            dates = index["dates"]
            prefix = index["prefix"]
            non_ad_dates = index["non_ad_dates"]
            non_ad_prefix = index["non_ad_prefix"]
            max_stat_date = index["max_date"]

            baseline_right = bisect_left(non_ad_dates, start)
            baseline_left = max(0, baseline_right - baseline_limit)
            baseline_count, _baseline_totals, baseline_avgs = window(
                non_ad_dates, non_ad_prefix, baseline_left, baseline_right
            )

            effective_end = min(end, max_stat_date) if max_stat_date is not None else None
            observed_days = 0
            during_count = 0
            during_totals = {key: 0.0 for key in metrics}
            during_avgs = {key: 0.0 for key in metrics}
            if effective_end is not None and effective_end >= start:
                observed_days = (effective_end - start).days + 1
                during_left = bisect_left(dates, start)
                during_right = bisect_right(dates, effective_end)
                during_count, during_totals, during_avgs = window(
                    dates, prefix, during_left, during_right
                )

            post_calendar_days = max(1, observed_days or int(campaign.get("days_count") or 1))
            post_end = end + timedelta(days=post_calendar_days)
            post_left = bisect_right(non_ad_dates, end)
            post_right = bisect_right(non_ad_dates, post_end)
            post_count, _post_totals, post_avgs = window(
                non_ad_dates, non_ad_prefix, post_left, post_right
            )

            deltas = {key: delta_pct(baseline_avgs[key], during_avgs[key]) for key in metrics}
            post_deltas = {key: delta_pct(baseline_avgs[key], post_avgs[key]) for key in metrics}

            expected_income = baseline_avgs["income"] * observed_days
            incremental_income = during_totals["income"] - expected_income
            price_per_day = float(campaign.get("price_per_day") or 0)
            total_price = float(campaign.get("total_price") or 0)
            observed_spend = (
                min(total_price, price_per_day * observed_days)
                if total_price > 0 else price_per_day * observed_days
            )
            roi = ((incremental_income - observed_spend) / observed_spend * 100.0) if observed_spend > 0 else None
            roas = (incremental_income / observed_spend) if observed_spend > 0 else None

            base_views = baseline_avgs["views"]
            during_views = during_avgs["views"]
            base_purchase_conversion = (baseline_avgs["purchases"] / base_views) if base_views > 0 else None
            during_purchase_conversion = (during_avgs["purchases"] / during_views) if during_views > 0 else None
            base_bookmark_conversion = (baseline_avgs["bookmarks"] / base_views) if base_views > 0 else None
            during_bookmark_conversion = (during_avgs["bookmarks"] / during_views) if during_views > 0 else None

            coverage = (during_count / observed_days) if observed_days > 0 else 0.0
            enough = baseline_count >= 5 and observed_days > 0 and coverage >= 0.60
            if not enough:
                analysis_status = "insufficient"
                evaluation = "Недостаточно данных"
            else:
                positive_signals = sum(
                    1 for key in ("views", "bookmarks", "purchases", "subscriptions")
                    if deltas.get(key) is not None and float(deltas[key]) >= 20.0
                )
                negative_signals = sum(
                    1 for key in ("views", "bookmarks", "purchases", "subscriptions")
                    if deltas.get(key) is not None and float(deltas[key]) <= -20.0
                )
                if observed_spend > 0:
                    if roi is not None and roi >= 0:
                        analysis_status = "profitable"
                        evaluation = "Окупилась"
                    elif incremental_income > 0 or positive_signals >= 2:
                        analysis_status = "traffic_positive"
                        evaluation = "Есть рост, не окупилась"
                    elif all(
                        deltas.get(key) is None or abs(float(deltas[key])) < 15.0
                        for key in ("views", "bookmarks", "purchases", "subscriptions", "income")
                    ):
                        analysis_status = "unclear"
                        evaluation = "Эффект неясен"
                    else:
                        analysis_status = "negative"
                        evaluation = "Не окупилась"
                elif positive_signals >= 2:
                    analysis_status = "traffic_positive"
                    evaluation = "Положительная динамика"
                elif negative_signals >= 2:
                    analysis_status = "negative"
                    evaluation = "Отрицательная динамика"
                elif all(
                    deltas.get(key) is None or abs(float(deltas[key])) < 15.0
                    for key in ("views", "bookmarks", "purchases", "subscriptions", "income")
                ):
                    analysis_status = "unclear"
                    evaluation = "Эффект неясен"
                else:
                    analysis_status = "mixed"
                    evaluation = "Смешанная динамика"

            item.update({
                "analysis_status": analysis_status,
                "evaluation": evaluation,
                "baseline_days": baseline_count,
                "observed_days": observed_days,
                "observed_stat_days": during_count,
                "coverage": coverage,
                "post_days": post_count,
                "observed_spend": observed_spend,
                "incremental_income": incremental_income,
                "expected_income": expected_income,
                "roi_pct": roi,
                "roas": roas,
                "baseline": baseline_avgs,
                "during": during_avgs,
                "post": post_avgs,
                "deltas_pct": deltas,
                "post_deltas_pct": post_deltas,
                "baseline_purchase_conversion": base_purchase_conversion,
                "during_purchase_conversion": during_purchase_conversion,
                "baseline_bookmark_conversion": base_bookmark_conversion,
                "during_bookmark_conversion": during_bookmark_conversion,
            })
            result.append(item)

        with self._analytics_lock:
            self._ad_analytics_cache[cache_key] = copy.deepcopy(result)
        return result

    def get_rulate_ad_project_analytics(
        self, *, account_id: int = 0, campaign_analytics: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """Aggregate campaign analytics by project without recalculating campaigns when supplied."""
        campaigns = campaign_analytics
        if campaigns is None:
            campaigns = self.get_rulate_ad_campaign_analytics(account_id=int(account_id or 0), limit=10000)
        groups: dict[int, dict[str, Any]] = {}
        for row in campaigns:
            pid = int(row.get("project_id") or 0)
            group = groups.setdefault(pid, {
                "project_id": pid,
                "title_ru": str(row.get("title_ru") or f"Проект {pid}"),
                "campaigns": 0,
                "analyzed_campaigns": 0,
                "priced_analyzed_campaigns": 0,
                "total_spent": 0.0,
                "analyzed_spend": 0.0,
                "incremental_income": 0.0,
                "weighted_days": 0,
                "views_delta_weighted": 0.0,
                "views_delta_weight": 0,
                "bookmarks_delta_weighted": 0.0,
                "bookmarks_delta_weight": 0,
                "purchases_delta_weighted": 0.0,
                "purchases_delta_weight": 0,
                "subscriptions_delta_weighted": 0.0,
                "subscriptions_delta_weight": 0,
                "income_delta_weighted": 0.0,
                "income_delta_weight": 0,
            })
            group["campaigns"] += 1
            group["total_spent"] += float(row.get("total_price") or 0)
            if str(row.get("analysis_status") or "") == "insufficient":
                continue
            days = max(1, int(row.get("observed_days") or 1))
            group["analyzed_campaigns"] += 1
            observed_spend = float(row.get("observed_spend") or 0)
            if observed_spend > 0:
                group["priced_analyzed_campaigns"] += 1
            group["analyzed_spend"] += observed_spend
            group["incremental_income"] += float(row.get("incremental_income") or 0)
            group["weighted_days"] += days
            deltas = row.get("deltas_pct") if isinstance(row.get("deltas_pct"), dict) else {}
            for key in ("views", "bookmarks", "purchases", "subscriptions", "income"):
                value = deltas.get(key)
                if value is not None:
                    group[f"{key}_delta_weighted"] += float(value) * days
                    group[f"{key}_delta_weight"] += days

        out: list[dict[str, Any]] = []
        for group in groups.values():
            group.pop("weighted_days", None)
            analyzed_spend = float(group.get("analyzed_spend") or 0)
            incremental = float(group.get("incremental_income") or 0)
            group["roi_pct"] = ((incremental - analyzed_spend) / analyzed_spend * 100.0) if analyzed_spend > 0 else None
            group["roas"] = (incremental / analyzed_spend) if analyzed_spend > 0 else None
            for key in ("views", "bookmarks", "purchases", "subscriptions", "income"):
                weight = int(group.pop(f"{key}_delta_weight") or 0)
                weighted = float(group.pop(f"{key}_delta_weighted") or 0)
                group[f"{key}_delta_pct"] = (weighted / weight) if weight > 0 else None
            analyzed_count = int(group.get("analyzed_campaigns") or 0)
            priced_count = int(group.get("priced_analyzed_campaigns") or 0)
            if analyzed_count <= 0:
                group["evaluation"] = "Недостаточно данных"
            elif priced_count == analyzed_count and analyzed_spend > 0:
                if group["roi_pct"] is not None and float(group["roi_pct"]) >= 0:
                    group["evaluation"] = "Окупается"
                elif incremental > 0 or float(group.get("views_delta_pct") or 0) >= 20 or float(group.get("purchases_delta_pct") or 0) >= 20:
                    group["evaluation"] = "Есть рост, не окупается"
                else:
                    group["evaluation"] = "Не окупается"
            else:
                positive = sum(
                    1 for key in ("views", "bookmarks", "purchases", "subscriptions")
                    if group.get(f"{key}_delta_pct") is not None and float(group[f"{key}_delta_pct"]) >= 20.0
                )
                negative = sum(
                    1 for key in ("views", "bookmarks", "purchases", "subscriptions")
                    if group.get(f"{key}_delta_pct") is not None and float(group[f"{key}_delta_pct"]) <= -20.0
                )
                if positive >= 2:
                    group["evaluation"] = "Положительная динамика"
                elif negative >= 2:
                    group["evaluation"] = "Отрицательная динамика"
                else:
                    group["evaluation"] = "Смешанная/неясная"
            out.append(group)
        def sort_key(row: dict[str, Any]):
            value = row.get("bookmarks_delta_pct")
            score = float(value) if value is not None else -1e12
            return (-score, str(row.get("title_ru") or "").casefold())

        out.sort(key=sort_key)
        return out

