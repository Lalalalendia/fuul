from __future__ import annotations

from typing import Any

from .policy import ad_pool_reason, advertising_title


class AdPoolSettingsRepositoryMixin:
    def get_account_ad_settings(self, account_id: int) -> dict[str, Any]:
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT ads_pool_mode, ads_new_min_book_id FROM rulate_accounts WHERE id = ?",
                (int(account_id or 0),),
            ).fetchone()
        if row is None:
            raise ValueError("Rulate-аккаунт не найден")
        return dict(row)

    def list_account_ad_pool_projects(self, account_id: int) -> list[dict[str, Any]]:
        # Include excluded and coverless books so the user can manage them.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT p.id, p.account_id, p.rulate_book_id, p.rulate_url, p.title_ru,
                       p.cover_url, p.ads_excluded, p.ad_title, p.ads_is_new, p.ads_new_excluded,
                       a.ads_pool_mode, a.ads_new_min_book_id, a.ads_settings_revision
                FROM projects p JOIN rulate_accounts a ON a.id = p.account_id
                WHERE p.account_id = ?
                ORDER BY p.id ASC
                """,
                (int(account_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def _list_ad_pool_candidates(
        self, *, account_id: int | None, exclude_project_id: int, require_cover: bool,
    ) -> list[dict[str, Any]]:
        exclude_id = int(exclude_project_id or 0)
        aid = int(account_id or 0)
        if exclude_id > 0:
            with self._read_connection() as conn:
                owner = conn.execute("SELECT account_id FROM projects WHERE id = ?", (exclude_id,)).fetchone()
            if owner is None or (aid > 0 and aid != int(owner[0] or 0)):
                return []
            aid = int(owner[0] or 0)
        if aid <= 0:
            return []
        return [
            row for row in self.list_account_ad_pool_projects(aid)
            if int(row["id"]) != exclude_id and not ad_pool_reason(
                row, mode=row["ads_pool_mode"], min_book_id=int(row["ads_new_min_book_id"]),
                require_cover=require_cover,
            )
        ]

    def save_account_ad_settings(
        self,
        account_id: int,
        *,
        pool_mode: str | None = None,
        min_book_id: int | None = None,
        project_changes: list[dict[str, Any]] | None = None,
    ) -> dict[str, int]:
        """Save a dialog atomically. Patch only edited fields; keep remote metadata intact."""
        aid = int(account_id or 0)
        if pool_mode is not None and pool_mode not in {"all", "new"}:
            raise ValueError("Неизвестный режим рекламного пула")
        if min_book_id is not None and not 0 <= int(min_book_id) <= 2_147_483_647:
            raise ValueError("Минимальный ID должен быть от 0 до 2147483647")
        fields = {"ad_title", "ads_is_new", "ads_new_excluded"}
        normalized = []
        seen = set()
        for change in project_changes or []:
            pid = int(change.get("id") or 0)
            if pid <= 0 or pid in seen or set(change) - fields - {"id"}:
                raise ValueError("Некорректные настройки книги")
            seen.add(pid)
            patch = {}
            for field in fields & change.keys():
                patch[field] = str(change[field] or "").strip() if field == "ad_title" else int(bool(change[field]))
            normalized.append((pid, patch))

        marked = 0
        changed = 0
        # Connection context rolls back the complete edit, including invalidation,
        # if any book disappeared or moved to another account since the dialog opened.
        with self._lock, self._conn:
            account = self._conn.execute(
                "SELECT ads_pool_mode, ads_new_min_book_id FROM rulate_accounts WHERE id = ?", (aid,),
            ).fetchone()
            if account is None:
                raise ValueError("Rulate-аккаунт не найден")
            old_mode = str(account["ads_pool_mode"])
            old_min = int(account["ads_new_min_book_id"])
            mode = old_mode if pool_mode is None else pool_mode
            minimum = old_min if min_book_id is None else int(min_book_id)
            pool_changed = mode != old_mode or (mode == "new" and minimum != old_min)
            title_changes = []
            for pid, patch in normalized:
                row = self._conn.execute(
                    """SELECT id, rulate_book_id, title_ru, ad_title, cover_url,
                              ads_excluded, ads_is_new, ads_new_excluded
                       FROM projects WHERE id = ? AND account_id = ?""", (pid, aid),
                ).fetchone()
                if row is None:
                    raise ValueError("Книга не найдена в выбранном аккаунте")
                before = dict(row)
                patch = {key: value for key, value in patch.items() if before[key] != value}
                if not patch:
                    continue
                after = {**before, **patch}
                if advertising_title(before) != advertising_title(after):
                    title_changes.append(pid)
                if mode == "new":
                    before_member = not ad_pool_reason(before, mode=mode, min_book_id=minimum, require_cover=False)
                    after_member = not ad_pool_reason(after, mode=mode, min_book_id=minimum, require_cover=False)
                    pool_changed = pool_changed or before_member != after_member
                assignments = ", ".join(f"{key} = ?" for key in patch)
                self._conn.execute(
                    f"UPDATE projects SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (*patch.values(), pid),
                )
                changed += 1
            if changed or mode != old_mode or minimum != old_min:
                self._conn.execute(
                    """UPDATE rulate_accounts SET ads_pool_mode = ?, ads_new_min_book_id = ?,
                       ads_settings_revision = ads_settings_revision + 1,
                       updated_at = CURRENT_TIMESTAMP WHERE id = ?""", (mode, minimum, aid),
                )
            if pool_changed:
                cursor = self._conn.execute(
                    """UPDATE chapter_ads SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP
                       WHERE owner_project_id IN (SELECT id FROM projects WHERE account_id = ?)""", (aid,),
                )
                marked = max(0, cursor.rowcount)
            else:
                for pid in title_changes:
                    cursor = self._conn.execute(
                        """UPDATE chapter_ads SET needs_regen = 1, updated_at = CURRENT_TIMESTAMP
                           WHERE needs_regen = 0 AND id IN (
                               SELECT chapter_ad_id FROM chapter_ad_projects WHERE advertised_project_id = ?
                           )""", (pid,),
                    )
                    marked += max(0, cursor.rowcount)
        return {"changed_projects": changed, "marked_regen": marked}

    def save_project_ad_settings(self, project_id: int, **changes: Any) -> dict[str, int]:
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            row = conn.execute("SELECT account_id FROM projects WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise ValueError("Книга не найдена")
        return self.save_account_ad_settings(int(row[0]), project_changes=[{**changes, "id": pid}])
