from __future__ import annotations
from full_cycle_app.common.performance import profiled_page_goto
def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.account_sync", **kwargs)
import traceback
from PyQt6.QtCore import QThread, pyqtSignal
from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.rulate.book_snapshot import (
    collect_rulate_book_page_snapshot,
    normalize_rulate_book_snapshot,
)
from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.rulate.account_books import AccountCatalogPageReader
from full_cycle_app.rulate.book_rescue import store_book_cover_from_page
from full_cycle_app.browser.profiles import (
    ProfileInUseError,
    get_profile_busy_user_message,
    get_shared_profile_dir,
)
_LIFECYCLE_LABELS = {
    "active": "Активный",
    "completed": "Завершён",
    "archive": "Архив",
}
class RulateAccountProjectsSyncWorker(AccountCatalogPageReader, QThread):
    """Synchronize TOC and visible Rulate state for every project of one account."""
    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    def __init__(self, *, project_store, account_id: int, project_ids: list[int] | None = None, headless: bool = False, parent=None):
        super().__init__(parent)
        self._store = project_store
        self._account_id = int(account_id or 0)
        self._project_ids = {int(value) for value in (project_ids or []) if int(value or 0) > 0}
        self._headless = bool(headless)
        self._running = True
    def stop(self) -> None:
        self._running = False
    def _check_running(self) -> None:
        if not self._running:
            raise InterruptedError("Синхронизация проектов аккаунта остановлена")
    def _log(self, message: str) -> None:
        self.status.emit(str(message or ""))
    def _collect_book_snapshot(self, page, book_url: str) -> dict:
        # Retries only an unrecognized page; durable TOC is untouched until a valid snapshot is obtained.
        attempts = 3
        snapshot: dict = {}
        for attempt in range(1, attempts + 1):
            self._check_running()
            if attempt > 1:
                delay_ms = 900 * attempt
                self._log(
                    f"[ACCOUNT_SYNC RETRY] attempt={attempt}/{attempts} | wait={delay_ms}ms | {book_url}"
                )
                page.wait_for_timeout(delay_ms)
            _perf_goto(page, book_url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(350)
            self._check_running()
            snapshot = collect_rulate_book_page_snapshot(page)
            if bool(snapshot.get("bookDetected")):
                return snapshot
        return snapshot
    def run(self) -> None:
        try:
            account = self._store.get_account(self._account_id)
            if not account:
                raise ValueError("Rulate-аккаунт не найден")
            login = str(account.get("login") or "").strip()
            if not login:
                raise ValueError("У Rulate-аккаунта пустой login")
            projects = [
                dict(project)
                for project in self._store.list_projects(self._account_id)
                if int(project.get("rulate_book_id") or 0) > 0
                and (not self._project_ids or int(project.get("id") or 0) in self._project_ids)
            ]
            total = len(projects)
            if total <= 0:
                self.completed.emit(
                    {
                        "account_id": self._account_id,
                        "total": 0,
                        "done": 0,
                        "failed": 0,
                        "unknown_statuses": [],
                        "errors": [],
                    }
                )
                return
            profile_dir = get_shared_profile_dir(self._account_id, login=login)
            profile_dir.mkdir(parents=True, exist_ok=True)
            self._log(f"[ACCOUNT_SYNC] {login} | проектов={total}")
            self.progress.emit(0)
            done = 0
            failed = 0
            errors: list[dict] = []
            unknown_statuses: list[dict] = []
            lifecycle_counts = {"active": 0, "completed": 0, "archive": 0}
            archived_by_catalog = 0
            archive_skip_reason = ""
            with managed_chrome_profile(
                profile_dir,
                self._account_id,
                headless=self._headless,
                background_window=not self._headless,
            ) as (_ctx, page):
                page.set_default_timeout(60_000)
                # One account-wide catalog snapshot before individual TOCs. The
                # catalog may fail independently; per-book TOC sync must continue.
                try:
                    site_user_id = int(account.get("site_user_id") or 0)
                    if site_user_id <= 0:
                        raise ValueError("У аккаунта отсутствует site_user_id")
                    stat_url = f"{BASE_URL}/users/{site_user_id}/stat"
                    self._log(f"[ACCOUNT_SYNC CATALOG] {stat_url}")
                    _perf_goto(page, stat_url, wait_until="domcontentloaded", timeout=30_000)
                    page.wait_for_timeout(600)
                    catalog = self.read_account_catalog_from_page(page, site_user_id=site_user_id)
                    # Books are projects, not children of account catalogs.
                    # Absence from /users/<id>/stat does NOT prove book removal:
                    # a different assigned account may still edit the same book.
                    archived_by_catalog = 0
                    archive_skip_reason = "статистика аккаунта не определяет состояние книги"
                    self._log(
                        f"[ACCOUNT_SYNC CATALOG] найдено={len(catalog['books'])}; "
                        "автоархив отключён — состояние определяется по странице книги"
                    )
                except InterruptedError:
                    raise
                except Exception as exc:
                    archive_skip_reason = f"не удалось сверить общую статистику: {exc}"
                    self._log(f"[ACCOUNT_SYNC CATALOG WARN] {archive_skip_reason}")
                for index, project in enumerate(projects, start=1):
                    self._check_running()
                    project_id = int(project.get("id") or 0)
                    book_id = int(project.get("rulate_book_id") or 0)
                    title = str(project.get("title_ru") or f"Rulate {book_id}")
                    book_url = f"{BASE_URL}/book/{book_id}"
                    self._log(f"[ACCOUNT_SYNC] {index}/{total} | {title} | {book_url}")
                    try:
                        snapshot = self._collect_book_snapshot(page, book_url)
                        if not bool(snapshot.get("bookDetected")):
                            raise RuntimeError("Не удалось распознать страницу книги Rulate; сохранённый TOC не изменён")
                        chapters, cover_url, site_status, lifecycle_status = normalize_rulate_book_snapshot(snapshot)
                        try:
                            if cover_url and not store_book_cover_from_page(self._store, project_id, page, cover_url):
                                self._log(f"[RULATE_RESCUE] Обложка не скачана: project={project_id}")
                        except Exception as cover_exc:
                            self._log(f"[RULATE_RESCUE] Ошибка обложки: project={project_id} | {cover_exc}")
                        count = self._store.replace_rulate_chapter_snapshot(
                            project_id,
                            chapters,
                            cover_url=cover_url,
                            genres=snapshot.get("genres"),
                            tags=snapshot.get("tags"),
                            site_status=site_status,
                            lifecycle_status=lifecycle_status,
                            bookmark_count=snapshot.get("bookmarkCount"),
                        )
                        done += 1
                        if lifecycle_status:
                            lifecycle_counts[lifecycle_status] = lifecycle_counts.get(lifecycle_status, 0) + 1
                            lifecycle_label = _LIFECYCLE_LABELS.get(lifecycle_status, lifecycle_status)
                        else:
                            lifecycle_label = "без изменения"
                            unknown_statuses.append(
                                {
                                    "project_id": project_id,
                                    "rulate_book_id": book_id,
                                    "title": title,
                                    "site_status": site_status,
                                }
                            )
                        self._log(
                            f"[ACCOUNT_SYNC] OK | project={project_id} | TOC={count} | "
                            f"Rulate={site_status or '—'} -> {lifecycle_label}"
                        )
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        failed += 1
                        errors.append(
                            {
                                "project_id": project_id,
                                "rulate_book_id": book_id,
                                "title": title,
                                "error": str(exc),
                            }
                        )
                        self._log(f"[ACCOUNT_SYNC ERROR] project={project_id} | {title} | {exc}")
                    self.progress.emit(int(index * 100 / max(1, total)))
            self.progress.emit(100)
            self.completed.emit(
                {
                    "account_id": self._account_id,
                    "total": total,
                    "done": done,
                    "failed": failed,
                    "unknown_statuses": unknown_statuses,
                    "lifecycle_counts": lifecycle_counts,
                    "archived_by_catalog": archived_by_catalog,
                    "archive_skip_reason": archive_skip_reason,
                    "errors": errors,
                }
            )
        except InterruptedError:
            self.completed.emit(
                {
                    "account_id": self._account_id,
                    "stopped": True,
                }
            )
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f"{exc}\n\n{traceback.format_exc()}")
