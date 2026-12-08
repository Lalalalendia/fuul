from __future__ import annotations

from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QMessageBox
from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.rulate.source_discovery import RulateSourceDiscoveryWorker
from full_cycle_app.sources.parsers.request import SourceParseRequest
from pathlib import Path

class SourceDiscoveryMainWindowActions:
    def _scan_rulate_account_sources(self, account_id: int, project_ids: list[int] | None = None) -> None:
        # Проходит выбранные проекты аккаунта и сохраняет Book[source_url] из свойств книги Rulate.
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Источники Rulate", "Rulate-аккаунт не найден")
            return
        if self._source_discovery_worker is not None and self._source_discovery_worker.isRunning():
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Источники Rulate", "Сначала завершите авторизацию аккаунта")
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            QMessageBox.information(self, "Источники Rulate", "Сначала завершите синхронизацию проектов аккаунта")
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self, "Источники Rulate", "Сначала завершите синхронизацию отдельного проекта")
            return
        if self._publisher_is_running():
            QMessageBox.information(self, "Источники Rulate", "Сначала завершите выкладку")
            return

        login = str(account.get("login") or "")
        self._active_source_discovery_account_id = aid
        worker = RulateSourceDiscoveryWorker(
            project_store=self._project_store,
            account_id=aid,
            project_ids=project_ids,
            headless=False,
            parent=self,
        )
        self._source_discovery_worker = worker
        worker.status.connect(self._on_source_discovery_status)
        worker.progress.connect(self._on_source_discovery_progress)
        worker.project_updated.connect(self._on_source_discovery_project_updated)
        worker.completed.connect(self._on_source_discovery_finished)
        worker.failed.connect(self._on_source_discovery_failed)
        worker.finished.connect(self._cleanup_source_discovery_worker)
        self.accounts_widget.set_busy(True)
        self.accounts_widget.set_source_discovery_running(True)
        self.status.setText(f"Rulate: сбор ссылок на оригиналы ({login})")
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._append_log(f"[SOURCE_DISCOVERY] start | account={aid} | login={login}")
        worker.start()

    def _scan_rulate_project_source(self, project_id: int) -> None:
        # Собирает поле «Ссылка на оригинал» из свойств одной текущей книги Rulate.
        pid = int(project_id or 0)
        project = self._project_store.get_project(pid)
        if not project:
            QMessageBox.warning(self._project_card or self, "Источник", "Проект не найден")
            return
        account_id = int(project.get("account_id") or 0)
        if account_id <= 0:
            QMessageBox.warning(self._project_card or self, "Источник", "У проекта нет привязанного Rulate-аккаунта")
            return
        self._scan_rulate_account_sources(account_id, project_ids=[pid])

    def _stop_rulate_source_discovery(self) -> None:
        worker = self._source_discovery_worker
        if worker is not None and worker.isRunning():
            worker.stop()
            self.status.setText("Rulate: останавливаю сбор ссылок на оригиналы…")
            self._append_log("[SOURCE_DISCOVERY] stop requested")

    def _on_source_discovery_status(self, message: str) -> None:
        text = str(message or "")
        if text:
            self.status.setText(text)
            self._append_log(text)

    def _on_source_discovery_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, int(value or 0))))

    def _on_source_discovery_project_updated(self, project_id: int) -> None:
        # Discovery сохраняется до появления project_sources/TOC, поэтому карточка и список
        # должны увидеть найденный URL сразу, а не после следующего ручного refresh.
        pid = int(project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == pid:
            self._refresh_project_card(pid)
        self._queue_project_row_refresh(pid)

    def _on_source_discovery_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        aid = int(data.get("account_id") or self._active_source_discovery_account_id or 0)
        if data.get("stopped"):
            self.status.setText("Сбор ссылок на оригиналы остановлен")
            self._append_log(f"[SOURCE_DISCOVERY] stopped | account={aid}")
            if self._full_sync_running and self._full_sync_current_stage() == "sources":
                self._full_sync_pause("Остановлено пользователем")
            return
        counts = dict(data.get("counts") or {})
        domains = dict(data.get("domains") or {})
        total = int(data.get("total") or 0)
        done = int(data.get("done") or 0)
        found = int(counts.get("found") or 0)
        empty = int(counts.get("empty_source") or 0)
        no_access = int(counts.get("no_access") or 0)
        errors = int(counts.get("error") or 0)
        self._append_log(
            f"[SOURCE_DISCOVERY] done | account={aid} | {done}/{total} | "
            f"found={found} | empty={empty} | no_access={no_access} | errors={errors}"
        )
        if domains:
            top = list(domains.items())[:12]
            self._append_log(
                "[SOURCE_DISCOVERY] domains | " + " | ".join(f"{domain}={count}" for domain, count in top)
            )
        self._reload_projects()
        card = self._project_card
        if card is not None and int(card.project_id or 0) > 0:
            self._refresh_project_card(card.project_id)
        self.status.setText(f"Источники Rulate: найдено {found}/{total}")
        if self._full_sync_running and self._full_sync_current_stage() == "sources":
            self._full_sync_stage_done(f"найдено {found}/{total}")

    def _on_source_discovery_failed(self, message: str) -> None:
        text = str(message or "Не удалось собрать ссылки на оригиналы")
        self.status.setText("Ошибка сбора ссылок на оригиналы")
        self._append_log(f"[SOURCE_DISCOVERY ERROR] {text}")
        if self._full_sync_running and self._full_sync_current_stage() == "sources":
            self._full_sync_pause(text)
            return
        QMessageBox.warning(self, "Источники Rulate", text)

    def _cleanup_source_discovery_worker(self) -> None:
        worker = self._source_discovery_worker
        if worker is not None:
            worker.deleteLater()
        self._source_discovery_worker = None
        self._active_source_discovery_account_id = None
        self.accounts_widget.set_source_discovery_running(False)
        self.accounts_widget.set_busy(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)

    def _scan_rulate_account_source_tocs(self, account_id: int) -> None:
        # Последовательно обновляет TOC всех найденных web-источников выбранного Rulate-аккаунта.
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Оглавления источников", "Rulate-аккаунт не найден")
            return
        if self._source_toc_batch_account_id > 0 or self._source_toc_batch_worker is not None or self._source_toc_batch_thread is not None:
            QMessageBox.information(self, "Оглавления источников", "Массовый сбор Source TOC ещё завершается")
            return
        if self._source_is_running():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите текущую Source-операцию")
            return
        if self._source_discovery_worker is not None and self._source_discovery_worker.isRunning():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите сбор ссылок на оригиналы")
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите авторизацию аккаунта")
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите синхронизацию проектов аккаунта")
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите синхронизацию отдельного проекта")
            return
        if self._publisher_is_running():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите выкладку")
            return
        if self._is_translation_running():
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите Gemini Translator")
            return
        if self._auto_running:
            QMessageBox.information(self, "Оглавления источников", "Сначала завершите авторежим")
            return

        queue = self._project_store.list_source_toc_candidates(aid)
        if not queue:
            QMessageBox.information(
                self,
                "Оглавления источников",
                "Для этого аккаунта нет найденных web-источников. Сначала запустите 🔗.",
            )
            return

        self._source_toc_batch_account_id = aid
        self._source_toc_batch_queue = [dict(row) for row in queue]
        self._source_toc_batch_total = len(self._source_toc_batch_queue)
        self._source_toc_batch_done = 0
        self._source_toc_batch_success = 0
        self._source_toc_batch_failed = 0
        self._source_toc_batch_skipped = 0
        self._source_toc_batch_stop_requested = False
        self.accounts_widget.set_busy(True)
        self.accounts_widget.set_source_toc_running(True)
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        login = str(account.get("login") or "")
        self.status.setText(f"Источники: сбор TOC ({login})")
        self._append_log(
            f"[SOURCE_TOC_BATCH] start | account={aid} | projects={self._source_toc_batch_total}"
        )
        self._start_source_toc_batch_worker()

    def _stop_rulate_account_source_tocs(self) -> None:
        # Запрашивает остановку текущего пакетного сбора source TOC.
        if self._source_toc_batch_account_id <= 0:
            return
        self._source_toc_batch_stop_requested = True
        self.status.setText("Источники: останавливаю сбор TOC…")
        self._append_log("[SOURCE_TOC_BATCH] stop requested")
        worker = self._source_toc_batch_worker
        if worker is not None:
            worker.stop()
        elif self._source_is_running() and self._active_source_mode == "bulk_catalog":
            self._source_controller.stop()
        else:
            self._finish_source_toc_batch(stopped=True)

    def _start_source_toc_batch_worker(self) -> None:
        # Готовит весь batch заранее и запускает один Chrome/CDP session на профиль вместо browser-per-book.
        if self._source_toc_batch_account_id <= 0:
            return
        if self._source_toc_batch_worker is not None or self._source_toc_batch_thread is not None:
            return
        if self._source_toc_batch_stop_requested:
            self._finish_source_toc_batch(stopped=True)
            return

        jobs: list[dict] = []
        for row_raw in list(self._source_toc_batch_queue):
            row = dict(row_raw)
            project_id = int(row.get("project_id") or 0)
            source_url = str(row.get("source_url") or "").strip()
            chrome_exe = str(row.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
            profile_dir = str(row.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
            try:
                request = SourceParseRequest(
                    source_url=source_url,
                    chrome_exe=chrome_exe,
                    profile_dir=profile_dir,
                    start_chapter_index=1,
                    end_chapter_index=1,
                ).validate()
                payload = request.scan_payload()
                jobs.append({
                    "project_id": project_id,
                    "source_url": request.canonical_book_url,
                    "book_url": request.canonical_book_url,
                    "domain": request.domain,
                    "url_template": str(payload.get("url_template") or ""),
                    "external_book_id": request.external_book_id,
                    "timeout_sec": request.timeout_sec,
                    "chrome_exe": request.chrome_exe,
                    "profile_dir": request.profile_dir,
                })
            except Exception as exc:
                self._source_toc_batch_done += 1
                self._source_toc_batch_failed += 1
                self._append_log(f"[SOURCE_TOC_BATCH] skip | project={project_id} | {exc}")

        self._source_toc_batch_queue = []
        if not jobs:
            self._finish_source_toc_batch(stopped=False)
            return

        thread = QThread(self)
        worker = SourceCatalogBatchWorker(self._source_db_path, jobs=jobs)
        worker.moveToThread(thread)
        self._source_toc_batch_thread = thread
        self._source_toc_batch_worker = worker
        thread.started.connect(worker.run_prepared)
        worker.log.connect(self._append_log)
        worker.progress.connect(self.progress.setValue)
        worker.project_finished.connect(self._on_source_toc_batch_project_finished)
        worker.project_failed.connect(self._on_source_toc_batch_project_failed)
        worker.finished.connect(self._on_source_toc_batch_worker_finished)
        worker.failed.connect(self._on_source_toc_batch_worker_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._cleanup_source_toc_batch_worker)
        self._append_log(
            f"[SOURCE_TOC_BATCH] persistent Chrome | jobs={len(jobs)} | "
            f"profiles={len({(j['chrome_exe'], j['profile_dir']) for j in jobs})}"
        )
        thread.start()

    def _on_source_toc_batch_project_finished(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or 0)
        try:
            self._project_store.add_or_update_source(
                project_id=project_id,
                source_book_id=int(data.get("book_id") or 0),
                source_url=str(data.get("source_url") or data.get("book_url") or ""),
                domain=str(data.get("domain") or ""),
                external_book_id=str(data.get("external_book_id") or ""),
                toc_count=int(data.get("toc_count") or 0),
                chrome_exe=str(data.get("chrome_exe") or ""),
                profile_dir=str(data.get("profile_dir") or ""),
            )
            self._project_store.set_state(project_id, stage="source", status="toc_ready", last_error="")
            self._source_toc_batch_success += 1
            self._append_log(
                f"[SOURCE_TOC_BATCH] OK | project={project_id} | toc={int(data.get('toc_count') or 0)}"
            )
        except Exception as exc:
            self._source_toc_batch_failed += 1
            self._append_log(f"[SOURCE_TOC_BATCH] STORE ERROR | project={project_id} | {exc}")
        finally:
            self._source_toc_batch_done += 1
            self._queue_project_row_refresh(project_id)
            card = self._project_card
            if card is not None and card.project_id == project_id:
                self._refresh_project_card(project_id)

    def _on_source_toc_batch_project_failed(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or 0)
        error = str(data.get("error") or "Не удалось собрать Source TOC")
        reason = str(data.get("failure_reason") or data.get("error_code") or "").strip()
        display_error = f"[{reason}] {error}" if reason and reason not in error.lower() else error
        self._source_toc_batch_done += 1
        if bool(data.get("domain_skipped")):
            self._source_toc_batch_skipped += 1
            self._append_log(f"[SOURCE_TOC_BATCH] SKIP | project={project_id} | {display_error}")
            return
        self._source_toc_batch_failed += 1
        if project_id > 0 and not self._source_toc_batch_stop_requested:
            status = "blocked" if bool(data.get("blocked")) else "failed"
            self._project_store.set_state(project_id, stage="source", status=status, last_error=display_error)
        self._append_log(f"[SOURCE_TOC_BATCH] ERROR | project={project_id} | {display_error}")

    def _on_source_toc_batch_worker_finished(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        stopped = bool(data.get("stopped")) or self._source_toc_batch_stop_requested
        self._finish_source_toc_batch(stopped=stopped)

    def _on_source_toc_batch_worker_failed(self, message: str) -> None:
        text = str(message or "Ошибка batch Source TOC")
        self._append_log(f"[SOURCE_TOC_BATCH FATAL] {text}")
        if self._full_sync_running and self._full_sync_current_stage() == "source_toc":
            self._full_sync_pause(text)
        else:
            self.status.setText("Ошибка массового сбора Source TOC")
            QMessageBox.warning(self, "Оглавления источников", text)
        self._source_toc_batch_account_id = 0
        self.accounts_widget.set_source_toc_running(False)
        self.accounts_widget.set_busy(False)

    def _cleanup_source_toc_batch_worker(self) -> None:
        self._source_toc_batch_worker = None
        self._source_toc_batch_thread = None

    def _source_toc_batch_next(self) -> None:
        # Compatibility alias for older queued callbacks/full-sync snapshots.
        self._start_source_toc_batch_worker()

    def _finish_source_toc_batch(self, *, stopped: bool) -> None:
        aid = int(self._source_toc_batch_account_id or 0)
        total = int(self._source_toc_batch_total or 0)
        done = int(self._source_toc_batch_done or 0)
        success = int(self._source_toc_batch_success or 0)
        failed = int(self._source_toc_batch_failed or 0)
        skipped = int(self._source_toc_batch_skipped or 0)
        self._append_log(
            f"[SOURCE_TOC_BATCH] {'stopped' if stopped else 'done'} | account={aid} | "
            f"done={done}/{total} | ok={success} | failed={failed} | skipped={skipped}"
        )
        self.status.setText(
            ("Сбор TOC источников остановлен" if stopped else "TOC источников собраны")
            + f": {success} успешно, {failed} ошибок, {skipped} пропущено"
        )
        self._source_toc_batch_account_id = 0
        self._source_toc_batch_queue = []
        self._source_toc_batch_total = 0
        self._source_toc_batch_done = 0
        self._source_toc_batch_success = 0
        self._source_toc_batch_failed = 0
        self._source_toc_batch_skipped = 0
        self._source_toc_batch_stop_requested = False
        self.accounts_widget.set_source_toc_running(False)
        in_full_sync = self._full_sync_running and self._full_sync_current_stage() == "source_toc"
        self.accounts_widget.set_busy(bool(in_full_sync))
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(bool(in_full_sync))
        self._reload_projects()
        if in_full_sync:
            if stopped:
                self._full_sync_pause("Остановлено пользователем")
            else:
                self._full_sync_stage_done(
                    f"Source TOC: {success} успешно, {failed} ошибок, {skipped} пропущено"
                )

