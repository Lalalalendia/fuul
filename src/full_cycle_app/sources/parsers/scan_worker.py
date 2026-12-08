from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import pyqtSlot

from full_cycle_app.sources.china.worker import ChinaBooksScanWorker, ManagerExternalChromeSession

from .site_runtime import get_site_runtime

from .browser_session import (
    BrowserSessionClosedError,
    is_browser_session_closed_error,
    is_external_browser_alive,
    terminate_external_browser_process,
)


class SourceCatalogScanWorker(ChinaBooksScanWorker):
    def __init__(self, db_path: str | Path, parent=None):
        # Создаёт catalog worker с runtime-профилем текущего сайта.
        super().__init__(db_path, parent=parent)
        self._active_external_session = None

    def stop(self) -> None:
        self._stop = True
        if self._active_external_session is not None:
            terminate_external_browser_process(self._active_external_session)
        self._log("[CHINA_SCAN] stop requested")

    @pyqtSlot(object)
    def run(self, payload: object) -> None:
        # All built-in sites now use the same profile/runtime path.  Any custom
        # parsing/expansion hook lives in builtin_sites/site_<domain>.py.
        try:
            super().run(payload)
        finally:
            self._active_external_session = None

    def _fetch_html_external(
        self,
        *,
        ext: ManagerExternalChromeSession,
        page_url: str,
        wait_css: list[str],
        timeout_sec: int,
    ) -> str:
        """Use the site-owned page policy plus fatal browser-loss detection."""
        self._active_external_session = ext
        page = ext.page
        if page is None or not is_external_browser_alive(ext):
            self._stop = True
            raise BrowserSessionClosedError("Chrome был закрыт")

        site = get_site_runtime(page_url)
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=max(10, int(timeout_sec)) * 1000)
        except Exception as exc:
            if is_browser_session_closed_error(exc) or not is_external_browser_alive(ext):
                self._stop = True
                raise BrowserSessionClosedError("Chrome был закрыт во время навигации") from exc
            raise

        normal_timeout = max(5, int(timeout_sec))
        normal_deadline = time.monotonic() + normal_timeout
        verification_started: float | None = None

        while True:
            if self._stop:
                raise RuntimeError("aborted")
            if not is_external_browser_alive(ext):
                self._stop = True
                raise BrowserSessionClosedError("Chrome был закрыт во время ожидания страницы")

            try:
                html_now = page.content() or ""
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not is_external_browser_alive(ext):
                    self._stop = True
                    raise BrowserSessionClosedError("Chrome был закрыт во время чтения страницы") from exc
                html_now = ""

            if site.page_looks_missing(html_now, page_url=page_url):
                return html_now

            now = time.monotonic()
            try:
                page_title = str(page.title() or "")
            except Exception:
                page_title = ""
            if site.looks_like_verification(html_now, page_title=page_title, page_url=page_url):
                if verification_started is None:
                    verification_started = now
                    self._log(f"[CHINA_SCAN] verify/anti-bot detected; waiting up to 300s | url={page_url}")
                if now - verification_started >= 300.0:
                    raise RuntimeError(f"verify/anti-bot did not clear within 300s | url={page_url}")
                try:
                    page.wait_for_timeout(1000)
                except Exception as exc:
                    if is_browser_session_closed_error(exc) or not is_external_browser_alive(ext):
                        self._stop = True
                        raise BrowserSessionClosedError("Chrome был закрыт") from exc
                    raise
                continue

            if verification_started is not None:
                self._log(f"[CHINA_SCAN] verify/anti-bot cleared | url={page_url}")
                verification_started = None
                normal_deadline = now + normal_timeout

            if now >= normal_deadline:
                self._log(f"[CHINA_SCAN] wait timeout {timeout_sec}s | url={page_url}")
                return page.content()

            decision = site.browser_readiness(
                page,
                page_url=page_url,
                html_text=html_now,
                wait_css=wait_css,
            )
            if decision.ready:
                if decision.settle_ms > 0:
                    try:
                        page.wait_for_timeout(decision.settle_ms)
                    except Exception as exc:
                        if is_browser_session_closed_error(exc) or not is_external_browser_alive(ext):
                            self._stop = True
                            raise BrowserSessionClosedError("Chrome был закрыт") from exc
                        raise
                return page.content()

            try:
                page.wait_for_timeout(decision.poll_ms)
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not is_external_browser_alive(ext):
                    self._stop = True
                    raise BrowserSessionClosedError("Chrome был закрыт") from exc
                raise
