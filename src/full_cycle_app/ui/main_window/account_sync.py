from __future__ import annotations

import shutil
from PyQt6.QtWidgets import QMessageBox
from full_cycle_app.browser.profiles import get_requests_cookies_path, get_shared_profile_dir
from full_cycle_app.browser.runtime import terminate_owned_profile_chrome
from full_cycle_app.browser.sessions import ManualChromeSessionRegistry
from full_cycle_app.common.qt_lifecycle import qt_call_or_default, qt_thread_is_running
from full_cycle_app.publishing.worker import LoginWorker
from full_cycle_app.rulate.account_sync import RulateAccountProjectsSyncWorker
from full_cycle_app.rulate.profile_browser import RulateProfileBrowserWorker

class AccountSyncMainWindowActions:
    def _sync_rulate_account_projects(self, account_id: int) -> None:
        # Один Chrome-session проходит все книги аккаунта и синхронизирует TOC + видимое состояние перевода.
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Синхронизация аккаунта", "Rulate-аккаунт не найден")
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            QMessageBox.information(self, "Синхронизация аккаунта", "Синхронизация аккаунта уже выполняется")
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Синхронизация аккаунта", "Сначала завершите авторизацию аккаунта")
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self, "Синхронизация аккаунта", "Сначала завершите синхронизацию отдельного проекта")
            return
        if self._publisher_is_running():
            QMessageBox.information(self, "Синхронизация аккаунта", "Сначала завершите выкладку")
            return

        selected_lifecycles = self._selected_project_lifecycles()
        if not selected_lifecycles:
            QMessageBox.information(
                self,
                "Синхронизация аккаунта",
                "Отметьте хотя бы одну категорию проектов: Активные, Завершённые или Архив.",
            )
            return
        project_ids = self._account_sync_project_ids(aid)
        if not project_ids:
            QMessageBox.information(
                self,
                "Синхронизация аккаунта",
                "В отмеченных категориях нет проектов с ID на Rulate.",
            )
            return

        login = str(account.get("login") or "")
        lifecycle_order = (("active", "Активные"), ("completed", "Завершённые"), ("archive", "Архив"))
        lifecycle_label = ", ".join(label for value, label in lifecycle_order if value in selected_lifecycles)
        self._active_account_sync_id = aid
        worker = RulateAccountProjectsSyncWorker(
            project_store=self._project_store,
            account_id=aid,
            project_ids=project_ids,
            headless=False,
            parent=self,
        )
        self._account_sync_worker = worker
        worker.status.connect(self._on_account_sync_status)
        worker.progress.connect(self._on_account_sync_progress)
        worker.completed.connect(self._on_account_sync_finished)
        worker.failed.connect(self._on_account_sync_failed)
        worker.finished.connect(self._cleanup_account_sync_worker)
        self.accounts_widget.set_busy(True)
        self.status.setText(f"Rulate: синхронизация проектов {login}")
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._append_log(
            f"[ACCOUNT_SYNC] start | account={aid} | login={login} | "
            f"filters={lifecycle_label or '—'} | projects={len(project_ids)}"
        )
        worker.start()

    def _on_account_sync_status(self, message: str) -> None:
        text = str(message or "")
        if text:
            self.status.setText(text)
            self._append_log(text)

    def _on_account_sync_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, int(value or 0))))

    def _on_account_sync_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        aid = int(data.get("account_id") or self._active_account_sync_id or 0)
        if data.get("stopped"):
            self.status.setText("Синхронизация аккаунта остановлена")
            self._append_log(f"[ACCOUNT_SYNC] stopped | account={aid}")
            if self._full_sync_running and self._full_sync_current_stage() == "rulate":
                self._full_sync_pause("Остановлено пользователем")
            return

        total = int(data.get("total") or 0)
        done = int(data.get("done") or 0)
        failed = int(data.get("failed") or 0)
        lifecycle_counts = dict(data.get("lifecycle_counts") or {})
        unknown = list(data.get("unknown_statuses") or [])
        archived_by_catalog = int(data.get("archived_by_catalog") or 0)
        archive_skip_reason = str(data.get("archive_skip_reason") or "")
        self._append_log(
            f"[ACCOUNT_SYNC] done | account={aid} | {done}/{total} | errors={failed} | "
            f"active={int(lifecycle_counts.get('active') or 0)} | "
            f"completed={int(lifecycle_counts.get('completed') or 0)} | "
            f"archive={int(lifecycle_counts.get('archive') or 0)} | "
            f"autoarchive={archived_by_catalog}"
            + (f" | autoarchive skipped: {archive_skip_reason}" if archive_skip_reason else "")
        )
        for item in unknown:
            self._append_log(
                f"[ACCOUNT_SYNC WARN] project={int(item.get('project_id') or 0)} | "
                f"неизвестное состояние Rulate: {str(item.get('site_status') or '—')}"
            )
        for item in list(data.get("errors") or []):
            self._append_log(
                f"[ACCOUNT_SYNC ERROR] project={int(item.get('project_id') or 0)} | {str(item.get('error') or '')}"
            )

        self._reload_accounts()
        if aid > 0:
            self.accounts_widget.select_account(aid)
        self._reload_projects()
        card = self._project_card
        if card is not None:
            project = self._project_store.get_project(card.project_id)
            if project and int(project.get("account_id") or 0) == aid:
                self._refresh_project_card(card.project_id)
        self.status.setText(
            f"Rulate: синхронизировано {done}/{total}, ошибок {failed}, "
            f"архивировано отсутствующих {archived_by_catalog}"
        )
        if self._full_sync_running and self._full_sync_current_stage() == "rulate":
            self._full_sync_stage_done(
                f"Rulate: {done}/{total}, ошибок {failed}, "
                f"архивировано отсутствующих {archived_by_catalog}"
            )

    def _on_account_sync_failed(self, message: str) -> None:
        text = str(message or "Не удалось синхронизировать проекты аккаунта")
        self.status.setText("Ошибка синхронизации аккаунта")
        self._append_log(f"[ACCOUNT_SYNC ERROR] {text}")
        if self._full_sync_running and self._full_sync_current_stage() == "rulate":
            self._full_sync_pause(text)
            return
        QMessageBox.warning(self, "Синхронизация аккаунта", text)

    def _cleanup_account_sync_worker(self) -> None:
        worker = self._account_sync_worker
        if worker is not None:
            worker.deleteLater()
        self._account_sync_worker = None
        self._active_account_sync_id = None
        self.accounts_widget.set_busy(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        if self.status.text().startswith("[ACCOUNT_SYNC]"):
            self.status.setText("Готово")

    def _authorize_rulate_account(self, account_id: int) -> None:
        # Открывает shared Chrome-profile выбранного аккаунта и ждёт existing-признак «Выйти».
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Аккаунты", "Авторизация уже выполняется")
            return
        account = self._project_store.get_account(int(account_id or 0))
        if not account:
            QMessageBox.warning(self, "Аккаунты", "Rulate-аккаунт не найден")
            return
        manual_kind = ManualChromeSessionRegistry.active_kind(int(account_id or 0))
        if manual_kind:
            QMessageBox.information(
                self,
                "Аккаунты",
                f"Профиль уже открыт вручную ({manual_kind}). Закройте текущую Chrome-сессию перед авторизацией.",
            )
            return
        login = str(account.get("login") or "")
        profile_dir = get_shared_profile_dir(int(account_id), login=login)
        profile_dir.mkdir(parents=True, exist_ok=True)
        worker = LoginWorker(profile_dir=profile_dir, account_id=int(account_id), login=login)
        self._account_login_worker = worker
        self._active_login_account_id = int(account_id)
        worker.status.connect(self._on_account_login_status)
        worker.done.connect(self._on_account_login_done)
        worker.expires_soon.connect(
            lambda seconds, aid=int(account_id), current=worker: self._on_manual_chrome_expiring(aid, current, seconds, "авторизация")
        )
        worker.automation_close_requested.connect(
            lambda aid=int(account_id), current=worker: self._on_manual_chrome_automation_requested(aid, current, "авторизация")
        )
        worker.finished.connect(self._on_account_login_finished)
        self.accounts_widget.set_busy(True)
        self.status.setText(f"Rulate: авторизация {login}")
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self._append_log(f"[ACCOUNT] login start | id={account_id} | login={login} | profile={profile_dir}")
        worker.start()

    def _open_project_rulate_in_account_profile(self, project_id: int, url: str) -> None:
        # Открывает страницу книги только в shared Chrome-profile владельца проекта.
        pid = int(project_id or 0)
        project = self._project_store.get_project(pid)
        if not project:
            QMessageBox.warning(self._project_card or self, "Rulate", "Проект не найден")
            return
        account_id = int(project.get("account_id") or 0)
        if account_id <= 0:
            QMessageBox.warning(
                self._project_card or self,
                "Rulate",
                "Проект не привязан к Rulate-аккаунту. Нельзя выбрать профиль Chrome.",
            )
            return
        account = self._project_store.get_account(account_id)
        if not account:
            QMessageBox.warning(self._project_card or self, "Rulate", "Аккаунт проекта не найден")
            return

        target_url = str(url or project.get("rulate_url") or "").strip()
        if not target_url:
            QMessageBox.warning(self._project_card or self, "Rulate", "У проекта не задан URL Rulate")
            return

        existing = self._profile_browser_workers.get(account_id)
        if existing is not None and qt_thread_is_running(existing):
            qt_call_or_default(existing, "open_url", target_url)
            self.status.setText(f"Chrome: открываю ссылку проекта #{pid} в профиле аккаунта")
            self._append_log(f"[RULATE_BROWSER] reuse | project={pid} | account={account_id} | url={target_url}")
            return

        manual_kind = ManualChromeSessionRegistry.active_kind(account_id)
        if manual_kind:
            QMessageBox.information(
                self._project_card or self,
                "Chrome",
                f"Профиль аккаунта уже открыт вручную ({manual_kind}). Закройте текущую сессию или дождитесь её завершения.",
            )
            return

        login = str(account.get("login") or "")
        profile_dir = get_shared_profile_dir(account_id, login=login)
        worker = RulateProfileBrowserWorker(
            profile_dir=profile_dir,
            account_id=account_id,
            login=login,
            initial_url=target_url,
        )
        self._profile_browser_workers[account_id] = worker
        worker.status.connect(self._on_profile_browser_status)
        worker.bookmark_seen.connect(self._on_profile_browser_bookmark_seen)
        worker.failed.connect(lambda message, aid=account_id: self._on_profile_browser_failed(aid, message))
        worker.expires_soon.connect(
            lambda seconds, aid=account_id, current=worker: self._on_manual_chrome_expiring(aid, current, seconds, "ручной просмотр")
        )
        worker.automation_close_requested.connect(
            lambda aid=account_id, current=worker: self._on_manual_chrome_automation_requested(aid, current, "ручной просмотр")
        )
        worker.finished.connect(
            lambda aid=account_id, current=worker: self._cleanup_profile_browser_worker(aid, current)
        )
        self.status.setText(f"Rulate: открываю проект #{pid} через аккаунт {login or account_id}")
        self._append_log(
            f"[RULATE_BROWSER] open | project={pid} | account={account_id} | profile={profile_dir} | url={target_url}"
        )
        worker.start()

    def _on_manual_chrome_automation_requested(self, account_id: int, worker, label: str) -> None:
        # Спрашивает, можно ли закрыть ручной Chrome перед автоматической операцией с тем же профилем.
        aid = int(account_id or 0)
        if self._profile_browser_workers.get(aid) is not worker or not qt_thread_is_running(worker):
            qt_call_or_default(worker, "resolve_automation_close", True)
            return
        box = QMessageBox(self._project_card or self)
        box.setWindowTitle("Chrome")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            f"Профиль аккаунта #{aid} сейчас открыт вручную ({label}).\n"
            "Для автоматической операции нужно закрыть этот Chrome."
        )
        close_button = box.addButton("Закрыть Chrome и продолжить", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        approved = box.clickedButton() is close_button
        if self._profile_browser_workers.get(aid) is worker:
            qt_call_or_default(worker, "resolve_automation_close", approved)
        self._append_log(f"[CHROME_SESSION] automation preempt | account={aid} | kind={label} | approved={int(approved)}")

    def _on_manual_chrome_expiring(self, account_id: int, worker, seconds: int, label: str) -> None:
        # Предлагает продлить ручную Chrome-сессию за минуту до автоматического закрытия.
        aid = int(account_id or 0)
        if self._profile_browser_workers.get(aid) is not worker or not qt_thread_is_running(worker):
            return
        box = QMessageBox(self._project_card or self)
        box.setWindowTitle("Chrome")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            f"Ручная Chrome-сессия аккаунта #{aid} ({label}) закроется примерно через "
            f"{max(1, int(seconds or 0))} сек.\nПродлить ещё на 15 минут?"
        )
        extend_button = box.addButton("Продлить на 15 минут", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Закрыть Chrome", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        # QMessageBox.exec() runs a nested event loop. The worker may finish and be
        # deleteLater()-ed while the dialog is open, so revalidate it before every call.
        if self._profile_browser_workers.get(aid) is not worker or not qt_thread_is_running(worker):
            return
        if box.clickedButton() is extend_button:
            qt_call_or_default(worker, "extend_session")
            self.status.setText("Chrome: ручная сессия продлена на 15 минут")
            self._append_log(f"[CHROME_SESSION] extended | account={aid} | kind={label} | ttl=900s")
        else:
            qt_call_or_default(worker, "stop", "ttl_declined")

    def _stop_manual_chrome_worker(self, worker, reason: str = "app_shutdown") -> None:
        # Штатно закрывает manual worker и при зависании добивает только Chrome его app-owned профиля.
        if worker is None or not qt_thread_is_running(worker):
            return
        qt_call_or_default(worker, "stop", reason)
        if qt_call_or_default(worker, "wait", 8_000, default=True):
            return
        profile_dir = getattr(worker, "profile_dir", None)
        if profile_dir is not None:
            terminate_owned_profile_chrome(profile_dir)
        if not qt_call_or_default(worker, "wait", 2_500, default=True):
            self._append_log(f"[CHROME_SESSION WARN] manual worker did not stop | profile={profile_dir}")

    def _on_profile_browser_bookmark_seen(self, rulate_book_id: int, count: int) -> None:
        """Refresh only one visible row; don't rescan chapters or reset the table."""
        project = self._project_store.get_project_by_rulate_id(rulate_book_id)
        if not project or int(project.get("account_id") or 0) != self.accounts_widget.selected_account_id():
            return
        project_id = int(project.get("id") or 0)
        row_index = self._projects_model.row_for_project_id(project_id)
        if row_index < 0:
            return
        row = self._projects_model.project_at(row_index)
        if row.get("rulate_bookmark_count") == count:
            return
        row["rulate_bookmark_count"] = count
        row["rulate_bookmark_checked_at"] = project.get("rulate_bookmark_checked_at")
        self._projects_model.upsert_row(row)
        # These rows back the active/completed/archive filters (in-memory only).
        for entry in getattr(self, "_account_projects_all_rows", []):
            if int(entry.get("id") or 0) == project_id:
                entry["rulate_bookmark_count"] = count
                entry["rulate_bookmark_checked_at"] = row["rulate_bookmark_checked_at"]
                break

    def _on_profile_browser_status(self, message: str) -> None:
        text = str(message or "")
        if text:
            self.status.setText(text)
            self._append_log(f"[RULATE_BROWSER] {text}")

    def _on_profile_browser_failed(self, account_id: int, message: str) -> None:
        text = str(message or "Не удалось открыть Chrome-профиль Rulate")
        self.status.setText("Ошибка открытия Rulate")
        self._append_log(f"[RULATE_BROWSER ERROR] account={int(account_id or 0)} | {text}")
        QMessageBox.warning(self._project_card or self, "Rulate", text)

    def _cleanup_profile_browser_worker(self, account_id: int, worker: RulateProfileBrowserWorker) -> None:
        aid = int(account_id or 0)
        if self._profile_browser_workers.get(aid) is worker:
            self._profile_browser_workers.pop(aid, None)
        qt_call_or_default(worker, "deleteLater")

    def _on_account_login_status(self, message: str, success: bool) -> None:
        # Показывает existing LoginWorker status в общем журнале и строке состояния.
        prefix = "OK" if success else "..."
        text = str(message or "")
        self.status.setText(text)
        self._append_log(f"[LOGIN {prefix}] {text}")

    def _on_account_login_done(self, success: bool) -> None:
        # Сохраняет результат ручной Chrome-авторизации в глобальном account registry.
        account_id = int(self._active_login_account_id or 0)
        if account_id > 0:
            self._project_store.update_account_auth(account_id, success=bool(success))
        self._reload_accounts()
        self._reload_projects()

    def _on_account_login_finished(self) -> None:
        # Освобождает завершённый LoginWorker и возвращает account UI в рабочее состояние.
        worker = self._account_login_worker
        if worker is not None:
            worker.deleteLater()
        self._account_login_worker = None
        self._active_login_account_id = None
        self.accounts_widget.set_busy(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        self.status.setText("Готово")

    def _delete_rulate_account(self, account_id: int) -> None:
        # Удаляет только пустой account container; проекты не отвязываются и не мигрируют между аккаунтами.
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            return
        if self._active_login_account_id == aid and self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.warning(self, "Аккаунты", "Сначала завершите авторизацию этого аккаунта")
            return
        manual_kind = ManualChromeSessionRegistry.active_kind(aid)
        if manual_kind:
            QMessageBox.warning(self, "Аккаунты", f"Сначала закройте Chrome-профиль аккаунта ({manual_kind})")
            return
        project_count = len(self._project_store.list_project_ids(aid))
        if project_count > 0:
            QMessageBox.warning(
                self,
                "Удалить аккаунт",
                f"У аккаунта «{account.get('login')}» есть проекты: {project_count}.\n"
                "Аккаунт является владельцем этих проектов. Сначала удалите проекты.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Удалить аккаунт",
            f"Удалить локальный аккаунт «{account.get('login')}» и его Chrome-профиль?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self._ensure_safety_db_backup("pre_delete_account"):
            return
        profile_dir = get_shared_profile_dir(aid, login=str(account.get("login") or ""))
        cookies_path = get_requests_cookies_path(aid)
        try:
            if profile_dir.exists():
                shutil.rmtree(profile_dir)
            if cookies_path.exists():
                cookies_path.unlink()
            self._project_store.delete_account(aid)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Аккаунты", str(exc))
            return
        self._reload_accounts()
        self._reload_projects()
        self.status.setText("Аккаунт удалён")

    def _on_account_selected(self, account_id: int) -> None:
        # No SQLite or statistics recomputation on the Qt selection event.
        self._request_account_projects_load(int(account_id))
        # Statistics is an independent workspace with its own account chooser.
        # Its expensive summary should not reload on main-window account clicks.

