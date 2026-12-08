from __future__ import annotations

import time
import traceback
from collections import OrderedDict
from pathlib import Path

import requests

from PyQt6.QtCore import pyqtSignal, pyqtSlot

from full_cycle_app.sources.china.service import (
    ParsedBook,
    extract_domain,
    extract_external_book_id,
    normalize_cn_title,
    normalize_tag_text,
    parse_book_page,
)
from full_cycle_app.sources.china.worker import ChinaBooksScanWorker
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase

from .browser_session import (
    BrowserSessionClosedError,
    SafeManagerExternalChromeSession,
    is_browser_session_closed_error,
)
from .domain_health import DomainOpenHealth, PageActivityWatchdog, detect_browser_network_error
from .navigation_recovery import is_navigation_race_error, replace_external_page
from .site_runtime import get_site_runtime
from .http_transport import BROWSER_FETCH, BROWSER_NAV, HTTP_DIRECT, SourceHttpTransport, browser_context_fetch


class SourceDomainOpenError(RuntimeError):
    """Navigation/open failure that may indicate a dead source domain."""

    def __init__(self, domain: str, page_url: str, message: str):
        self.domain = str(domain or "").strip().lower().removeprefix("www.")
        self.page_url = str(page_url or "").strip()
        self.original_message = str(message or "Не удалось открыть страницу")
        super().__init__(self.original_message)


class SourceCatalogError(RuntimeError):
    """Structured catalog failure surfaced to UI/batch callers."""

    def __init__(self, code: str, message: str, *, blocked: bool = False, reason: str = ""):
        self.code = str(code or "source_error").strip().lower()
        self.blocked = bool(blocked)
        self.reason = str(reason or self.code).strip().lower()
        super().__init__(str(message or self.code))


def _classify_transport_error(exc: Exception) -> tuple[str, bool]:
    """Return stable reason code and whether the failure is an access block."""
    if isinstance(exc, SourceCatalogError):
        return exc.reason or exc.code, bool(exc.blocked)
    if isinstance(exc, requests.exceptions.SSLError):
        return "tls", False
    if isinstance(exc, requests.exceptions.Timeout):
        return "timeout", False
    if isinstance(exc, requests.exceptions.HTTPError):
        status = int(getattr(getattr(exc, "response", None), "status_code", 0) or 0)
        if status == 403:
            return "403", True
    text = str(exc or "").lower()
    if "http_403" in text or "http 403" in text or "status=403" in text:
        return "403", True
    if "captcha" in text:
        return "captcha", True
    if "cloudflare" in text or "verify/anti-bot" in text or "challenge" in text:
        return "cloudflare", True
    if "name resolution" in text or "name_not_resolved" in text or "getaddrinfo" in text or "dns" in text:
        return "dns", False
    if "certificate" in text or "ssl" in text or "tls" in text:
        return "tls", False
    if "timed out" in text or "timeout" in text:
        return "timeout", False
    if "connection refused" in text or "err_connection_refused" in text:
        return "connection_refused", False
    if "navigation_stalled" in text:
        return "navigation_stalled", False
    return "source_error", False


class SourceCatalogBatchWorker(ChinaBooksScanWorker):
    """Collect TOCs for many already-known source books with one Chrome session per profile.

    The single-book scanner remains the canonical implementation. This worker reuses its
    proven parsing/click helpers while keeping the external Chrome/CDP session alive across
    multiple books.  Jobs are grouped by (chrome_exe, profile_dir), so a profile is started
    at most once for the whole batch.
    """

    project_finished = pyqtSignal(object)
    project_failed = pyqtSignal(object)

    def __init__(self, db_path: str | Path, *, jobs: list[dict] | None = None, parent=None):
        super().__init__(db_path, parent=parent)
        self._prepared_jobs = [dict(x) for x in (jobs or []) if isinstance(x, dict)]
        self._active_external_session: SafeManagerExternalChromeSession | None = None

    def stop(self) -> None:
        self._stop = True
        ext = self._active_external_session
        if ext is not None:
            ext.terminate_browser_process()
        self._log("[SOURCE_TOC_BATCH] stop requested")

    def _log(self, text: str):
        # ChinaBooksScanWorker._log both prints and emits. MainWindow prints the
        # emitted message again, which made every batch line look duplicated.
        # The batch wrapper emits only; MainWindow remains the single console sink.
        self.log.emit(str(text or ""))

    def _saved_metadata_for_valid_toc(
        self,
        *,
        db: ChineseProjectsDatabase,
        job: dict,
        site,
        domain: str,
        ext_id: str,
        book_url: str,
        toc_count: int,
    ) -> ParsedBook | None:
        """Reuse persisted metadata when a site says a valid TOC is sufficient.

        This is intentionally site-policy driven.  Some sources can serve a valid
        catalogue while challenging the root book page.  If this exact source is
        already known locally, refreshing its TOC must not depend on the root page
        just to rediscover a title we already have.
        """
        if not site.allow_saved_probe_metadata or int(toc_count or 0) <= 0:
            return None

        existing = None
        source_book_id = int(job.get("source_book_id") or 0)
        if source_book_id > 0:
            existing = db.get_book_by_id(source_book_id)

        if not existing:
            finder = getattr(db, "find_book_by_source", None)
            if callable(finder):
                candidates: list[str] = []
                for value in (str(domain or "").strip().lower(), str(site.domain or "").strip().lower()):
                    if value and value not in candidates:
                        candidates.append(value)
                    if value.startswith("www."):
                        bare = value[4:]
                        if bare and bare not in candidates:
                            candidates.append(bare)
                    elif value:
                        www = f"www.{value}"
                        if www not in candidates:
                            candidates.append(www)
                for candidate in candidates:
                    existing = finder(candidate, ext_id)
                    if existing:
                        break

        existing_title = str((existing or {}).get("cn_title") or "").strip()
        if not existing_title:
            return None

        existing_id = int((existing or {}).get("id") or source_book_id or 0)
        self._log(
            f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] "
            f"reuse saved metadata | source_book_id={existing_id or '?'} | root page skipped"
        )
        return ParsedBook(
            exists=True,
            cn_title=existing_title,
            chapter_count=max(0, int(toc_count or 0)),
            domain=str(site.domain or domain or "").strip().lower(),
            book_url=book_url,
            external_book_id=ext_id,
            status_text="existing_metadata",
            tags=[],
        )

    def _persist_verified_toc(
        self,
        *,
        db: ChineseProjectsDatabase,
        parsed: ParsedBook,
        toc_entries: list[dict],
        toc_url: str,
        source_domain: str,
        source_book_url: str,
        source_external_id: str,
    ) -> tuple[int, bool, int]:
        """Persist TOC, then prove rows exist before exposing an OK status."""
        chapter_count = len(toc_entries)
        if chapter_count <= 0:
            raise SourceCatalogError("empty_toc", "Source TOC пуст")

        book_id, created = db.upsert_book_with_source(
            cn_title=parsed.cn_title,
            title_normalized=normalize_cn_title(parsed.cn_title),
            domain=source_domain,
            book_url=source_book_url,
            external_book_id=source_external_id,
            chapter_count=chapter_count,
            last_scan_status="toc_pending",
            last_error="",
            rulate_status="unknown",
        )
        saved_count_raw = db.replace_book_toc_entries(
            book_id=book_id,
            source_url=toc_url,
            entries=toc_entries,
        )
        reader = getattr(db, "get_book_toc_entries", None)
        if callable(reader):
            # Production invariant: read back from SQLite after the write.
            persisted_count = len(reader(book_id))
        else:  # Compatibility for narrow unit-test doubles only.
            persisted_count = int(saved_count_raw if saved_count_raw is not None else chapter_count)
        saved_count = int(saved_count_raw if saved_count_raw is not None else persisted_count)
        if saved_count <= 0 or persisted_count <= 0:
            setter = getattr(db, "set_book_chapter_count", None)
            if callable(setter):
                setter(book_id, max(0, persisted_count))
            updater = getattr(db, "add_or_update_source", None)
            if callable(updater):
                updater(
                    book_id=book_id,
                    domain=source_domain,
                    book_url=source_book_url,
                    external_book_id=source_external_id,
                    chapter_count=0,
                    is_primary=True,
                    last_scan_status="empty_toc",
                    last_error="TOC was empty after persistence",
                )
            raise SourceCatalogError("empty_toc", "Source TOC пуст после сохранения")
        if saved_count != chapter_count or persisted_count != chapter_count:
            setter = getattr(db, "set_book_chapter_count", None)
            if callable(setter):
                setter(book_id, max(0, persisted_count))
            message = (
                f"TOC persistence mismatch: parsed={chapter_count}, "
                f"saved={saved_count}, persisted={persisted_count}"
            )
            updater = getattr(db, "add_or_update_source", None)
            if callable(updater):
                updater(
                    book_id=book_id,
                    domain=source_domain,
                    book_url=source_book_url,
                    external_book_id=source_external_id,
                    chapter_count=persisted_count,
                    is_primary=True,
                    last_scan_status="toc_persist_error",
                    last_error=message,
                )
            raise SourceCatalogError("toc_persist_mismatch", message)

        # ``books.chapter_count`` historically only increased.  A verified TOC
        # is authoritative and must also repair previously inflated metadata.
        setter = getattr(db, "set_book_chapter_count", None)
        if callable(setter):
            setter(book_id, persisted_count)
        updater = getattr(db, "add_or_update_source", None)
        if callable(updater):
            updater(
                book_id=book_id,
                domain=source_domain,
                book_url=source_book_url,
                external_book_id=source_external_id,
                chapter_count=persisted_count,
                is_primary=True,
                last_scan_status="ok",
                last_error="",
            )
        return int(book_id), bool(created), int(persisted_count)

    @pyqtSlot()
    def run_prepared(self) -> None:
        self.run_batch({"jobs": self._prepared_jobs})

    @pyqtSlot(object)
    def run_batch(self, payload: object) -> None:
        # Обрабатывает TOC batch HTTP-first и запускает Chrome один раз на профиль только при fallback.
        self._stop = False
        self.busy.emit(True)
        jobs = []
        if isinstance(payload, dict):
            jobs = [dict(x) for x in (payload.get("jobs") or []) if isinstance(x, dict)]
        if not jobs:
            self.finished.emit({"ok": True, "stopped": False, "found_count": 0, "error_count": 0, "skipped_count": 0})
            self.busy.emit(False)
            return

        # Preserve profile-group order and job order inside every group.
        grouped: OrderedDict[tuple[str, str], list[dict]] = OrderedDict()
        for job in jobs:
            key = (str(job.get("chrome_exe") or "").strip(), str(job.get("profile_dir") or "").strip())
            grouped.setdefault(key, []).append(job)

        total = len(jobs)
        done = 0
        found_count = 0
        error_count = 0
        skipped_count = 0
        domain_health = DomainOpenHealth(threshold=5)
        db: ChineseProjectsDatabase | None = None

        http_transport = SourceHttpTransport()
        try:
            db = ChineseProjectsDatabase(self.db_path)
            for (chrome_exe, profile_dir), group_jobs in grouped.items():
                if self._stop:
                    break
                profile_dir = profile_dir or str(Path.cwd() / "data" / "china_scan_profile")
                ext: SafeManagerExternalChromeSession | None = None

                def ensure_external_session() -> SafeManagerExternalChromeSession:
                    # Лениво запускает один Chrome на profile-group только после провала HTTP_DIRECT.
                    nonlocal ext
                    if ext is not None:
                        return ext
                    if not chrome_exe:
                        raise RuntimeError("Не найден chrome.exe для fallback Source TOC")
                    Path(profile_dir).mkdir(parents=True, exist_ok=True)
                    ext = SafeManagerExternalChromeSession(
                        chrome_exe=chrome_exe,
                        user_data_dir=profile_dir,
                        start_url="about:blank",
                        keep_browser_open=False,
                    )
                    self._active_external_session = ext
                    ext.start(ui_log_fn=lambda _message: None)
                    self._log(f"[SOURCE_TOC_BATCH] Chrome ready after HTTP fallback | profile={profile_dir}")
                    return ext

                try:
                    for job in group_jobs:
                        if self._stop:
                            break
                        project_id = int(job.get("project_id") or 0)
                        domain = DomainOpenHealth.normalize_domain(str(job.get("domain") or ""))
                        if domain and domain_health.is_blocked(domain):
                            skipped_count += 1
                            done += 1
                            state = domain_health.state(domain)
                            reason = (
                                f"Домен {domain} пропущен до конца запуска: "
                                f"{state.consecutive_failures} подряд ошибок открытия"
                            )
                            self._log(f"[SOURCE_TOC_BATCH][DOMAIN-SKIP] project={project_id} | {reason}")
                            self.project_failed.emit({
                                "project_id": project_id,
                                "project_source_id": int(job.get("project_source_id") or 0),
                                "source_url": str(job.get("source_url") or ""),
                                "domain": domain,
                                "error": reason,
                                "domain_skipped": True,
                            })
                            self.progress.emit(round(done * 100 / max(1, total)))
                            continue

                        try:
                            site = get_site_runtime(domain)
                            transport_order = site.catalog_transport_order()
                            self._log(
                                f"[SOURCE_TOC_BATCH][TRANSPORT] plan domain={site.domain or domain or '-'} "
                                f"order={' -> '.join(transport_order)} | project={project_id}"
                            )
                            result = None
                            last_transport_error: Exception | None = None
                            for transport_index, transport_mode in enumerate(transport_order):
                                try:
                                    if transport_mode == HTTP_DIRECT:
                                        result = self._process_job_without_navigation(
                                            db=db,
                                            job=job,
                                            mode=HTTP_DIRECT,
                                            http_transport=http_transport,
                                            ext=None,
                                        )
                                    elif transport_mode == BROWSER_FETCH:
                                        browser_session = ensure_external_session()
                                        result = self._process_job_without_navigation(
                                            db=db,
                                            job=job,
                                            mode=BROWSER_FETCH,
                                            http_transport=http_transport,
                                            ext=browser_session,
                                        )
                                    elif transport_mode == BROWSER_NAV:
                                        browser_session = ensure_external_session()
                                        result = self._process_job_browser_nav(
                                            db=db,
                                            ext=browser_session,
                                            job=job,
                                            domain_health=domain_health,
                                        )
                                    else:
                                        raise ValueError(f"Unsupported Source TOC transport: {transport_mode}")

                                    self._log(
                                        f"[SOURCE_TOC_BATCH][TRANSPORT] {transport_mode} | project={project_id}"
                                    )
                                    break
                                except BrowserSessionClosedError:
                                    raise
                                except Exception as transport_exc:
                                    last_transport_error = transport_exc
                                    has_fallback = transport_index + 1 < len(transport_order)
                                    suffix = " fallback" if has_fallback else " failed"
                                    self._log(
                                        f"[SOURCE_TOC_BATCH][TRANSPORT] {transport_mode}{suffix} | "
                                        f"project={project_id} | {transport_exc}"
                                    )

                            if result is None:
                                if last_transport_error is not None:
                                    reason, blocked = _classify_transport_error(last_transport_error)
                                    if isinstance(last_transport_error, SourceCatalogError):
                                        raise last_transport_error
                                    raise SourceCatalogError(
                                        reason,
                                        str(last_transport_error),
                                        blocked=blocked,
                                        reason=reason,
                                    ) from last_transport_error
                                raise RuntimeError("Source TOC transport plan is empty")

                            found_count += 1
                            self.project_finished.emit(result)
                        except BrowserSessionClosedError as exc:
                            if self._stop:
                                self._log("[SOURCE_TOC_BATCH] Chrome закрыт после stop request")
                                break
                            error_count += 1
                            self._log(
                                f"[SOURCE_TOC_BATCH][BROWSER-LOST] project={project_id} | "
                                f"{exc}; следующий source при необходимости перезапустит Chrome"
                            )
                            self.project_failed.emit({
                                "project_id": project_id,
                                "project_source_id": int(job.get("project_source_id") or 0),
                                "source_url": str(job.get("source_url") or ""),
                                "domain": domain,
                                "error": str(exc),
                                "browser_session_closed": True,
                            })
                            dead_ext = ext
                            ext = None
                            self._active_external_session = None
                            if dead_ext is not None:
                                try:
                                    dead_ext.close()
                                except Exception:
                                    pass
                        except SourceCatalogError as exc:
                            error_count += 1
                            self._log(
                                f"[SOURCE_TOC_BATCH][{exc.code.upper()}] project={project_id} | "
                                f"reason={exc.reason} | {exc}"
                            )
                            self.project_failed.emit({
                                "project_id": project_id,
                                "project_source_id": int(job.get("project_source_id") or 0),
                                "source_url": str(job.get("source_url") or ""),
                                "domain": domain,
                                "error": str(exc),
                                "error_code": exc.code,
                                "failure_reason": exc.reason,
                                "blocked": bool(exc.blocked),
                            })
                        except SourceDomainOpenError as exc:
                            error_count += 1
                            state = domain_health.record_open_failure(exc.domain or domain)
                            reason, blocked = _classify_transport_error(exc)
                            self._log(
                                f"[SOURCE_TOC_BATCH][DOMAIN-OPEN-FAIL] domain={exc.domain or domain} | "
                                f"attempt={state.consecutive_failures}/{domain_health.threshold} | "
                                f"project={project_id} | {exc.original_message}"
                            )
                            if state.blocked:
                                self._log(
                                    f"[SOURCE_TOC_BATCH][DOMAIN-DEAD] domain={exc.domain or domain} | "
                                    f"threshold={domain_health.threshold} | remaining books will be skipped"
                                )
                            self.project_failed.emit({
                                "project_id": project_id,
                                "project_source_id": int(job.get("project_source_id") or 0),
                                "source_url": str(job.get("source_url") or ""),
                                "domain": exc.domain or domain,
                                "error": str(exc),
                                "domain_open_failure": True,
                                "domain_blocked": bool(state.blocked),
                                "error_code": reason,
                                "failure_reason": reason,
                                "blocked": bool(blocked),
                            })
                        except Exception as exc:
                            error_count += 1
                            reason, blocked = _classify_transport_error(exc)
                            self._log(f"[SOURCE_TOC_BATCH] error | project={project_id} | {exc}")
                            self.project_failed.emit({
                                "project_id": project_id,
                                "project_source_id": int(job.get("project_source_id") or 0),
                                "source_url": str(job.get("source_url") or ""),
                                "domain": domain,
                                "error": str(exc),
                                "error_code": reason,
                                "failure_reason": reason,
                                "blocked": bool(blocked),
                            })
                        finally:
                            done += 1
                            self.progress.emit(round(done * 100 / max(1, total)))
                finally:
                    if ext is not None:
                        try:
                            ext.close()
                        except Exception as exc:
                            self._log(f"[SOURCE_TOC_BATCH] Chrome close warning: {exc}")
                    self._active_external_session = None

            self.finished.emit({
                "ok": bool(not self._stop and error_count == 0),
                "stopped": bool(self._stop),
                "found_count": found_count,
                "error_count": error_count,
                "skipped_count": skipped_count,
                "done_count": done,
                "total_count": total,
            })
        except Exception:
            self.failed.emit(traceback.format_exc())
        finally:
            http_transport.close()
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass
            self.busy.emit(False)

    def _reset_external_page(self, ext: SafeManagerExternalChromeSession, *, reason: str) -> object:
        """Drop a poisoned tab but keep the same Chrome process/profile/context."""
        page = replace_external_page(ext)
        self._log(f"[SOURCE_TOC_BATCH][PAGE-RESET] {reason}")
        return page

    def _navigate_external_page(
        self,
        *,
        ext: SafeManagerExternalChromeSession,
        page_url: str,
        commit_timeout_sec: float = 10.0,
    ):
        """Navigate without letting a failed previous navigation poison the next book.

        A browser error page may finish its own internal navigation *after*
        Playwright already raised. Reusing that tab immediately causes the next
        ``goto`` to be interrupted by the previous URL/chrome-error page. A race
        is retried once on a fresh tab in the same persistent Chrome context.
        Real network failures reset the tab for the next job and are returned to
        the domain circuit breaker without a pointless retry.
        """
        timeout_ms = max(1_000, int(float(commit_timeout_sec or 10.0) * 1000))
        last_exc: Exception | None = None

        for attempt in range(2):
            if not ext.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт до навигации")
            page = ext.page
            if page is None or page.is_closed():
                page = self._reset_external_page(ext, reason="page missing before navigation")
            try:
                # 'commit' gives control back as soon as the server answers and
                # the document starts loading. The loop below then implements
                # the requested 10 seconds *without observable progress*.
                page.goto(page_url, wait_until="commit", timeout=timeout_ms)
                return page
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not ext.is_browser_alive():
                    raise BrowserSessionClosedError("Chrome был закрыт во время навигации") from exc
                last_exc = exc
                race = is_navigation_race_error(exc)
                try:
                    self._reset_external_page(
                        ext,
                        reason=(
                            f"navigation race before retry | url={page_url}"
                            if race and attempt == 0
                            else f"navigation failure cleanup | url={page_url}"
                        ),
                    )
                except Exception as reset_exc:
                    raise RuntimeError(
                        f"navigation failed and page reset failed: {exc}; reset={reset_exc}"
                    ) from exc

                if race and attempt == 0:
                    self._log(f"[SOURCE_TOC_BATCH][PAGE-RETRY] url={page_url}")
                    continue
                break

        raise RuntimeError(
            f"navigation failed before commit within {commit_timeout_sec:.0f}s: {last_exc}"
        ) from last_exc

    def _fetch_html_external(
        self,
        *,
        ext: SafeManagerExternalChromeSession,
        page_url: str,
        wait_css: list[str],
        timeout_sec: int,
    ) -> str:
        """Fetch with one persistent Chrome and a site-owned readiness policy."""
        total_timeout = max(10, int(timeout_sec or 20))
        stall_timeout = 10.0
        site = get_site_runtime(page_url)
        page = self._navigate_external_page(
            ext=ext,
            page_url=page_url,
            commit_timeout_sec=stall_timeout,
        )

        wait_css = [str(x).strip() for x in (wait_css or []) if str(x).strip()]
        started = time.monotonic()
        normal_deadline = started + total_timeout
        verification_timeout = float(site.catalog_verification_timeout_sec())
        verification_first_seen_at: float | None = None
        verification_active_since: float | None = None
        watchdog = PageActivityWatchdog(stall_timeout_sec=stall_timeout)

        while True:
            if self._stop:
                raise RuntimeError("aborted")
            if not ext.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт во время ожидания страницы")

            try:
                html_now = page.content() or ""
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not ext.is_browser_alive():
                    raise BrowserSessionClosedError("Chrome был закрыт во время чтения страницы") from exc
                html_now = ""
            try:
                current_url = str(page.url or "")
            except Exception:
                current_url = ""
            try:
                current_title = str(page.title() or "")
            except Exception:
                current_title = ""

            now = time.monotonic()
            verification_active = site.looks_like_verification(
                html_now,
                page_title=current_title,
                page_url=current_url or page_url,
            )
            if verification_active:
                if verification_first_seen_at is None:
                    verification_first_seen_at = now
                    self._log(
                        f"[SOURCE_TOC_BATCH][CLOUDFLARE] detected; waiting up to "
                        f"{verification_timeout:.0f}s total | url={page_url}"
                    )
                if verification_active_since is None:
                    verification_active_since = now
                    if now > verification_first_seen_at:
                        self._log(
                            f"[SOURCE_TOC_BATCH][CLOUDFLARE] detected again; total cap is still "
                            f"{verification_timeout:.0f}s | url={page_url}"
                        )
                if now - verification_first_seen_at >= verification_timeout:
                    self._reset_external_page(
                        ext, reason=f"verify timeout after {verification_timeout:.0f}s total | url={page_url}"
                    )
                    raise SourceCatalogError(
                        "blocked",
                        f"verify/anti-bot did not clear within {verification_timeout:.0f}s total | url={page_url}",
                        blocked=True,
                        reason="cloudflare",
                    )
                page.wait_for_timeout(1000)
                continue

            if verification_active_since is not None:
                elapsed = now - verification_active_since
                self._log(
                    f"[SOURCE_TOC_BATCH][CLOUDFLARE] cleared after {elapsed:.0f}s | url={page_url}"
                )
                normal_deadline = now + total_timeout
                verification_active_since = None
                watchdog = PageActivityWatchdog(stall_timeout_sec=stall_timeout)

            if now >= normal_deadline:
                break

            network_marker = detect_browser_network_error(
                page_url=current_url,
                html_text=html_now,
            )
            if network_marker:
                self._reset_external_page(
                    ext, reason=f"browser network error: {network_marker} | url={page_url}"
                )
                raise RuntimeError(f"browser network error: {network_marker}")

            # Missing/deleted pages are a completed navigation, not a domain outage.
            if site.page_looks_missing(html_now, page_url=current_url or page_url):
                return html_now

            signature = (
                current_url,
                len(html_now),
                html_now[:160],
                html_now[-240:] if html_now else "",
            )
            if watchdog.observe(signature, now=now):
                self._reset_external_page(
                    ext, reason=f"page stalled for {stall_timeout:.0f}s | url={page_url}"
                )
                raise RuntimeError(
                    f"page stalled: no observable activity for {stall_timeout:.0f}s | url={page_url}"
                )

            decision = site.browser_readiness(
                page,
                page_url=current_url or page_url,
                html_text=html_now,
                wait_css=wait_css,
            )
            if decision.ready:
                if decision.settle_ms > 0:
                    page.wait_for_timeout(decision.settle_ms)
                return page.content()

            page.wait_for_timeout(decision.poll_ms)

        self._reset_external_page(ext, reason=f"page open timeout | url={page_url}")
        raise RuntimeError(f"page open timeout after {total_timeout}s | url={page_url}")


    def _collect_toc_entries_browser_aware(
        self,
        *,
        site,
        ext: SafeManagerExternalChromeSession,
        first_html: str,
        first_url: str,
        book_id: str,
        site_cfg: dict,
        timeout_sec: int,
    ):
        """Use a site's native browser pagination when it explicitly owns one."""
        if site.has_browser_toc_collector:
            page = ext.page
            if page is None or page.is_closed():
                raise BrowserSessionClosedError("Chrome page is unavailable for browser TOC collection")
            result = site.collect_toc_entries_browser(
                page,
                first_html,
                first_url=first_url,
                book_id=book_id,
                selectors=site_cfg.get("toc_selectors") or [],
                max_items=5000,
                timeout_sec=timeout_sec,
                stop_cb=lambda: bool(self._stop),
                log_fn=self._log,
            )
            if result is None:
                raise RuntimeError("browser TOC collector returned no result")
            return result

        return site.collect_toc_entries(
            first_html,
            first_url=first_url,
            book_id=book_id,
            fetch_html=lambda page_url: self._fetch_html_external(
                ext=ext,
                page_url=page_url,
                wait_css=site_cfg.get("toc_wait_css") or [],
                timeout_sec=timeout_sec,
            ),
            selectors=site_cfg.get("toc_selectors") or [],
            max_items=5000,
            log_fn=self._log,
        )

    def _process_job_without_navigation(
        self,
        *,
        db: ChineseProjectsDatabase,
        job: dict,
        mode: str,
        http_transport: SourceHttpTransport,
        ext: SafeManagerExternalChromeSession | None,
    ) -> dict:
        # Generic HTTP/BROWSER_FETCH path. Site-specific TOC behavior is resolved
        # through the code-owned module for the domain.
        project_id = int(job.get("project_id") or 0)
        domain = str(job.get("domain") or "").strip().lower()
        url_template = str(job.get("url_template") or "").strip()
        ext_id = str(job.get("external_book_id") or "").strip()
        timeout_sec = max(5, int(job.get("timeout_sec") or 20))
        if project_id <= 0 or not domain or not url_template or not ext_id:
            raise ValueError("Некорректная batch Source TOC задача")

        site = get_site_runtime(domain)
        site_profile = site.profile
        site_cfg = site.catalog_config(self._get_site_config(domain))
        book_url = url_template.format(id=ext_id)
        configured_toc_url = site.toc_url(ext_id)
        if configured_toc_url:
            toc_url = configured_toc_url
        elif site_profile is not None:
            # A selected single-book request already supplied a real book URL.
            # If the profile has no separate TOC URL, parse that page instead of
            # inventing a generic /book/{id}/index.html path.
            toc_url = book_url
        else:
            toc_url = self._build_toc_url(domain=domain, ext_id=ext_id)

        def fetch(url: str):
            if mode == HTTP_DIRECT:
                result = http_transport.fetch(url, timeout_sec=timeout_sec)
            elif mode == BROWSER_FETCH:
                if ext is None:
                    raise RuntimeError("BROWSER_FETCH requires external session")
                result = browser_context_fetch(ext, url, timeout_sec=timeout_sec)
            else:
                raise ValueError(f"Unsupported Source TOC transport: {mode}")
            if site.looks_like_verification(result.html, page_url=url):
                reason = "captcha" if "captcha" in result.html.lower() else "cloudflare"
                raise SourceCatalogError(
                    "blocked",
                    f"{mode} returned Cloudflare/verify page | url={url}",
                    blocked=True,
                    reason=reason,
                )
            return result

        probe_only = bool(job.get("probe_only"))
        toc_response = None
        toc_collection = None

        if site.toc_first and toc_url != book_url:
            toc_response = fetch(toc_url)
            toc_collection = site.collect_toc_entries(
                toc_response.html,
                first_url=toc_url,
                book_id=ext_id,
                fetch_html=lambda page_url: fetch(page_url).html,
                selectors=site_cfg.get("toc_selectors") or [],
                max_items=5000,
                log_fn=self._log,
            )
            if not toc_collection.entries:
                raise SourceCatalogError("empty_toc", f"{site.domain or domain}: TOC пуст")

        book_response = None
        parsed = None
        if toc_response is not None and site.toc_can_supply_metadata:
            parsed = parse_book_page(url=book_url, html_text=toc_response.html, final_url=book_url)
            if not parsed.exists or not str(parsed.cn_title or "").strip():
                saved = self._saved_metadata_for_valid_toc(
                    db=db,
                    job=job,
                    site=site,
                    domain=domain,
                    ext_id=ext_id,
                    book_url=book_url,
                    toc_count=len(toc_collection.entries if toc_collection is not None else []),
                )
                if saved is not None:
                    parsed = saved

        if parsed is None or not parsed.exists or not str(parsed.cn_title or "").strip():
            try:
                book_response = fetch(book_url)
                parsed = parse_book_page(
                    url=book_url,
                    html_text=book_response.html,
                    final_url=book_response.final_url or book_url,
                )
            except Exception as exc:
                valid_toc = bool(toc_collection is not None and toc_collection.entries)
                if not (valid_toc and site.allow_root_metadata_failure_with_valid_toc):
                    raise
                self._log(
                    f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] root metadata unavailable via {mode}; "
                    f"valid TOC is kept | {exc}"
                )

        if parsed is None or not parsed.exists or not str(parsed.cn_title or "").strip():
            raise RuntimeError("Не удалось распознать страницу исходной книги")

        if toc_collection is None:
            if toc_response is None:
                toc_response = book_response if toc_url == book_url and book_response is not None else fetch(toc_url)
            toc_collection = site.collect_toc_entries(
                toc_response.html,
                first_url=toc_url,
                book_id=ext_id,
                fetch_html=lambda page_url: fetch(page_url).html,
                selectors=site_cfg.get("toc_selectors") or [],
                max_items=5000,
                log_fn=self._log,
            )
        toc_entries = list(toc_collection.entries)
        if len(toc_collection.pages) > 1:
            self._log(
                f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] "
                f"pages={len(toc_collection.pages)} | entries={len(toc_entries)}"
            )

        chapter_count = len(toc_entries)
        expected_count = max(0, int(parsed.chapter_count or 0))
        dynamic_catalog = bool(site.dynamic_toc or (site_profile is None and site_cfg.get("has_loadmore")))
        if chapter_count <= 0:
            raise SourceCatalogError("empty_toc", "Source TOC пуст")
        if expected_count > 0 and chapter_count < expected_count:
            raise RuntimeError(f"Статический TOC неполный: {chapter_count}/{expected_count}")
        if dynamic_catalog and expected_count <= 0:
            raise RuntimeError("Полноту динамического TOC нельзя доказать без browser navigation")

        source_domain = parsed.domain or extract_domain(book_url) or domain
        source_book_url = parsed.book_url or book_url
        source_external_id = parsed.external_book_id or extract_external_book_id(book_url) or ext_id
        if probe_only:
            book_id = int(job.get("source_book_id") or 0)
            if book_id <= 0:
                raise ValueError("probe_only requires source_book_id")
        else:
            book_id, _created, chapter_count = self._persist_verified_toc(
                db=db,
                parsed=parsed,
                toc_entries=toc_entries,
                toc_url=toc_url,
                source_domain=source_domain,
                source_book_url=source_book_url,
                source_external_id=str(source_external_id),
            )
            db.replace_book_tags(
                book_id=book_id,
                tags=list(getattr(parsed, "tags", []) or []),
                normalize_fn=normalize_tag_text,
            )
        result = {
            "project_id": project_id,
            "project_source_id": int(job.get("project_source_id") or 0),
            "book_id": int(book_id),
            "toc_count": int(chapter_count),
            "source_url": str(job.get("source_url") or source_book_url).strip(),
            "book_url": source_book_url,
            "domain": source_domain,
            "external_book_id": str(source_external_id),
            "chrome_exe": str(job.get("chrome_exe") or "").strip(),
            "profile_dir": str(job.get("profile_dir") or "").strip(),
            "transport_mode": mode,
            "probe_only": probe_only,
        }
        if probe_only:
            result["toc_entries"] = [dict(item) for item in toc_entries]
            result["toc_source_url"] = toc_url
        return result

    def _process_job_browser_nav(
        self,
        *,
        db: ChineseProjectsDatabase,
        ext: SafeManagerExternalChromeSession,
        job: dict,
        domain_health: DomainOpenHealth | None = None,
    ) -> dict:
        # Browser fallback uses the same site runtime as HTTP/BROWSER_FETCH.
        project_id = int(job.get("project_id") or 0)
        domain = str(job.get("domain") or "").strip().lower()
        url_template = str(job.get("url_template") or "").strip()
        ext_id = str(job.get("external_book_id") or "").strip()
        timeout_sec = max(5, int(job.get("timeout_sec") or 20))
        if project_id <= 0 or not domain or not url_template or not ext_id:
            raise ValueError("Некорректная batch Source TOC задача")

        site = get_site_runtime(domain)
        site_profile = site.profile
        site_cfg = site.catalog_config(self._get_site_config(domain))
        book_url = url_template.format(id=ext_id)
        configured_toc_url = site.toc_url(ext_id)
        if configured_toc_url:
            toc_url = configured_toc_url
        elif site_profile is not None:
            toc_url = book_url
        else:
            toc_url = self._build_toc_url(domain=domain, ext_id=ext_id)
        self._log(f"[SOURCE_TOC_BATCH] open | project={project_id} | {book_url}")

        probe_only = bool(job.get("probe_only"))
        toc_html_first = ""
        toc_collection = None
        if site.toc_first and toc_url != book_url:
            self._log(f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] toc-first | project={project_id} | {toc_url}")
            try:
                toc_html_first = self._fetch_html_external(
                    ext=ext,
                    page_url=toc_url,
                    wait_css=site_cfg.get("toc_wait_css") or [],
                    timeout_sec=timeout_sec,
                )
            except BrowserSessionClosedError:
                raise
            except Exception as exc:
                raise SourceDomainOpenError(domain, toc_url, str(exc)) from exc
            toc_collection = self._collect_toc_entries_browser_aware(
                site=site,
                ext=ext,
                first_html=toc_html_first,
                first_url=toc_url,
                book_id=ext_id,
                site_cfg=site_cfg,
                timeout_sec=timeout_sec,
            )
            if not toc_collection.entries:
                raise SourceCatalogError("empty_toc", f"{site.domain or domain}: TOC пуст")

        book_html = ""
        parsed = None
        if toc_html_first and site.toc_can_supply_metadata:
            parsed = parse_book_page(url=book_url, html_text=toc_html_first, final_url=book_url)
            if not parsed.exists or not str(parsed.cn_title or "").strip():
                saved = self._saved_metadata_for_valid_toc(
                    db=db,
                    job=job,
                    site=site,
                    domain=domain,
                    ext_id=ext_id,
                    book_url=book_url,
                    toc_count=len(toc_collection.entries if toc_collection is not None else []),
                )
                if saved is not None:
                    parsed = saved

        if parsed is None or not parsed.exists or not str(parsed.cn_title or "").strip():
            try:
                book_html = self._fetch_html_external(
                    ext=ext,
                    page_url=book_url,
                    wait_css=site_cfg.get("book_wait_css") or [],
                    timeout_sec=timeout_sec,
                )
                parsed = parse_book_page(url=book_url, html_text=book_html, final_url=book_url)
            except BrowserSessionClosedError:
                raise
            except Exception as exc:
                valid_toc = bool(toc_collection is not None and toc_collection.entries)
                if not (valid_toc and site.allow_root_metadata_failure_with_valid_toc):
                    raise SourceDomainOpenError(domain, book_url, str(exc)) from exc
                self._log(
                    f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] root metadata unavailable in browser; "
                    f"valid TOC is kept | {exc}"
                )

        if parsed is None or not parsed.exists or not str(parsed.cn_title or "").strip():
            raise RuntimeError("Не удалось распознать страницу исходной книги")
        if domain_health is not None:
            domain_health.record_success(domain)
        self._small_delay(0.6, 1.4)

        if toc_collection is None:
            self._log(f"[SOURCE_TOC_BATCH] toc | project={project_id} | {toc_url}")
            if toc_url == book_url and book_html:
                toc_html = book_html
            else:
                try:
                    toc_html = self._fetch_html_external(
                        ext=ext,
                        page_url=toc_url,
                        wait_css=site_cfg.get("toc_wait_css") or [],
                        timeout_sec=timeout_sec,
                    )
                except BrowserSessionClosedError:
                    raise
                except Exception as exc:
                    raise SourceDomainOpenError(domain, toc_url, str(exc)) from exc
                self._small_delay(0.3, 0.8)

            page = ext.page
            if page is not None and not page.is_closed() and site.has_browser_toc_expansion:
                site.expand_toc(
                    page,
                    book_id=ext_id,
                    expected_count=int(parsed.chapter_count or 0),
                    timeout_sec=timeout_sec,
                    stop_cb=lambda: bool(self._stop),
                    click_fn=self._click_locator_best_effort,
                    log_fn=self._log,
                )
                toc_html = page.content() or toc_html
            elif site_profile is None and site_cfg.get("has_loadmore"):
                self._expand_toc_if_needed(ext=ext)
                page = ext.page
                toc_html = page.content() if page is not None and not page.is_closed() else toc_html

            toc_collection = self._collect_toc_entries_browser_aware(
                site=site,
                ext=ext,
                first_html=toc_html,
                first_url=toc_url,
                book_id=ext_id,
                site_cfg=site_cfg,
                timeout_sec=timeout_sec,
            )

        toc_entries = list(toc_collection.entries)
        if len(toc_collection.pages) > 1:
            self._log(
                f"[SOURCE_TOC_BATCH][{(site.domain or domain).upper()}] "
                f"pages={len(toc_collection.pages)} | entries={len(toc_entries)}"
            )
        chapter_count = len(toc_entries)
        if chapter_count <= 0:
            raise SourceCatalogError("empty_toc", "Source TOC пуст")

        source_domain = parsed.domain or extract_domain(book_url) or domain
        source_book_url = parsed.book_url or book_url
        source_external_id = parsed.external_book_id or extract_external_book_id(book_url) or str(ext_id)
        if probe_only:
            if not toc_entries:
                raise RuntimeError("Source TOC probe returned no entries")
            book_id = int(job.get("source_book_id") or 0)
            if book_id <= 0:
                raise ValueError("probe_only requires source_book_id")
        else:
            book_id, _created, chapter_count = self._persist_verified_toc(
                db=db,
                parsed=parsed,
                toc_entries=toc_entries,
                toc_url=toc_url,
                source_domain=source_domain,
                source_book_url=source_book_url,
                source_external_id=str(source_external_id),
            )
            db.replace_book_tags(
                book_id=book_id,
                tags=list(getattr(parsed, "tags", []) or []),
                normalize_fn=normalize_tag_text,
            )

        result = {
            "project_id": project_id,
            "project_source_id": int(job.get("project_source_id") or 0),
            "book_id": int(book_id),
            "toc_count": int(chapter_count),
            "source_url": str(job.get("source_url") or source_book_url).strip(),
            "book_url": source_book_url,
            "domain": source_domain,
            "external_book_id": str(source_external_id),
            "chrome_exe": str(job.get("chrome_exe") or "").strip(),
            "profile_dir": str(job.get("profile_dir") or "").strip(),
            "transport_mode": BROWSER_NAV,
            "probe_only": probe_only,
        }
        if probe_only:
            result["toc_entries"] = [dict(item) for item in toc_entries]
            result["toc_source_url"] = toc_url
        return result

