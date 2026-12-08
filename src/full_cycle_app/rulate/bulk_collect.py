"""Bulk Rulate collector: all visible TOCs first, then all headless chapter texts.

Both passes use the single-book snapshot/text engines and account-specific Chrome
profiles. Every successful chapter is durable in SQLite. Each phase performs no
more than one bounded retry pass, and nothing is fetched from a prior phase after
its browser is closed.
"""
from __future__ import annotations

import time  # Older orchestration probes monkeypatch this module's sleep clock.
from contextlib import contextmanager
from pathlib import Path

from PyQt6.QtCore import QThread, Qt, pyqtSignal

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.rulate.chapter_sync import RulateChapterSyncWorker
from full_cycle_app.rulate.rate_control import RulateAdaptivePacer, RulateRateLimited


class RulateBulkBrowserSession:
    """Reuse one Chrome tab per account and *browser visibility*.

    A visible TOC context must be closed before a headless text context can
    acquire the same Chrome profile. Both contexts share the account's saved
    authentication but never run concurrently. A failed navigation does not
    discard an otherwise usable context.
    """

    def __init__(self):
        self._key: tuple[int, Path, bool] | None = None
        self._manager = None
        self._pair = None

    def close(self) -> None:
        manager = self._manager
        self._manager = None
        self._pair = None
        self._key = None
        if manager is not None:
            manager.__exit__(None, None, None)

    def _is_closed(self) -> bool:
        if self._pair is None:
            return True
        ctx, page = self._pair
        try:
            return bool(page.is_closed()) or not bool(ctx.pages)
        except Exception:
            return True

    @contextmanager
    def page(self, profile_dir: Path, account_id: int, *, headless: bool = False):
        key = (int(account_id), Path(profile_dir).resolve(), bool(headless))
        if key != self._key or self._is_closed():
            self.close()
            manager = managed_chrome_profile(
                profile_dir, int(account_id), headless=bool(headless),
                background_window=not headless,
            )
            pair = manager.__enter__()
            self._manager = manager
            self._pair = pair
            self._key = key
        yield self._pair


class RulateBulkCollectWorker(QThread):
    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    project_finished = pyqtSignal(int, object)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, project_store, project_ids: list[int], mode: str, parent=None):
        super().__init__(parent)
        if mode not in {"chapters", "metadata"}:
            raise ValueError(f"Неизвестный режим массового сбора: {mode}")
        self._store = project_store
        self._ids = list(dict.fromkeys(int(pid) for pid in project_ids if int(pid) > 0))
        if not self._ids:
            raise ValueError("Для массового сбора нужно выбрать хотя бы одну книгу")
        self._mode = mode
        self._running = True
        self._rate_pacer = RulateAdaptivePacer(status=self.status.emit)
        self._stage_worker: RulateChapterSyncWorker | None = None
        self._browser_session: RulateBulkBrowserSession | None = None
        self._phase_base = 0.0
        self._phase_span = 99.0
        self._phase_total = len(self._ids)

    def _group_books_by_account(self) -> None:
        # Reordering is limited to interleaved accounts; within-account order
        # follows the user's selection, and profiles are never shared.
        groups: dict[int, list[int]] = {}
        for pid in self._ids:
            try:
                project = self._store.get_project(pid)
                aid = int((project or {}).get("account_id") or 0)
            except Exception:
                aid = 0
            groups.setdefault(aid, []).append(pid)
        if len(groups) > 1:
            self.status.emit(f"[RULATE_BULK] {len(groups)} аккаунтов: группирую книги по Chrome-профилям")
        self._ids = [pid for books in groups.values() for pid in books]

    def stop(self) -> None:
        self._running = False
        stage = self._stage_worker
        if stage is not None:
            stage.stop()

    def _check_running(self) -> None:
        if not self._running:
            raise InterruptedError("Массовый сбор остановлен пользователем")

    def _set_phase(self, base: float, span: float, total: int) -> None:
        self._phase_base = float(base)
        self._phase_span = float(span)
        self._phase_total = max(1, int(total))
        # Never emit 100 until all phases have ended and browsers are closed.
        self.progress.emit(min(99, round(self._phase_base)))

    def _emit_unit_progress(self, completed_units: int) -> None:
        value = self._phase_base + self._phase_span * completed_units / self._phase_total
        self.progress.emit(min(99, round(value)))

    def _progress(self, index: int, _stage: str, percent: int) -> None:
        fraction = max(0, min(100, int(percent))) / 100.0
        value = self._phase_base + self._phase_span * (index + fraction) / self._phase_total
        self.progress.emit(min(99, round(value)))

    def _stage(self, project_id: int, index: int, mode: str) -> dict:
        self._check_running()
        stage = RulateChapterSyncWorker(project_store=self._store, project_id=project_id, mode=mode)
        self._stage_worker = stage
        stage._shared_browser_session = self._browser_session
        stage._rate_pacer = self._rate_pacer
        stage.status.connect(self.status.emit, Qt.ConnectionType.DirectConnection)
        stage.progress.connect(
            lambda value, at=index, kind=mode: self._progress(at, kind, value),
            Qt.ConnectionType.DirectConnection,
        )
        try:
            return stage.collect()
        finally:
            self._stage_worker = None

    def _cooldown(self) -> None:
        # The request scheduler, not a between-books sleep, owns pacing.
        self._check_running()

    def _register_success(self) -> None:
        # Never speed up after one successful book: rate feedback is per HTTP request.
        pass

    def _register_error(self, exc: Exception, pid: int) -> None:
        if not isinstance(exc, RulateRateLimited):
            # Compatibility with tests and older browser exceptions that only
            # contain the HTTP code as text, rather than a Playwright response.
            reason = str(exc).lower()
            if "http 429" in reason or "http 503" in reason or "rate limit" in reason:
                status = 503 if "503" in reason else 429
                self._rate_pacer.register_throttle(status)
        self.status.emit(f"[RULATE_BULK ERROR] project={pid} | {exc}")

    def _refresh_chapter_counts(self, entry: dict) -> None:
        counts = self._store.rulate_sync_counts(int(entry["project_id"]))
        entry["total_chapters"] = int(counts.get("total") or 0)
        entry["saved_chapters"] = int(counts.get("synced") or 0)
        entry["missing"] = max(0, entry["total_chapters"] - entry["saved_chapters"])

    def _emit_book_state(self, entry: dict) -> None:
        pid = int(entry["project_id"])
        self.project_finished.emit(pid, entry)
        self.status.emit(
            f"[RULATE_BULK] project={pid} | {entry['status']}"
            + (f" | {entry['error']}" if entry.get("error") else "")
        )

    def _validate_project(self, entry: dict) -> None:
        project = self._store.get_project(int(entry["project_id"]))
        if not project or int(project.get("rulate_book_id") or 0) <= 0 or int(project.get("account_id") or 0) <= 0:
            entry["_retryable"] = False
            raise ValueError("Не найден Rulate-проект с привязанным аккаунтом")

    def _attempt_toc(self, entry: dict, index: int, *, retry: bool) -> bool:
        """TOC+cover+taxonomy; return False only for cooperative stop."""
        pid = int(entry["project_id"])
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        label = "TOC RETRY" if retry else "TOC"
        self.status.emit(f"[RULATE_BULK {label}] {index + 1}/{self._phase_total} | {entry['title']}")
        try:
            self._check_running()
            self._validate_project(entry)
            result = self._stage(pid, index, "toc")
            self._check_running()
            if int(result.get("chapters") or 0) <= 0:
                raise RuntimeError("Rulate не вернул ни одной главы; тексты этой книги пока пропущены")
            entry["_toc_collected"] = True
            entry["status"] = "toc_ready"
            entry["error"] = ""
            self._refresh_chapter_counts(entry)
            self._register_success()
            return True
        except InterruptedError:
            entry["status"] = "stopped"
            entry["error"] = "Остановлено пользователем; сохранённые данные не удалены"
            return False
        except Exception as exc:
            entry["_toc_collected"] = False
            entry["status"] = "failed"
            entry["error"] = f"Ошибка оглавления: {exc}"
            self._register_error(exc, pid)
            return True
        finally:
            self._emit_book_state(entry)

    def _attempt_text(self, entry: dict, index: int, *, retry: bool) -> bool:
        """Download only pending texts, comparing SQLite before/after even on failure."""
        pid = int(entry["project_id"])
        if retry:
            entry["attempts"] = int(entry.get("attempts") or 0) + 1
        label = "TEXT RETRY" if retry else "TEXT"
        self.status.emit(f"[RULATE_BULK {label}] {index + 1}/{self._phase_total} | {entry['title']}")
        try:
            self._check_running()
            before = self._store.rulate_sync_counts(pid)
            entry.setdefault("skipped", int(before.get("synced") or 0))
            try:
                self._stage(pid, index, "text")
            finally:
                # The single-book collector flushes the last 25-chapter batch
                # on both cancellation and errors. Count only durable changes.
                after = self._store.rulate_sync_counts(pid)
                entry["downloaded"] = int(entry.get("downloaded") or 0) + max(
                    0, int(after.get("synced") or 0) - int(before.get("synced") or 0)
                )
            self._check_running()
            self._refresh_chapter_counts(entry)
            entry["status"] = "complete" if entry["missing"] == 0 else "partial"
            entry["error"] = (
                "" if entry["status"] == "complete"
                else f"Осталось {entry['missing']} глав без текста (включая недоступные)"
            )
            self._register_success()
            return True
        except InterruptedError:
            self._refresh_chapter_counts(entry)
            entry["status"] = "complete" if entry["missing"] == 0 else "partial"
            entry["error"] = "Сбор остановлен; недостающие главы можно докачать позже"
            return False
        except Exception as exc:
            self._refresh_chapter_counts(entry)
            entry["status"] = "partial" if entry["saved_chapters"] else "failed"
            entry["error"] = f"Ошибка сбора текста: {exc}"
            self._register_error(exc, pid)
            return True
        finally:
            entry["_text_attempted"] = True
            self._emit_book_state(entry)

    def _attempt_metadata(self, entry: dict, index: int) -> bool:
        pid = int(entry["project_id"])
        entry["attempts"] = 1
        self.status.emit(f"[RULATE_BULK] {index + 1}/{self._phase_total} | {entry['title']}")
        try:
            self._check_running()
            self._validate_project(entry)
            metadata = self._stage(pid, index, "metadata")
            self._check_running()
            entry.update(metadata)
            entry["status"] = (
                "complete" if metadata.get("genres_verified") and metadata.get("tags_verified")
                else "partial"
            )
            entry["error"] = (
                "" if entry["status"] == "complete"
                else "На странице не распознано одно из полей: жанры или теги"
            )
            self._register_success()
            return True
        except InterruptedError:
            entry["status"] = "stopped"
            entry["error"] = "Остановлено пользователем"
            return False
        except Exception as exc:
            entry["status"] = "failed"
            entry["error"] = str(exc)
            self._register_error(exc, pid)
            return True
        finally:
            self._emit_book_state(entry)

    def _new_entry(self, pid: int) -> dict:
        project = self._store.get_project(pid)
        return {
            "project_id": pid,
            "title": str((project or {}).get("title_ru") or f"Проект {pid}"),
            "status": "pending", "error": "", "attempts": 0,
            "_toc_collected": False, "_retryable": True,
        }

    def _run_chapters(self, summary: dict) -> None:
        self.status.emit("[RULATE_BULK] Этап 1/2: собираю ВСЕ оглавления, обложки, жанры и теги (видимый Chrome)")
        self._set_phase(0, 35, len(self._ids))
        for index, pid in enumerate(self._ids):
            if index:
                self._cooldown()
            self._check_running()
            entry = self._new_entry(pid)
            summary["books"].append(entry)
            summary["processed"] += 1
            if not self._attempt_toc(entry, index, retry=False):
                summary["stopped"] = True
                return
            self._emit_unit_progress(index + 1)

        # Retry TOC now, while visible Chrome is still open. A failed TOC does
        # not start a headless text fetch using a potentially stale snapshot.
        pending_toc = [
            entry for entry in summary["books"]
            if not entry["_toc_collected"] and entry.get("_retryable", True)
        ]
        summary["toc_retry_candidates"] = len(pending_toc)
        for entry in pending_toc:
            entry["_toc_retry_candidate"] = True
        self._set_phase(35, 5, len(pending_toc))
        if pending_toc:
            self.status.emit(f"[RULATE_BULK TOC RETRY] Повторяю {len(pending_toc)} неудачных оглавлений")
        for index, entry in enumerate(pending_toc):
            self._cooldown()
            self._check_running()
            summary["toc_retry_processed"] += 1
            if not self._attempt_toc(entry, index, retry=True):
                summary["stopped"] = True
                return
            self._emit_unit_progress(index + 1)
        summary["toc_retry_recovered"] = sum(bool(e["_toc_collected"]) for e in pending_toc)

        # Explicit barrier: visible Chrome (and its locked profile) must exit
        # before opening any headless browser. No TOC retries past this point.
        self.status.emit("[RULATE_BULK] Ограничение фаз: закрываю видимый Chrome, перехожу к скрытому сбору")
        if self._browser_session is not None:
            self._browser_session.close()
        self._check_running()

        ready = [entry for entry in summary["books"] if entry["_toc_collected"]]
        summary["toc_collected"] = len(ready)
        summary["toc_failed"] = sum(e["status"] == "failed" for e in summary["books"])
        self.status.emit(
            f"[RULATE_BULK] Этап 2/2: собираю главы в СКРЫТОМ Chrome | "
            f"оглавлений получено {len(ready)}/{len(summary['books'])}"
        )
        self._set_phase(40, 50, len(ready))
        for index, entry in enumerate(ready):
            if index:
                self._cooldown()
            self._check_running()
            summary["text_processed"] += 1
            if not self._attempt_text(entry, index, retry=False):
                summary["stopped"] = True
                return
            self._emit_unit_progress(index + 1)

        pending_text = [
            entry for entry in ready
            if entry["status"] in {"partial", "failed"} and int(entry.get("missing") or 0) > 0
        ]
        summary["text_retry_candidates"] = len(pending_text)
        for entry in pending_text:
            entry["_text_retry_candidate"] = True
        self._set_phase(90, 9, len(pending_text))
        if pending_text:
            self.status.emit(f"[RULATE_BULK TEXT RETRY] Повторяю {len(pending_text)} неполных книг в скрытом Chrome")
        for index, entry in enumerate(pending_text):
            self._cooldown()
            self._check_running()
            summary["text_retry_processed"] += 1
            if not self._attempt_text(entry, index, retry=True):
                summary["stopped"] = True
                return
            self._emit_unit_progress(index + 1)

    def _run_metadata(self, summary: dict) -> None:
        # Independent button: metadata-only never touches TOC or chapter texts.
        self._set_phase(0, 99, len(self._ids))
        for index, pid in enumerate(self._ids):
            if index:
                self._cooldown()
            self._check_running()
            entry = self._new_entry(pid)
            summary["books"].append(entry)
            summary["processed"] += 1
            if not self._attempt_metadata(entry, index):
                summary["stopped"] = True
                return
            self._emit_unit_progress(index + 1)

    def run(self) -> None:
        summary = {
            "mode": self._mode, "total": len(self._ids), "processed": 0,
            "complete": 0, "partial": 0, "failed": 0, "stopped": False,
            "chapters_downloaded": 0, "chapters_skipped": 0, "chapters_missing": 0,
            "genres_found": 0, "tags_found": 0,
            "toc_collected": 0, "toc_failed": 0, "text_processed": 0,
            "toc_retry_candidates": 0, "toc_retry_processed": 0, "toc_retry_recovered": 0,
            "text_retry_candidates": 0, "text_retry_processed": 0, "text_retry_recovered": 0,
            "retry_candidates": 0, "retry_processed": 0, "retry_recovered": 0,
            "books": [],
        }
        self._browser_session = RulateBulkBrowserSession()
        try:
            self._group_books_by_account()
            self.progress.emit(0)
            if self._mode == "chapters":
                self._run_chapters(summary)
            else:
                self._run_metadata(summary)
        except InterruptedError:
            summary["stopped"] = True
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        finally:
            session = self._browser_session
            self._browser_session = None
            if session is not None:
                try:
                    session.close()
                except Exception as exc:
                    self.status.emit(f"[RULATE_BULK] Ошибка закрытия Chrome: {exc}")

        summary["rate_control"] = self._rate_pacer.statistics()
        self.status.emit(
            f"[RULATE RATE] итого: {summary['rate_control']['requests']} контролируемых обращений, "
            f"{summary['rate_control']['rate_limits']} ограничений, "
            f"интервал {summary['rate_control']['interval_seconds']:.2f} с"
        )
        # Report the latest durable SQLite results, once per selected book.
        books = summary["books"]
        if self._mode == "chapters":
            for entry in books:
                self._refresh_chapter_counts(entry)
                if entry["status"] == "toc_ready":
                    # A user stop at the stage barrier leaves saved TOCs
                    # usable, but text collection has not yet completed.
                    entry["status"] = "complete" if entry["total_chapters"] and not entry["missing"] else "partial"
                    entry["error"] = "Сбор текстов не запускался (остановлено)" if entry["status"] == "partial" else ""
            summary["toc_collected"] = sum(bool(e.get("_toc_collected")) for e in books)
            summary["toc_failed"] = sum(e["status"] == "failed" and not e.get("_toc_collected") for e in books)
            summary["text_processed"] = sum(bool(e.get("_text_attempted")) for e in books)
            summary["toc_retry_recovered"] = sum(
                bool(e.get("_toc_collected")) for e in books if e.get("_toc_retry_candidate")
            )
            summary["text_retry_recovered"] = sum(
                e["status"] == "complete" for e in books if e.get("_text_retry_candidate")
            )
            summary["retry_candidates"] = sum(
                bool(e.get("_toc_retry_candidate") or e.get("_text_retry_candidate")) for e in books
            )
            summary["retry_processed"] = sum(int(e.get("attempts") or 0) > 1 for e in books)
            summary["retry_recovered"] = sum(
                int(e.get("attempts") or 0) > 1 and e["status"] == "complete" for e in books
            )
            summary["chapters_downloaded"] = sum(int(e.get("downloaded") or 0) for e in books)
            summary["chapters_skipped"] = sum(int(e.get("skipped") or 0) for e in books)
            summary["chapters_missing"] = sum(int(e.get("missing") or 0) for e in books)
        else:
            summary["genres_found"] = sum(int(e.get("genres") or 0) for e in books)
            summary["tags_found"] = sum(int(e.get("tags") or 0) for e in books)
        summary["complete"] = sum(e["status"] == "complete" for e in books)
        summary["partial"] = sum(e["status"] == "partial" for e in books)
        summary["failed"] = sum(e["status"] == "failed" for e in books)
        if not summary["stopped"]:
            self.progress.emit(100)
        self.completed.emit(summary)
