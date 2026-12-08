from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.source_discovery", **kwargs)

import traceback
from collections import Counter
from PyQt6.QtCore import QThread, pyqtSignal

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.rulate.source_discovery_utils import (
    normalize_alt_titles,
    normalize_source_url,
    source_domain,
    sort_projects_by_rulate_id_desc,
)
from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import (
    ProfileInUseError,
    get_profile_busy_user_message,
    get_shared_profile_dir,
)


class RulateSourceDiscoveryWorker(QThread):
    """Collect Book[source_url] from /book/<id>/edit/info for all projects of an account."""

    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    completed = pyqtSignal(object)
    project_updated = pyqtSignal(int)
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
            raise InterruptedError("Сбор ссылок на оригиналы остановлен")

    def _log(self, message: str) -> None:
        self.status.emit(str(message or ""))

    @staticmethod
    def _read_edit_info(page) -> tuple[str, str, list[str], str]:
        """Return source URL plus every Book[a_title_N] value from the edit form."""
        alt_titles: list[str] = []
        try:
            alt_locator = page.locator("input[id^='Book_a_title_'], input[name^='Book[a_title_']")
            count = int(alt_locator.count() or 0)
            raw_titles: list[str] = []
            for index in range(count):
                try:
                    raw_titles.append(str(alt_locator.nth(index).input_value(timeout=2_000) or ""))
                except Exception:
                    continue
            alt_titles = normalize_alt_titles(raw_titles)
        except Exception:
            alt_titles = []

        locator = page.locator("#Book_source_url")
        if locator.count() <= 0:
            locator = page.locator("input[name='Book[source_url]']")
        if locator.count() <= 0:
            current_url = str(getattr(page, "url", "") or "")
            if "/login" in current_url or "/signin" in current_url:
                return "no_access", "", alt_titles, "Rulate перенаправил на страницу входа"
            return (
                "no_access",
                "",
                alt_titles,
                "Поле «Ссылка на оригинал» недоступно на странице редактирования",
            )

        raw = str(locator.first.input_value(timeout=5_000) or "").strip()
        if not raw:
            return "empty_source", "", alt_titles, ""
        clean = normalize_source_url(raw)
        if not clean:
            return "invalid_source", raw, alt_titles, "Поле содержит не HTTP/HTTPS URL"
        return "found", clean, alt_titles, ""

    def run(self) -> None:
        try:
            account = self._store.get_account(self._account_id)
            if not account:
                raise ValueError("Rulate-аккаунт не найден")
            login = str(account.get("login") or "").strip()
            if not login:
                raise ValueError("У Rulate-аккаунта пустой login")

            projects = sort_projects_by_rulate_id_desc(self._store.list_projects(self._account_id))
            if self._project_ids:
                projects = [row for row in projects if int(row.get("id") or 0) in self._project_ids]
            total = len(projects)
            if total <= 0:
                self.completed.emit({"account_id": self._account_id, "total": 0, "done": 0})
                return

            highest = int(projects[0].get("rulate_book_id") or 0)
            lowest = int(projects[-1].get("rulate_book_id") or 0)
            self._log(
                f"[SOURCE_DISCOVERY] {login} | проектов={total} | Rulate ID {highest} -> {lowest}"
            )
            self.progress.emit(0)

            profile_dir = get_shared_profile_dir(self._account_id, login=login)
            profile_dir.mkdir(parents=True, exist_ok=True)

            counts = Counter()
            domains = Counter()
            errors: list[dict] = []
            done = 0

            with managed_chrome_profile(
                profile_dir,
                self._account_id,
                headless=self._headless,
            ) as (_ctx, page):
                page.set_default_timeout(60_000)
                for index, project in enumerate(projects, start=1):
                    self._check_running()
                    project_id = int(project.get("id") or 0)
                    book_id = int(project.get("rulate_book_id") or 0)
                    title = str(project.get("title_ru") or f"Rulate {book_id}")
                    edit_url = f"{BASE_URL}/book/{book_id}/edit/info"
                    self._log(f"[SOURCE_DISCOVERY] {index}/{total} | ID={book_id} | {title}")

                    status = "error"
                    found_url = ""
                    alt_titles: list[str] = []
                    error = ""
                    try:
                        _perf_goto(page, edit_url, wait_until="domcontentloaded", timeout=30_000)
                        page.wait_for_timeout(150)
                        self._check_running()
                        status, found_url, alt_titles, error = self._read_edit_info(page)
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        error = str(exc)
                        errors.append(
                            {
                                "project_id": project_id,
                                "rulate_book_id": book_id,
                                "title": title,
                                "error": error,
                            }
                        )

                    self._store.save_rulate_source_discovery(
                        account_id=self._account_id,
                        project_id=project_id,
                        rulate_book_id=book_id,
                        source_url=found_url,
                        alt_titles=alt_titles,
                        scan_status=status,
                        last_error=error,
                    )
                    self.project_updated.emit(project_id)
                    done += 1
                    counts[status] += 1
                    if alt_titles:
                        self._log(
                            f"[SOURCE_DISCOVERY] ALT | ID={book_id} | "
                            + " | ".join(alt_titles)
                        )
                    if status == "found":
                        domain = source_domain(found_url)
                        if domain:
                            domains[domain] += 1
                        self._log(f"[SOURCE_DISCOVERY] FOUND | ID={book_id} | {found_url}")
                    elif status == "empty_source":
                        self._log(f"[SOURCE_DISCOVERY] EMPTY | ID={book_id}")
                    else:
                        self._log(
                            f"[SOURCE_DISCOVERY] {status.upper()} | ID={book_id} | {error or found_url or '—'}"
                        )
                    self.progress.emit(int(index * 100 / max(1, total)))

            self.progress.emit(100)
            self.completed.emit(
                {
                    "account_id": self._account_id,
                    "total": total,
                    "done": done,
                    "counts": dict(counts),
                    "domains": dict(domains.most_common()),
                    "errors": errors,
                }
            )
        except InterruptedError:
            self.completed.emit({"account_id": self._account_id, "stopped": True})
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f"{exc}\n\n{traceback.format_exc()}")
