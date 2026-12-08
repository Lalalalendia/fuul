from __future__ import annotations

from PyQt6.QtCore import QThread, QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox
from datetime import date
from full_cycle_app.accounts.ui.full_sync import AccountFullSyncSetupDialog
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.rulate.account_books import RulateAccountBooksWorker
from full_cycle_app.rulate.account_sync import RulateAccountProjectsSyncWorker
from full_cycle_app.rulate.source_discovery import RulateSourceDiscoveryWorker

class FullSyncMainWindowActions:
    def _full_sync_current_stage(self) -> str:
        if 0 <= int(self._full_sync_stage_index) < len(self._full_sync_stages):
            return str(self._full_sync_stages[int(self._full_sync_stage_index)])
        return ""

    def _full_sync_log(self, message: str, *, stage: str | None = None, level: str = "info") -> None:
        text = str(message or "")
        current = str(stage if stage is not None else self._full_sync_current_stage())
        self._append_log(f"[FULL_SYNC] {current or '-'} | {text}")
        if self._full_sync_run_id > 0:
            self._project_store.log_account_full_sync_event(
                self._full_sync_run_id, stage=current, message=text, level=level
            )

    def _full_sync_project_ids(self) -> list[int]:
        lifecycles = {str(value) for value in self._full_sync_options.get("lifecycles", [])}
        rows = self._project_store.list_projects(self._full_sync_account_id)
        return [
            int(row.get("id") or 0)
            for row in rows
            if int(row.get("id") or 0) > 0
            and str(row.get("lifecycle_status") or "active") in lifecycles
        ]

    def _open_account_full_sync(self, account_id: int) -> None:
        if self._full_sync_running:
            return
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Полная синхронизация", "Rulate-аккаунт не найден")
            return
        pending = self._project_store.get_pending_account_full_sync_run(aid)
        if pending:
            answer = QMessageBox.question(
                self,
                "Полная синхронизация",
                f"Для {account.get('login') or ''} уже есть незавершённый запуск. Продолжить его?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._resume_account_full_sync(pending)
                return
        dialog = AccountFullSyncSetupDialog(account=account, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = dialog.options()
        run_id = self._project_store.create_account_full_sync_run(aid, options)
        self._start_account_full_sync(run_id=run_id, account_id=aid, options=options, stage_index=0)

    def _offer_account_full_sync_resume(self) -> None:
        if self._full_sync_running or self._auto_running:
            return
        pending = self._project_store.get_pending_account_full_sync_run()
        if not pending:
            return
        account = self._project_store.get_account(int(pending.get("account_id") or 0)) or {}
        answer = QMessageBox.question(
            self,
            "Незавершённая синхронизация",
            f"Найден незавершённый запуск аккаунта {account.get('login') or pending.get('account_id')}.\n"
            f"Этап: {pending.get('current_stage') or 'подготовка'}. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._resume_account_full_sync(pending)
        else:
            self._project_store.update_account_full_sync_run(
                int(pending.get("id") or 0), status="cancelled", finished=True
            )

    def _resume_account_full_sync(self, run: dict) -> None:
        options = dict(run.get("options") or {})
        stages = [str(value) for value in options.get("stages", []) if str(value)]
        index = max(0, int(run.get("stage_index") or 0))
        if str(run.get("current_stage") or "") in stages:
            index = stages.index(str(run.get("current_stage")))
        self._start_account_full_sync(
            run_id=int(run.get("id") or 0),
            account_id=int(run.get("account_id") or 0),
            options=options,
            stage_index=index,
        )

    def _set_full_sync_activity(self, active: bool) -> None:
        # Регистрирует весь full-sync как тяжёлую Chrome-активность без двойного increment/decrement.
        if active and not self._full_sync_activity_registered:
            activity_registry.start("chrome")
            self._full_sync_activity_registered = True
        elif not active and self._full_sync_activity_registered:
            activity_registry.stop("chrome")
            self._full_sync_activity_registered = False

    def _start_account_full_sync(self, *, run_id: int, account_id: int, options: dict, stage_index: int) -> None:
        # Восстанавливает full-sync state и помечает browser pipeline активным для idle jobs.
        self._full_sync_run_id = int(run_id or 0)
        self._full_sync_account_id = int(account_id or 0)
        self._full_sync_options = dict(options or {})
        self._full_sync_stages = [str(value) for value in self._full_sync_options.get("stages", []) if str(value)]
        self._full_sync_stage_index = max(0, int(stage_index or 0))
        self._full_sync_running = True
        self._full_sync_stop_requested = False
        self._set_full_sync_activity(True)
        self.accounts_widget.set_full_sync_running(True)
        self.accounts_widget.set_busy(True)
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._project_store.update_account_full_sync_run(
            self._full_sync_run_id, status="running", last_error=""
        )
        self._full_sync_log("запуск/продолжение пайплайна", stage="pipeline")
        QTimer.singleShot(0, self._full_sync_continue)

    def _stop_account_full_sync(self) -> None:
        if not self._full_sync_running:
            return
        self._full_sync_stop_requested = True
        stage = self._full_sync_current_stage()
        self._full_sync_log("запрошена остановка", stage=stage, level="warn")
        self.status.setText("Полная синхронизация: останавливаю текущий этап…")
        if stage == "books" and self._full_sync_books_worker is not None:
            self._full_sync_books_worker.stop()
        elif stage == "rulate" and self._account_sync_worker is not None:
            self._account_sync_worker.stop()
        elif stage == "sources" and self._source_discovery_worker is not None:
            self._source_discovery_worker.stop()
        elif stage == "source_toc":
            self._stop_rulate_account_source_tocs()
        elif stage == "stats" and self._full_sync_stats_worker is not None:
            self._full_sync_stats_worker.stop()
        else:
            self._full_sync_pause("Остановлено пользователем")

    def _full_sync_pause(self, error: str) -> None:
        # Сохраняет pause checkpoint и освобождает full-sync activity marker.
        if self._full_sync_run_id > 0:
            self._project_store.update_account_full_sync_run(
                self._full_sync_run_id,
                status="paused",
                current_stage=self._full_sync_current_stage(),
                stage_index=self._full_sync_stage_index,
                last_error=str(error or ""),
            )
        self._full_sync_log(str(error or "Пауза"), level="warn")
        self._full_sync_running = False
        self._full_sync_stop_requested = False
        self._set_full_sync_activity(False)
        self.accounts_widget.set_full_sync_running(False)
        self.accounts_widget.set_busy(False)
        self.progress.setVisible(False)
        self.status.setText(f"Полная синхронизация приостановлена: {error}")

    def _full_sync_stage_done(self, summary: str = "") -> None:
        stage = self._full_sync_current_stage()
        if summary:
            self._full_sync_log(summary, stage=stage)
        self._full_sync_stage_index += 1
        if self._full_sync_run_id > 0:
            self._project_store.update_account_full_sync_run(
                self._full_sync_run_id,
                status="running",
                current_stage="",
                stage_index=self._full_sync_stage_index,
                last_error="",
            )
        if self._full_sync_stop_requested:
            self._full_sync_pause("Остановлено пользователем")
            return
        QTimer.singleShot(0, self._full_sync_continue)

    def _full_sync_continue(self) -> None:
        # Продолжает durable full-sync с текущего сохранённого этапа.
        if not self._full_sync_running:
            return
        if self._full_sync_stop_requested:
            self._full_sync_pause("Остановлено пользователем")
            return
        if self._full_sync_stage_index >= len(self._full_sync_stages):
            rid = self._full_sync_run_id
            self._full_sync_log("пайплайн завершён", stage="pipeline")
            if rid > 0:
                self._project_store.update_account_full_sync_run(
                    rid, status="completed", current_stage="", stage_index=len(self._full_sync_stages), finished=True
                )
            self._full_sync_running = False
            self._set_full_sync_activity(False)
            self.accounts_widget.set_full_sync_running(False)
            self.accounts_widget.set_busy(False)
            self.progress.setVisible(False)
            self._reload_accounts(); self._reload_projects()
            self.status.setText("Полная синхронизация завершена")
            return
        stage = self._full_sync_current_stage()
        self._project_store.update_account_full_sync_run(
            self._full_sync_run_id, status="running", current_stage=stage, stage_index=self._full_sync_stage_index
        )
        self._full_sync_log("старт этапа", stage=stage)
        self.progress.setValue(0)
        self.status.setText(f"Полная синхронизация: {stage}")
        self._full_sync_start_stage(stage)

    def _full_sync_start_stage(self, stage: str) -> None:
        # Запускает один этап полного sync-пайплайна без пересоздания остальных стадий.
        force = bool(self._full_sync_options.get("force"))
        project_ids = self._full_sync_project_ids()
        if stage == "books":
            account = self._project_store.get_account(self._full_sync_account_id)
            if not account:
                self._full_sync_pause("Rulate-аккаунт не найден")
                return
            worker = RulateAccountBooksWorker(account=account, headless=False, parent=self)
            self._full_sync_books_worker = worker
            worker.status.connect(lambda m: self._full_sync_log(str(m), stage="books"))
            worker.progress.connect(self.progress.setValue)
            worker.completed.connect(self._on_full_sync_books_done)
            worker.failed.connect(lambda e: self._full_sync_pause(str(e)))
            worker.finished.connect(lambda: setattr(self, "_full_sync_books_worker", None))
            worker.start()
            return
        if stage == "rulate":
            if not project_ids:
                self._full_sync_stage_done("нет выбранных проектов")
                return
            worker = RulateAccountProjectsSyncWorker(
                project_store=self._project_store,
                account_id=self._full_sync_account_id,
                project_ids=project_ids,
                headless=False,
                parent=self,
            )
            self._account_sync_worker = worker
            self._active_account_sync_id = self._full_sync_account_id
            worker.status.connect(self._on_account_sync_status)
            worker.progress.connect(self._on_account_sync_progress)
            worker.completed.connect(self._on_account_sync_finished)
            worker.failed.connect(self._on_account_sync_failed)
            worker.finished.connect(self._cleanup_account_sync_worker)
            worker.start()
            return
        if stage == "sources":
            rows = self._project_store.list_projects(self._full_sync_account_id)
            allowed = set(project_ids)
            if not force:
                ids = [int(row.get("id") or 0) for row in rows if int(row.get("id") or 0) in allowed and not str(row.get("source_url_display") or "").strip()]
            else:
                ids = list(allowed)
            if not ids:
                self._full_sync_stage_done("все выбранные проекты уже имеют источник")
                return
            worker = RulateSourceDiscoveryWorker(
                project_store=self._project_store,
                account_id=self._full_sync_account_id,
                project_ids=ids,
                headless=False,
                parent=self,
            )
            self._source_discovery_worker = worker
            self._active_source_discovery_account_id = self._full_sync_account_id
            worker.status.connect(self._on_source_discovery_status)
            worker.progress.connect(self._on_source_discovery_progress)
            worker.project_updated.connect(self._on_source_discovery_project_updated)
            worker.completed.connect(self._on_source_discovery_finished)
            worker.failed.connect(self._on_source_discovery_failed)
            worker.finished.connect(self._cleanup_source_discovery_worker)
            worker.start()
            return
        if stage == "source_toc":
            queue = self._project_store.list_source_toc_candidates(self._full_sync_account_id)
            allowed = set(project_ids)
            lifecycle = {int(row.get("id") or 0): str(row.get("lifecycle_status") or "active") for row in self._project_store.list_projects(self._full_sync_account_id)}
            queue = [row for row in queue if int(row.get("project_id") or 0) in allowed]
            if not force:
                queue = [row for row in queue if int(row.get("toc_count") or 0) <= 0 or lifecycle.get(int(row.get("project_id") or 0)) == "active"]
            if not queue:
                self._full_sync_stage_done("нет Source TOC, требующих обновления")
                return
            self._source_toc_batch_account_id = self._full_sync_account_id
            self._source_toc_batch_queue = [dict(row) for row in queue]
            self._source_toc_batch_total = len(queue)
            self._source_toc_batch_done = self._source_toc_batch_success = self._source_toc_batch_failed = 0
            self._source_toc_batch_skipped = 0
            self._source_toc_batch_stop_requested = False
            self.accounts_widget.set_source_toc_running(True)
            self._start_source_toc_batch_worker()
            return
        if stage == "stats":
            ids = list(project_ids)
            if not force and ids:
                plan = self._project_store.get_rulate_stats_sync_plan(self._full_sync_account_id, ids)
                today = date.today().isoformat()
                ids = [
                    int(row.get("id") or 0)
                    for row in plan
                    if str(row.get("last_stat_date") or "") != today
                    or not str(row.get("team_last_synced_at") or "").startswith(today)
                ]
            if not ids:
                self._full_sync_stage_done("статистика уже актуальна")
                return
            thread = QThread(self)
            from full_cycle_app.rulate.statistics import RulateStatsSyncWorker

            worker = RulateStatsSyncWorker(
                project_store=self._project_store,
                account_id=self._full_sync_account_id,
                project_ids=ids,
                force_full_history=force,
                headless=False,
            )
            self._full_sync_stats_thread = thread; self._full_sync_stats_worker = worker
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.log.connect(lambda m: self._full_sync_log(str(m), stage="stats"))
            worker.progress.connect(self.progress.setValue)
            worker.finished.connect(self._on_full_sync_stats_done)
            worker.failed.connect(self._on_full_sync_stats_failed)
            worker.finished.connect(thread.quit); worker.failed.connect(thread.quit)
            thread.finished.connect(worker.deleteLater); thread.finished.connect(thread.deleteLater)
            thread.finished.connect(self._cleanup_full_sync_stats)
            thread.start()
            return
        self._full_sync_stage_done(f"неизвестный этап {stage} пропущен")

    def _on_full_sync_books_done(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        books = list(data.get("books") or [])
        try:
            if int(data.get("account_id") or 0) != int(self._full_sync_account_id or 0):
                raise ValueError("Получен список книг другого Rulate-аккаунта")
            result = self._project_store.import_account_books(self._full_sync_account_id, books)
            created = len(result.get("created_ids") or [])
            # The account's book list is for discovery/import only. Projects
            # are never archived merely for not appearing under this login.
            self._reload_accounts(); self._reload_projects()
            self._full_sync_stage_done(
                f"книг найдено {len(books)}, новых проектов {created}; "
                "автоархив по списку аккаунта отключён"
            )
        except Exception as exc:
            self._full_sync_pause(str(exc))

    def _on_full_sync_stats_done(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        if data.get("stopped"):
            self._full_sync_pause("Остановлено пользователем")
            return
        self._reload_projects()
        if self._statistics_window is not None and self._statistics_window.isVisible():
            self._statistics_window.reload_summaries()
        if self._bookmark_statistics_window is not None and self._bookmark_statistics_window.isVisible():
            self._bookmark_statistics_window.reload(force_refresh=True)
        if self._ad_effectiveness_window is not None and self._ad_effectiveness_window.isVisible():
            self._ad_effectiveness_window.reload(force_refresh=True)
        self._full_sync_stage_done(
            f"статистика: обновлено {int(data.get('updated') or 0)}, ошибок {int(data.get('errors') or 0)}; "
            f"состав книг: {int(data.get('members_updated') or 0)}, ошибок {int(data.get('member_errors') or 0)}"
        )

    def _on_full_sync_stats_failed(self, message: str) -> None:
        self._full_sync_pause(str(message or "Ошибка статистики"))

    def _cleanup_full_sync_stats(self) -> None:
        self._full_sync_stats_worker = None
        self._full_sync_stats_thread = None

