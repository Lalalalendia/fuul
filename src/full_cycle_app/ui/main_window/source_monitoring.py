from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QThread, QTimer

from full_cycle_app.common.activity import activity_registry
from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.monitoring import (
    PREF_BATCH_SIZE,
    PREF_ENABLED,
    PREF_INTERVAL_HOURS,
    detected_new_chapter_count,
    failure_next_check_at,
    is_append_only_toc,
    success_next_check_at,
    toc_entries_for_storage,
    toc_snapshot,
    utc_iso,
    utc_now,
)
from full_cycle_app.sources.parsers.batch_catalog_worker import SourceCatalogBatchWorker
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.ui.preferences import ui_preferences


class SourceMonitoringMainWindowActions:
    def _source_monitor_is_running(self) -> bool:
        thread = getattr(self, "_source_monitor_thread", None)
        return bool(thread is not None and thread.isRunning())

    def _source_monitor_tick(self) -> None:
        # QTimer only wakes the scheduler. SQLite next_check_at remains the durable scheduling authority.
        if not ui_preferences.get_bool(PREF_ENABLED, True):
            return
        if self._source_monitor_is_running():
            return
        if self._source_is_running():
            return
        if self._source_toc_batch_worker is not None or self._source_toc_batch_thread is not None:
            return
        if self._full_sync_running or self._auto_running:
            return
        if self._publisher_is_running() or self._is_translation_running():
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            return
        if self._source_discovery_worker is not None and self._source_discovery_worker.isRunning():
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            return
        if self._chapter_ads_controller.is_running() or self._chapter_maintenance_controller.is_running():
            return
        if activity_registry.is_busy("backup", "project_delete", "qc", "statistics", "chrome"):
            return

        batch_size = max(1, min(10, ui_preferences.get_int(PREF_BATCH_SIZE, 3)))
        due = self._project_store.list_due_source_checks(now_utc=utc_iso(), limit=batch_size)
        if not due:
            return
        self._start_source_monitor_batch(due)

    def _start_source_monitor_batch(self, rows: list[dict]) -> None:
        if self._source_monitor_is_running() or not rows:
            return

        jobs: list[dict] = []
        self._source_monitor_meta = {}
        source_db = ChineseProjectsDatabase(self._source_db_path)
        try:
            for raw in rows:
                row = dict(raw)
                source_id = int(row.get("id") or 0)
                project_id = int(row.get("project_id") or 0)
                source_book_id = int(row.get("source_book_id") or 0)
                source_url = str(row.get("source_url") or "").strip()
                if source_id <= 0 or project_id <= 0 or source_book_id <= 0 or not source_url:
                    continue
                try:
                    chrome_exe = str(row.get("chrome_exe") or "").strip() or str(detect_chrome_exe() or "").strip()
                    profile_dir = str(row.get("profile_dir") or "").strip() or str(Path.cwd() / "data" / "china_scan_profile")
                    request = SourceParseRequest(
                        source_url=source_url,
                        chrome_exe=chrome_exe,
                        profile_dir=profile_dir,
                        start_chapter_index=1,
                        end_chapter_index=1,
                    ).validate()
                    payload = request.scan_payload()
                    before_entries = source_db.get_book_toc_entries(source_book_id)
                    self._source_monitor_meta[source_id] = {
                        "row": row,
                        "before": toc_snapshot(before_entries),
                        "before_entries": [dict(item) for item in before_entries],
                        "toc_source_url": str(before_entries[0].get("source_url") or "").strip() if before_entries else "",
                        "toc_source_urls": tuple(sorted({
                            str(item.get("source_url") or "").strip()
                            for item in before_entries
                            if str(item.get("source_url") or "").strip()
                        })),
                    }
                    jobs.append({
                        "project_id": project_id,
                        "project_source_id": source_id,
                        "source_book_id": source_book_id,
                        "probe_only": True,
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
                    self._source_monitor_mark_prepare_failure(row, str(exc))
        finally:
            source_db.close()

        if not jobs:
            self._source_monitor_meta = {}
            return

        thread = QThread(self)
        worker = SourceCatalogBatchWorker(self._source_db_path, jobs=jobs)
        worker.moveToThread(thread)
        self._source_monitor_thread = thread
        self._source_monitor_worker = worker
        self._source_monitor_result = {}
        activity_registry.set_active("source", True)

        thread.started.connect(worker.run_prepared)
        worker.log.connect(self._on_source_monitor_log)
        worker.project_finished.connect(self._on_source_monitor_project_finished)
        worker.project_failed.connect(self._on_source_monitor_project_failed)
        worker.finished.connect(self._on_source_monitor_finished)
        worker.failed.connect(self._on_source_monitor_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._cleanup_source_monitor_worker)
        thread.finished.connect(thread.deleteLater)
        self._append_log(f"[SOURCE_MONITOR] start | due={len(jobs)} | toc-only | batch={len(jobs)}")
        thread.start()

    def _source_monitor_mark_prepare_failure(self, row: dict, error: str) -> None:
        source_id = int(row.get("id") or 0)
        failures = max(1, int(row.get("consecutive_errors") or 0) + 1)
        checked = utc_now()
        self._project_store.mark_source_check_failure(
            project_source_id=source_id,
            error=error,
            checked_at=utc_iso(checked),
            next_check_at=failure_next_check_at(failures, now=checked),
            consecutive_errors=failures,
        )
        self._append_log(
            f"[SOURCE_MONITOR] prepare error | source={source_id} | retry_backoff={failures} | {error}"
        )

    def _on_source_monitor_log(self, text: str) -> None:
        message = str(text or "").strip()
        if message:
            self._append_log(f"[SOURCE_MONITOR] {message}")

    def _on_source_monitor_project_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        source_id = int(data.get("project_source_id") or 0)
        project_id = int(data.get("project_id") or 0)
        meta = dict(self._source_monitor_meta.get(source_id) or {})
        row = dict(meta.get("row") or {})
        before = meta.get("before")
        if source_id <= 0 or before is None:
            self._append_log(f"[SOURCE_MONITOR] orphan result | project={project_id} | source={source_id}")
            return
        try:
            if not bool(data.get("probe_only")):
                raise RuntimeError("background monitor expected a probe-only TOC result")
            source_book_id = int(row.get("source_book_id") or 0)
            result_book_id = int(data.get("book_id") or 0)
            if source_book_id <= 0 or result_book_id != source_book_id:
                raise RuntimeError(
                    f"TOC probe returned unexpected source_book_id: expected={source_book_id}, got={result_book_id}"
                )
            current_source = self._project_store.get_project_source(source_id)
            current_project = self._project_store.get_project(project_id) if project_id > 0 else None
            if current_source is None or not int(current_source.get("auto_check", 1) or 0):
                self._append_log(
                    f"[SOURCE_MONITOR] skip result | project={project_id} | source={source_id} | auto_check=off"
                )
                return
            if current_project is None or str(current_project.get("lifecycle_status") or "active").strip().lower() != "active":
                self._append_log(
                    f"[SOURCE_MONITOR] skip result | project={project_id} | source={source_id} | project not active"
                )
                return
            if int(current_source.get("source_book_id") or 0) != source_book_id:
                raise RuntimeError("Источник изменился во время фоновой проверки; результат отброшен")

            raw_entries = [dict(item) for item in (data.get("toc_entries") or []) if isinstance(item, dict)]
            proposed_entries = toc_entries_for_storage(raw_entries)
            after_probe = toc_snapshot(proposed_entries)
            if not proposed_entries or after_probe.count <= 0:
                raise RuntimeError("Source TOC probe returned no usable chapter URLs")

            previous_toc = int(row.get("toc_count") or 0)
            if before.count == 0 and previous_toc > 0:
                raise RuntimeError(
                    "Локальный TOC отсутствует при ненулевом счетчике; фоновое обновление не применено. "
                    "Нужна ручная проверка источника."
                )
            if not is_append_only_toc(before, after_probe):
                raise RuntimeError(
                    "Структура TOC изменилась не append-only; фоновое обновление не применено. "
                    "Нужна ручная проверка источника."
                )

            toc_source_urls = tuple(meta.get("toc_source_urls") or ())
            if len(toc_source_urls) > 1:
                raise RuntimeError(
                    "У локального TOC несколько source_url; фоновое обновление не применено. "
                    "Нужна ручная проверка источника."
                )
            toc_source_url = (
                str(meta.get("toc_source_url") or "").strip()
                or str(data.get("toc_source_url") or "").strip()
                or str(row.get("source_url") or "").strip()
            )

            old_storage_entries = toc_entries_for_storage(list(meta.get("before_entries") or []))
            appended_entries = proposed_entries[before.count :]
            merged_entries = toc_entries_for_storage(old_storage_entries + appended_entries)
            merged_snapshot = toc_snapshot(merged_entries)
            if merged_snapshot.ordered_identities != after_probe.ordered_identities:
                raise RuntimeError(
                    "Новые строки TOC конфликтуют с локальными правилами дедупликации; "
                    "фоновое обновление не применено."
                )

            new_count = detected_new_chapter_count(
                before,
                merged_snapshot,
                previous_toc_count=previous_toc,
                current_toc_count=merged_snapshot.count,
            )
            current_toc = before.count
            after = before

            # Probe first, persist second. Existing titles/order stay untouched; only the
            # proven append-only suffix from the remote TOC is admitted automatically.
            if new_count > 0:
                source_db = ChineseProjectsDatabase(self._source_db_path)
                try:
                    current_entries = source_db.get_book_toc_entries(source_book_id)
                    current_snapshot = toc_snapshot(current_entries)
                    if current_snapshot.ordered_identities != before.ordered_identities:
                        raise RuntimeError(
                            "Локальный TOC изменился во время фоновой проверки; результат отброшен без записи"
                        )
                    source_db.replace_book_toc_entries(
                        book_id=source_book_id,
                        source_url=toc_source_url,
                        entries=merged_entries,
                    )
                    persisted_entries = source_db.get_book_toc_entries(source_book_id)
                    after = toc_snapshot(persisted_entries)
                    if after.ordered_identities != merged_snapshot.ordered_identities:
                        source_db.replace_book_toc_entries(
                            book_id=source_book_id,
                            source_url=toc_source_url,
                            entries=old_storage_entries,
                        )
                        raise RuntimeError("TOC persistence did not preserve the verified append-only sequence")
                    source_db.update_book_chapter_count_if_greater(source_book_id, after.count)
                finally:
                    source_db.close()
                current_toc = after.count
            else:
                current_toc = before.count if before.count else merged_snapshot.count
                after = before if before.count else merged_snapshot

            checked = utc_now()
            interval_hours = max(1, ui_preferences.get_int(PREF_INTERVAL_HOURS, 6))
            next_check = success_next_check_at(source_id, interval_hours, now=checked)
            self._project_store.mark_source_check_success(
                project_source_id=source_id,
                source_book_id=source_book_id,
                toc_count=current_toc,
                toc_hash=after.digest,
                new_chapters=new_count,
                checked_at=utc_iso(checked),
                next_check_at=next_check,
            )
            if new_count > 0:
                self._append_log(
                    f"[SOURCE_MONITOR] NEW | project={project_id} | source={source_id} | "
                    f"+{new_count} | toc={before.count}->{current_toc}"
                )
                self.status.setText(f"Найдены новые главы: проект {project_id} (+{new_count})")
            else:
                self._append_log(
                    f"[SOURCE_MONITOR] OK | project={project_id} | source={source_id} | toc={current_toc} | new=0"
                )
            if project_id > 0:
                self._queue_project_row_refresh(project_id)
                card = self._project_card
                if card is not None and card.project_id == project_id:
                    self._refresh_project_card(project_id)
        except Exception as exc:
            self._on_source_monitor_project_failed({
                "project_id": project_id,
                "project_source_id": source_id,
                "error": f"store monitor result: {exc}",
            })

    def _on_source_monitor_project_failed(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        source_id = int(data.get("project_source_id") or 0)
        project_id = int(data.get("project_id") or 0)
        meta = dict(self._source_monitor_meta.get(source_id) or {})
        row = dict(meta.get("row") or {})
        failures = max(1, int(row.get("consecutive_errors") or 0) + 1)
        checked = utc_now()
        error = str(data.get("error") or "Source TOC check failed")
        reason = str(data.get("failure_reason") or data.get("error_code") or "").strip()
        display_error = f"[{reason}] {error}" if reason and reason not in error.lower() else error
        self._project_store.mark_source_check_failure(
            project_source_id=source_id,
            error=display_error,
            checked_at=utc_iso(checked),
            next_check_at=failure_next_check_at(failures, now=checked),
            consecutive_errors=failures,
        )
        self._append_log(
            f"[SOURCE_MONITOR] ERROR | project={project_id} | source={source_id} | "
            f"attempt={failures} | {display_error}"
        )

    def _on_source_monitor_finished(self, payload: object) -> None:
        self._source_monitor_result = dict(payload) if isinstance(payload, dict) else {"result": payload}

    def _on_source_monitor_failed(self, message: str) -> None:
        self._source_monitor_result = {"ok": False, "error": str(message or "Source monitor failed")}
        self._append_log(f"[SOURCE_MONITOR] worker failed | {str(message or '').strip()}")

    def _cleanup_source_monitor_worker(self) -> None:
        result = dict(getattr(self, "_source_monitor_result", {}) or {})
        self._source_monitor_worker = None
        self._source_monitor_thread = None
        self._source_monitor_meta = {}
        self._source_monitor_result = {}
        activity_registry.set_active("source", False)
        if result:
            self._append_log(
                f"[SOURCE_MONITOR] done | stopped={bool(result.get('stopped'))} | "
                f"ok={result.get('found_count', 0)} | errors={result.get('error_count', 0)}"
            )

    def _stop_source_monitor(self, timeout_ms: int = 8_000) -> None:
        worker = getattr(self, "_source_monitor_worker", None)
        if worker is not None:
            try:
                worker.stop()
            except Exception:
                pass
        thread = getattr(self, "_source_monitor_thread", None)
        if thread is not None and thread.isRunning():
            if not thread.wait(max(500, int(timeout_ms or 8_000))):
                thread.requestInterruption()
                thread.quit()
                if not thread.wait(1_500):
                    thread.terminate()
                    thread.wait(2_000)
        activity_registry.set_active("source", False)

    def _set_source_auto_check(self, project_source_id: int, enabled: bool) -> None:
        try:
            self._project_store.set_source_auto_check(int(project_source_id or 0), bool(enabled))
            source_id = int(project_source_id or 0)
            self._append_log(
                f"[SOURCE_MONITOR] source={source_id} | auto_check={'on' if enabled else 'off'}"
            )
            QTimer.singleShot(0, self._source_monitor_tick)
        except Exception as exc:
            self._append_log(f"[SOURCE_MONITOR] auto-check toggle failed | {exc}")


__all__ = ["SourceMonitoringMainWindowActions"]
