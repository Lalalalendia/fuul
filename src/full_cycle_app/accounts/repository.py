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

class AccountsRepositoryMixin:
    def add_account(self, *, login: str, site_user_id: int, account_url: str = "", user_agent: str = "") -> int:
        # Создаёт или обновляет глобальный Rulate-аккаунт без хранения пароля.
        clean_login = str(login or "").strip()
        clean_site_user_id = int(site_user_id or 0)
        if not clean_login or clean_site_user_id <= 0:
            raise ValueError("Некорректный Rulate-аккаунт")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rulate_accounts(login, site_user_id, account_url, user_agent)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(login) DO UPDATE SET
                    site_user_id = excluded.site_user_id,
                    account_url = excluded.account_url,
                    user_agent = excluded.user_agent,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (clean_login, clean_site_user_id, str(account_url or "").strip(), str(user_agent or "").strip()),
            )
            row = self._conn.execute("SELECT id FROM rulate_accounts WHERE login = ?", (clean_login,)).fetchone()
            self._conn.commit()
        return int(row[0]) if row else 0

    def list_accounts(self) -> list[AccountRow]:
        # Возвращает все Rulate-аккаунты с количеством привязанных проектов.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT a.*, COUNT(p.id) AS project_count
                FROM rulate_accounts a
                LEFT JOIN projects p ON p.account_id = a.id
                GROUP BY a.id
                ORDER BY a.login COLLATE NOCASE ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_account(self, account_id: int) -> AccountRow | None:
        # Возвращает один Rulate-аккаунт по локальному ID.
        with self._read_connection() as conn:
            row = conn.execute("SELECT * FROM rulate_accounts WHERE id = ?", (int(account_id or 0),)).fetchone()
        return dict(row) if row else None

    def update_account_auth(self, account_id: int, *, success: bool) -> None:
        # Фиксирует результат ручной Chrome-авторизации аккаунта.
        with self._lock:
            self._conn.execute(
                """
                UPDATE rulate_accounts
                SET auth_status = ?, last_auth = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE last_auth END, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                ("authorized" if success else "failed", 1 if success else 0, int(account_id or 0)),
            )
            self._conn.commit()

    def assign_project_account(self, project_id: int, account_id: int) -> None:
        # Разрешает только одноразовую миграцию legacy project account_id=0; существующего владельца менять нельзя.
        pid = int(project_id or 0)
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Проект должен принадлежать реальному Rulate-аккаунту")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM rulate_accounts WHERE id = ?", (aid,)).fetchone() is None:
                raise ValueError("Rulate-аккаунт не найден")
            project = self._conn.execute("SELECT account_id FROM projects WHERE id = ?", (pid,)).fetchone()
            if project is None:
                raise ValueError("Проект не найден")
            current = int(project[0] or 0)
            if current == aid:
                return
            if current > 0:
                raise ValueError("Владелец проекта уже задан и не может быть изменён")
            self._conn.execute(
                "UPDATE projects SET account_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND account_id = 0",
                (aid, pid),
            )
            self._conn.commit()

    def change_project_account(
        self, project_id: int, account_id: int, *, expected_account_id: int,
    ) -> bool:
        """Change the *access account* for the same book, never its identity.

        This is an explicit book-level operation. Legacy assign_project_account
        remains restricted to first-time migration; this method is called only
        after an operator has confirmed editing access on the same Rulate book.
        Published chapters, translations, source links and glossary are untouched.
        """
        pid = int(project_id or 0)
        aid = int(account_id or 0)
        expected = int(expected_account_id or 0)
        if pid <= 0 or aid <= 0 or expected < 0:
            raise ValueError("Выберите существующий проект и аккаунт Rulate")
        with self._lock:
            project = self._conn.execute(
                "SELECT id, account_id, rulate_book_id, status FROM projects WHERE id=?", (pid,)
            ).fetchone()
            if project is None:
                raise ValueError("Проект не найден")
            old = int(project["account_id"] or 0)
            if old != expected:
                raise ValueError("Аккаунт проекта изменился: обновите список книг и повторите выбор")
            if self._conn.execute("SELECT 1 FROM rulate_accounts WHERE id=?", (aid,)).fetchone() is None:
                raise ValueError("Rulate-аккаунт не найден")
            if old == aid:
                return False
            if int(project["rulate_book_id"] or 0) <= 0:
                raise ValueError("У проекта нет книги Rulate для проверки доступа")
            status = str(project["status"] or "").strip().lower()
            if status.endswith("_running") or status in {"translation_preparing", "publishing"}:
                raise ValueError("Сначала завершите текущую операцию над книгой")
            pending = self._conn.execute(
                """SELECT 1 FROM source_chapters sc
                   JOIN project_sources ps ON ps.id=sc.project_source_id
                   WHERE ps.project_id=? AND sc.publish_status='publishing' LIMIT 1""", (pid,)
            ).fetchone()
            if pending is not None:
                raise ValueError("Есть незавершённая отправка глав: сначала сверьте её результат")
            if self._conn.execute(
                "SELECT 1 FROM automation_runs WHERE status='running' LIMIT 1"
            ).fetchone() is not None:
                raise ValueError("Дождитесь завершения Авторежима")
            if self._conn.execute(
                "SELECT 1 FROM account_full_sync_runs WHERE status='running' LIMIT 1"
            ).fetchone() is not None:
                raise ValueError("Дождитесь завершения полной синхронизации аккаунта")
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                changed = self._conn.execute(
                    """UPDATE projects SET account_id=?, updated_at=CURRENT_TIMESTAMP
                       WHERE id=? AND account_id=?""", (aid, pid, old),
                ).rowcount
                if changed != 1:
                    raise RuntimeError("Проект изменился одновременно с назначением аккаунта")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return True

    def delete_account(self, account_id: int) -> None:
        # Удаляет аккаунт только когда у него нет проектов, сохраняя строгую hierarchy account→projects.
        aid = int(account_id or 0)
        with self._lock:
            project_count = int(self._conn.execute("SELECT COUNT(*) FROM projects WHERE account_id = ?", (aid,)).fetchone()[0] or 0)
            if project_count > 0:
                raise ValueError(f"У аккаунта есть проекты: {project_count}. Сначала удалите их.")
            self._conn.execute("DELETE FROM rulate_accounts WHERE id = ?", (aid,))
            self._conn.commit()

    def count_unassigned_projects(self) -> int:
        # Возвращает число legacy-проектов без владельца для одноразовой миграционной группы UI.
        with self._read_connection() as conn:
            row = conn.execute("SELECT COUNT(*) FROM projects WHERE account_id = 0").fetchone()
        return int(row[0] or 0) if row else 0

    def create_account_full_sync_run(self, account_id: int, options: dict[str, Any]) -> int:
        aid = int(account_id or 0)
        if aid <= 0:
            raise ValueError("Не выбран Rulate-аккаунт")
        payload = json.dumps(dict(options or {}), ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO account_full_sync_runs(account_id,status,options_json,current_stage,stage_index) VALUES (?, 'running', ?, '', 0)",
                (aid, payload),
            )
            self._conn.commit()
            return int(cur.lastrowid)
    def update_account_full_sync_run(self, run_id: int, *, status: str | None = None, current_stage: str | None = None, stage_index: int | None = None, last_error: str | None = None, finished: bool = False) -> None:
        rid = int(run_id or 0)
        if rid <= 0: return
        fields = ["updated_at = CURRENT_TIMESTAMP"]; values: list[Any] = []
        if status is not None: fields.append("status = ?"); values.append(str(status))
        if current_stage is not None: fields.append("current_stage = ?"); values.append(str(current_stage))
        if stage_index is not None: fields.append("stage_index = ?"); values.append(max(0, int(stage_index)))
        if last_error is not None: fields.append("last_error = ?"); values.append(str(last_error))
        if finished: fields.append("finished_at = CURRENT_TIMESTAMP")
        values.append(rid)
        with self._lock:
            self._conn.execute(f"UPDATE account_full_sync_runs SET {', '.join(fields)} WHERE id = ?", tuple(values))
            self._conn.commit()
    def log_account_full_sync_event(self, run_id: int, *, stage: str, message: str, level: str = "info") -> None:
        rid = int(run_id or 0)
        if rid <= 0: return
        with self._lock:
            self._conn.execute("INSERT INTO account_full_sync_events(run_id,stage,level,message) VALUES (?,?,?,?)", (rid, str(stage or ""), str(level or "info"), str(message or "")))
            self._conn.commit()
    def get_pending_account_full_sync_run(self, account_id: int | None = None) -> FullSyncRunRow | None:
        where = "status IN ('running','paused')"; params: tuple[Any, ...] = ()
        if account_id is not None and int(account_id or 0) > 0:
            where += " AND account_id = ?"; params = (int(account_id),)
        with self._read_connection() as conn:
            row = conn.execute(f"SELECT * FROM account_full_sync_runs WHERE {where} ORDER BY updated_at DESC,id DESC LIMIT 1", params).fetchone()
        if not row: return None
        item = dict(row)
        try: item["options"] = json.loads(str(item.get("options_json") or "{}"))
        except Exception: item["options"] = {}
        return item
    def list_account_full_sync_events(self, run_id: int, limit: int = 500) -> list[dict[str, Any]]:
        with self._read_connection() as conn:
            rows = conn.execute("SELECT * FROM account_full_sync_events WHERE run_id = ? ORDER BY id DESC LIMIT ?", (int(run_id or 0), max(1, int(limit or 500)))).fetchall()
        return [dict(row) for row in reversed(rows)]
