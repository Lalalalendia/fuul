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
from .list_cache import ProjectListCacheMixin


class ProjectsRepositoryMixin(ProjectListCacheMixin):
    def add_project(
        self,
        *,
        rulate_book_id: int,
        rulate_url: str,
        title_ru: str,
        account_id: int,
        rulate_chapter_count: int = 0,
    ) -> int:
        # Создаёт новый проект строго внутри существующего Rulate-аккаунта и запрещает смену owner после создания.
        book_id = int(rulate_book_id or 0)
        url = str(rulate_url or "").strip()
        title = str(title_ru or "").strip()
        if book_id <= 0:
            raise ValueError("Некорректный Rulate ID")
        if not url:
            raise ValueError("Пустой Rulate URL")
        if not title:
            raise ValueError("Пустое название проекта")
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Сначала выберите Rulate-аккаунт")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM rulate_accounts WHERE id = ?", (aid,)).fetchone() is None:
                raise ValueError("Rulate-аккаунт не найден")
            cur = self._conn.execute(
                """
                INSERT INTO projects(rulate_book_id, rulate_url, title_ru, rulate_chapter_count, account_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (book_id, url, title, max(0, int(rulate_chapter_count or 0)), aid),
            )
            self._conn.commit()
            return int(cur.lastrowid)
    def import_account_books(self, account_id: int, books: list[dict[str, Any]]) -> dict[str, Any]:
        # Массово создаёт проекты из списка книг Rulate-аккаунта одной транзакцией.
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Не выбран Rulate-аккаунт")
        created_ids: list[int] = []
        skipped_existing: list[int] = []
        conflicts: list[dict[str, Any]] = []
        invalid = 0
        seen_ids: set[int] = set()
        with self._lock:
            if self._conn.execute("SELECT 1 FROM rulate_accounts WHERE id = ?", (aid,)).fetchone() is None:
                raise ValueError("Rulate-аккаунт не найден")
            try:
                self._conn.execute("BEGIN")
                for raw in books or []:
                    if not isinstance(raw, dict):
                        invalid += 1
                        continue
                    book_id = int(raw.get("book_id_site") or raw.get("rulate_book_id") or 0)
                    title = str(raw.get("book_name") or raw.get("title_ru") or "").strip()
                    url = str(raw.get("book_url") or raw.get("rulate_url") or "").strip()
                    if book_id <= 0 or not title or not url or book_id in seen_ids:
                        invalid += 1
                        continue
                    seen_ids.add(book_id)
                    existing = self._conn.execute(
                        "SELECT id, account_id, title_ru FROM projects WHERE rulate_book_id = ?",
                        (book_id,),
                    ).fetchone()
                    if existing is not None:
                        if int(existing["account_id"] or 0) == aid:
                            skipped_existing.append(book_id)
                        else:
                            conflicts.append({
                                "rulate_book_id": book_id,
                                "project_id": int(existing["id"] or 0),
                                "account_id": int(existing["account_id"] or 0),
                                "title_ru": str(existing["title_ru"] or ""),
                            })
                        continue
                    cur = self._conn.execute(
                        """
                        INSERT INTO projects(rulate_book_id, rulate_url, title_ru, rulate_chapter_count, account_id)
                        VALUES (?, ?, ?, 0, ?)
                        """,
                        (book_id, url, title, aid),
                    )
                    created_ids.append(int(cur.lastrowid))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return {
            "created_ids": created_ids,
            "created": len(created_ids),
            "skipped_existing": skipped_existing,
            "skipped": len(skipped_existing),
            "conflicts": conflicts,
            "invalid": invalid,
        }
    def archive_account_books_missing_from_catalog(
        self,
        account_id: int,
        books: list[dict[str, Any]],
        *,
        catalog_complete: bool,
    ) -> dict[str, Any]:
        """Soft-archive projects absent from a verified *whole-account* Rulate catalog.

        This must never be called on a selected subset of books or an individual
        book's TOC. Local chapters, sources, translations and links are retained.
        Failed/partial browser snapshots must not modify lifecycle statuses.
        """
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Не выбран Rulate-аккаунт")
        result: dict[str, Any] = {
            "account_id": aid,
            "archived": 0,
            "archived_books": [],
            "missing_count": 0,
            "snapshot_count": 0,
            "skipped_reason": "",
        }
        if not catalog_complete:
            result["skipped_reason"] = "Список книг не подтверждён как полный — архивирование пропущено"
            return result
        if not isinstance(books, list) or not books:
            result["skipped_reason"] = "Пустой или некорректный список книг — архивирование пропущено"
            return result
        site_ids: set[int] = set()
        for raw in books:
            if not isinstance(raw, dict):
                result["skipped_reason"] = "Повреждённая запись в статистике — архивирование пропущено"
                return result
            try:
                book_id = int(raw.get("book_id_site") or raw.get("rulate_book_id") or 0)
            except (ValueError, TypeError, OverflowError):
                book_id = 0
            if book_id <= 0 or book_id in site_ids or not str(raw.get("book_name") or raw.get("title_ru") or "").strip():
                result["skipped_reason"] = "Некорректные или повторные ID книг — архивирование пропущено"
                return result
            site_ids.add(book_id)
        result["snapshot_count"] = len(site_ids)
        with self._lock:
            if self._conn.execute("SELECT 1 FROM rulate_accounts WHERE id = ?", (aid,)).fetchone() is None:
                raise ValueError("Rulate-аккаунт не найден")
            existing = self._conn.execute(
                """
                SELECT id, rulate_book_id, title_ru, lifecycle_status
                FROM projects
                WHERE account_id = ? AND rulate_book_id > 0
                """, (aid,),
            ).fetchall()
            missing = [
                row for row in existing
                if int(row["rulate_book_id"] or 0) not in site_ids
                and str(row["lifecycle_status"] or "active").lower() != "archive"
            ]
            result["missing_count"] = len(missing)
            # An unexpectedly small catalog usually means login/filter/pagination
            # trouble. Never archive a large share of an established account.
            if len(existing) >= 20 and len(missing) > max(5, int(len(existing) * 0.25)):
                result["skipped_reason"] = (
                    f"Подозрительное сокращение списка: {len(missing)} из {len(existing)} книг. "
                    "Архивирование заблокировано, проверьте статистику аккаунта"
                )
                return result
            try:
                self._conn.execute("BEGIN")
                for row in missing:
                    self._conn.execute(
                        """
                        UPDATE projects SET lifecycle_status = 'archive',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND account_id = ? AND lifecycle_status != 'archive'
                        """, (int(row["id"]), aid),
                    )
                    result["archived_books"].append({
                        "project_id": int(row["id"]),
                        "rulate_book_id": int(row["rulate_book_id"]),
                        "title": str(row["title_ru"] or ""),
                        "previous_status": str(row["lifecycle_status"] or "active"),
                    })
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        result["archived"] = len(result["archived_books"])
        return result

    def _attach_current_translator_hover_members(self, rows: list[ProjectRow]) -> list[ProjectRow]:
        """Attach current Rulate team members for the main-table tooltip in one batch.
        The book owner is the Rulate account that owns the project, not the
        ``is_creator`` flag reported by /members.  When collaborators exist,
        the owner is hidden from the tooltip.  If the owner is the only member,
        the owner remains visible.
        """
        if not rows:
            return rows
        projects_by_id: dict[int, ProjectRow] = {}
        for row in rows:
            project_id = int(row.get("id") or 0)
            if project_id <= 0:
                continue
            row["translator_hover_members"] = ()
            row["translator_team_member_count"] = 0
            projects_by_id[project_id] = row
        if not projects_by_id:
            return rows
        members_by_project: dict[int, list[dict[str, Any]]] = {project_id: [] for project_id in projects_by_id}
        project_ids = list(projects_by_id)
        # Keep comfortably below SQLite's common host-parameter limit.
        for offset in range(0, len(project_ids), 800):
            batch = project_ids[offset : offset + 800]
            placeholders = ",".join("?" for _ in batch)
            with self._read_connection() as conn:
                member_rows = conn.execute(
                    f"""
                    WITH latest_team AS (
                        SELECT project_id, MAX(id) AS snapshot_id
                        FROM rulate_book_team_snapshots
                        WHERE project_id IN ({placeholders})
                        GROUP BY project_id
                    )
                    SELECT
                        lt.project_id,
                        m.translator_id, m.share_percent, m.share_source, m.is_creator, m.role,
                        tp.site_user_id, tp.login, tp.display_name, tp.profile_url
                    FROM latest_team lt
                    JOIN rulate_book_team_members m ON m.snapshot_id = lt.snapshot_id
                    JOIN rulate_translator_profiles tp ON tp.id = m.translator_id
                    ORDER BY
                        lt.project_id ASC,
                        CASE WHEN m.share_percent IS NULL THEN 1 ELSE 0 END ASC,
                        m.share_percent DESC,
                        tp.display_name COLLATE NOCASE ASC,
                        tp.login COLLATE NOCASE ASC
                    """,
                    tuple(batch),
                ).fetchall()
            for member_row in member_rows:
                project_id = int(member_row["project_id"] or 0)
                if project_id in members_by_project:
                    members_by_project[project_id].append(dict(member_row))
        for project_id, project in projects_by_id.items():
            members = members_by_project.get(project_id) or []
            project["translator_team_member_count"] = len(members)
            if not members:
                continue
            owner_site_user_id = int(project.get("account_site_user_id") or 0)
            owner_login = str(project.get("account_login") or "").strip().casefold()
            owners: list[dict[str, Any]] = []
            others: list[dict[str, Any]] = []
            for member in members:
                member_site_user_id = int(member.get("site_user_id") or 0)
                member_login = str(member.get("login") or "").strip().casefold()
                is_owner = bool(
                    (owner_site_user_id > 0 and member_site_user_id == owner_site_user_id)
                    or (owner_login and member_login and member_login == owner_login)
                )
                (owners if is_owner else others).append(member)
            # If there are collaborators, show only them.  If the account owner
            # is the sole team member, keep that one owner visible.  If Rulate
            # did not return the account owner at all, show the members we do have.
            visible = others if others else (owners if owners else members)
            project["translator_hover_members"] = tuple(visible)
        return rows
    def update_rulate_bookmark_by_site_id(self, rulate_book_id: int, count: int) -> bool:
        """Persist observed bookmarks via the indexed Rulate ID, not chapter scans.

        A repeated count only refreshes the checked timestamp once per hour, so
        ordinary navigation does not invalidate the account list unnecessarily.
        """
        bid = int(rulate_book_id or 0)
        count = int(count)
        if bid <= 0 or count < 0:
            raise ValueError("Некорректный ID книги или число закладок")
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE projects
                SET rulate_bookmark_count = ?, rulate_bookmark_checked_at = CURRENT_TIMESTAMP
                WHERE rulate_book_id = ?
                  AND (rulate_bookmark_count IS NULL OR rulate_bookmark_count != ?
                       OR rulate_bookmark_checked_at IS NULL
                       OR rulate_bookmark_checked_at < datetime('now', '-1 hour'))
                """,
                (count, bid, count),
            )
            if cursor.rowcount:
                self._conn.commit()
            return bool(cursor.rowcount)

    def set_project_pinned(self, project_id: int, pinned: bool) -> None:
        # One indexed SQLite update; no chapter scan or account-list refresh.
        pid = int(project_id or 0)
        if pid <= 0:
            raise ValueError("Некорректный идентификатор книги")
        flag = int(bool(pinned))
        with self._lock:
            row = self._conn.execute(
                "SELECT is_pinned FROM projects WHERE id = ?", (pid,)
            ).fetchone()
            if row is None:
                raise ValueError("Книга больше не найдена в базе")
            if int(row["is_pinned"] or 0) == flag:
                return
            self._conn.execute(
                "UPDATE projects SET is_pinned = ? WHERE id = ?", (flag, pid)
            )
            self._conn.commit()

    def list_projects(self, account_id: int | None = None) -> list[ProjectRow]:
        # Возвращает лёгкий main-list projection без повторной агрегации всей rulate_chapters на каждом UI refresh.
        revision = self._project_list_revision()
        cached = self.get_cached_project_rows(account_id, revision=revision)
        if cached is not None:
            return cached
        params: tuple[Any, ...] = ()
        scoped_where = ""
        if account_id is not None:
            scoped_where = "WHERE account_id = ?"
            params = (max(0, int(account_id or 0)),)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                WITH scoped_projects AS (
                    SELECT id, rulate_book_id, rulate_url, title_ru, rulate_chapter_count,
                           stage, status, lifecycle_status, rulate_site_status, last_error,
                           created_at, updated_at, account_id, cover_url, rulate_registered_at, ads_excluded,
                           ad_title, ads_is_new, ads_new_excluded,
                           rulate_bookmark_count, rulate_bookmark_checked_at, is_pinned
                    FROM projects
                    {scoped_where}
                ),
                ranked_sources AS (
                    SELECT
                        ps.project_id, ps.id AS project_source_id, ps.toc_count, ps.source_url, ps.domain,
                        ROW_NUMBER() OVER (
                            PARTITION BY ps.project_id
                            ORDER BY ps.toc_count DESC, ps.is_primary DESC, ps.id ASC
                        ) AS rn
                    FROM project_sources ps
                    JOIN scoped_projects sp ON sp.id = ps.project_id
                )
                SELECT
                    p.id, p.rulate_book_id, p.rulate_url, p.title_ru, p.rulate_chapter_count,
                    p.stage, p.status, p.lifecycle_status, p.rulate_site_status, p.last_error,
                    p.created_at, p.updated_at, p.account_id, p.cover_url, p.rulate_registered_at, p.ads_excluded,
                    p.ad_title, p.ads_is_new, p.ads_new_excluded,
                    p.rulate_bookmark_count, p.rulate_bookmark_checked_at, p.is_pinned,
                    COALESCE(a.login, '') AS account_login,
                    COALESCE(a.site_user_id, 0) AS account_site_user_id,
                    COALESCE(prs.rulate_local_total_count, 0) AS rulate_local_total_count,
                    COALESCE(prs.rulate_synced_chapter_count, 0) AS rulate_synced_chapter_count,
                    COALESCE(ps.toc_count, 0) AS source_chapter_count,
                    COALESCE((
                        SELECT COUNT(*)
                        FROM source_chapters sc
                        WHERE sc.project_source_id = ps.project_source_id
                          AND sc.chapter_index BETWEEN 1 AND ps.toc_count
                          AND sc.translation_status IN ('translated', 'edited')
                          AND sc.translated_text_len > 0
                    ), 0) AS translated_chapter_count,
                    COALESCE(NULLIF(d.source_url, ''), NULLIF(ps.source_url, ''), '') AS source_url_display,
                    COALESCE(NULLIF(d.source_domain, ''), NULLIF(ps.domain, ''), '') AS source_domain_display,
                    COALESCE(d.scan_status, '') AS source_discovery_status,
                    COALESCE(prs.delayed_until, '') AS delayed_until,
                    COALESCE(prs.delayed_chapter_count, 0) AS delayed_chapter_count
                FROM scoped_projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                LEFT JOIN ranked_sources ps ON ps.project_id = p.id AND ps.rn = 1
                LEFT JOIN rulate_source_discovery d ON d.project_id = p.id
                LEFT JOIN project_runtime_summary prs ON prs.project_id = p.id
                ORDER BY p.id ASC
                """,
                params,
            ).fetchall()
        result = [dict(row) for row in rows]
        result = self._attach_current_translator_hover_members(result)
        self._cache_project_rows(account_id, result, revision)
        return result
    def get_project_list_row(self, project_id: int) -> ProjectRow | None:
        # Читает одну строку main project table для точечного UI refresh без полного list_projects().
        pid = int(project_id or 0)
        if pid <= 0:
            return None
        with self._read_connection() as conn:
            row = conn.execute(
                """
                WITH ranked_sources AS (
                    SELECT
                        ps.project_id, ps.id AS project_source_id, ps.toc_count, ps.source_url, ps.domain,
                        ROW_NUMBER() OVER (
                            PARTITION BY ps.project_id
                            ORDER BY ps.toc_count DESC, ps.is_primary DESC, ps.id ASC
                        ) AS rn
                    FROM project_sources ps
                    WHERE ps.project_id = ?
                )
                SELECT
                    p.id, p.rulate_book_id, p.rulate_url, p.title_ru, p.rulate_chapter_count,
                    p.stage, p.status, p.lifecycle_status, p.rulate_site_status, p.last_error,
                    p.created_at, p.updated_at, p.account_id, p.cover_url, p.rulate_registered_at, p.ads_excluded,
                    p.ad_title, p.ads_is_new, p.ads_new_excluded,
                    p.rulate_bookmark_count, p.rulate_bookmark_checked_at, p.is_pinned,
                    COALESCE(a.login, '') AS account_login,
                    COALESCE(a.site_user_id, 0) AS account_site_user_id,
                    COALESCE(prs.rulate_local_total_count, 0) AS rulate_local_total_count,
                    COALESCE(prs.rulate_synced_chapter_count, 0) AS rulate_synced_chapter_count,
                    COALESCE(ps.toc_count, 0) AS source_chapter_count,
                    COALESCE((
                        SELECT COUNT(*)
                        FROM source_chapters sc
                        WHERE sc.project_source_id = ps.project_source_id
                          AND sc.chapter_index BETWEEN 1 AND ps.toc_count
                          AND sc.translation_status IN ('translated', 'edited')
                          AND sc.translated_text_len > 0
                    ), 0) AS translated_chapter_count,
                    COALESCE(NULLIF(d.source_url, ''), NULLIF(ps.source_url, ''), '') AS source_url_display,
                    COALESCE(NULLIF(d.source_domain, ''), NULLIF(ps.domain, ''), '') AS source_domain_display,
                    COALESCE(d.scan_status, '') AS source_discovery_status,
                    COALESCE(prs.delayed_until, '') AS delayed_until,
                    COALESCE(prs.delayed_chapter_count, 0) AS delayed_chapter_count
                FROM projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                LEFT JOIN ranked_sources ps ON ps.project_id = p.id AND ps.rn = 1
                LEFT JOIN rulate_source_discovery d ON d.project_id = p.id
                LEFT JOIN project_runtime_summary prs ON prs.project_id = p.id
                WHERE p.id = ?
                LIMIT 1
                """,
                (pid, pid),
            ).fetchone()
        if row is None:
            return None
        result = self._attach_current_translator_hover_members([dict(row)])
        return result[0] if result else None
    def list_project_ids(self, account_id: int | None = None) -> list[int]:
        """Return project ids without loading project/source/chapter aggregates.
        Statistics graphs use this lightweight path when the user asks for all
        books, including the cross-account catalogue view.
        """
        with self._read_connection() as conn:
            if account_id is None:
                rows = conn.execute("SELECT id FROM projects ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM projects WHERE account_id = ? ORDER BY id ASC",
                    (max(0, int(account_id or 0)),),
                ).fetchall()
        return [int(row["id"] or 0) for row in rows if int(row["id"] or 0) > 0]
    def set_project_lifecycle_status(self, project_id: int, lifecycle_status: str) -> None:
        # Хранит пользовательское состояние книги отдельно от технического pipeline status.
        pid = int(project_id or 0)
        value = str(lifecycle_status or "").strip().lower()
        if value not in {"active", "completed", "archive"}:
            raise ValueError("Некорректное состояние проекта")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM projects WHERE id = ?", (pid,)).fetchone() is None:
                raise ValueError("Проект не найден")
            self._conn.execute(
                "UPDATE projects SET lifecycle_status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (value, pid),
            )
            self._conn.commit()
    def get_project_translation_prompt(self, project_id: int) -> dict[str, str]:
        # Возвращает сохранённый именно для проекта выбор translation prompt и его зафиксированный текст.
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT translation_prompt_name, translation_prompt_text FROM projects WHERE id = ?",
                (int(project_id or 0),),
            ).fetchone()
        if not row:
            return {"name": "", "text": ""}
        return {
            "name": str(row["translation_prompt_name"] or ""),
            "text": str(row["translation_prompt_text"] or ""),
        }
    def save_project_translation_prompt(self, project_id: int, *, name: str, text: str) -> None:
        # Сохраняет project-local translation prompt, чтобы выбор одного проекта не протекал в другой.
        pid = int(project_id or 0)
        prompt_text = str(text or "").strip()
        if pid <= 0:
            raise ValueError("Некорректный project ID")
        if not prompt_text:
            raise ValueError("Промпт проекта не может быть пустым")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE projects
                SET translation_prompt_name = ?, translation_prompt_text = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (str(name or "__custom__").strip() or "__custom__", prompt_text, pid),
            )
            if cur.rowcount <= 0:
                raise ValueError("Проект не найден")
            self._conn.commit()
    def get_project(self, project_id: int) -> ProjectRow | None:
        # Возвращает один проект вместе с привязанным Rulate-аккаунтом.
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT p.*, COALESCE(a.login, '') AS account_login, COALESCE(a.site_user_id, 0) AS account_site_user_id
                FROM projects p
                LEFT JOIN rulate_accounts a ON a.id = p.account_id
                WHERE p.id = ?
                """,
                (int(project_id or 0),),
            ).fetchone()
        return dict(row) if row else None
    def get_project_by_rulate_id(self, rulate_book_id: int) -> ProjectRow | None:
        # Находит локальный проект по ID книги на Rulate.
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE rulate_book_id = ?",
                (int(rulate_book_id or 0),),
            ).fetchone()
        return dict(row) if row else None
    def get_projects_by_rulate_ids(self, rulate_book_ids: list[int]) -> dict[int, ProjectRow]:
        # Bulk lookup for account-book imports; avoids one SELECT per remote book row.
        ids = sorted({int(value) for value in rulate_book_ids if int(value or 0) > 0})
        if not ids:
            return {}
        result: dict[int, dict[str, Any]] = {}
        with self._read_connection() as conn:
            for offset in range(0, len(ids), 800):
                chunk = ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM projects WHERE rulate_book_id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    result[int(item.get("rulate_book_id") or 0)] = item
        return result
    def set_state(self, project_id: int, *, stage: str, status: str, last_error: str = "") -> None:
        # Обновляет отображаемый этап и статус проекта.
        clean_stage = str(stage or "").strip()
        clean_status = str(status or "").strip()
        if not clean_stage or not clean_status:
            raise ValueError("stage/status are required")
        with self._lock:
            self._conn.execute(
                """
                UPDATE projects
                SET stage = ?, status = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (clean_stage, clean_status, str(last_error or ""), int(project_id or 0)),
            )
            self._conn.commit()
    def delete_project(self, project_id: int) -> None:
        # Удаляет локальный проект и его source-привязки, не затрагивая existing source DB.
        self.delete_projects([project_id])
    def delete_projects(self, project_ids: list[int] | tuple[int, ...] | set[int]) -> int:
        # Массово удаляет локальные проекты одной транзакцией. На Rulate ничего не удаляется.
        ids = sorted({int(value or 0) for value in project_ids if int(value or 0) > 0})
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            cur = self._conn.execute(f"DELETE FROM projects WHERE id IN ({placeholders})", tuple(ids))
            deleted = max(0, int(cur.rowcount or 0))
            self._conn.commit()
            return deleted
