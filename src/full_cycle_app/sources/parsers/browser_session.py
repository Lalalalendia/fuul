from __future__ import annotations

import os
import subprocess
import time

from full_cycle_app.sources.china.worker import ManagerExternalChromeSession
from full_cycle_app.common.performance import profiled_page_goto


class BrowserSessionClosedError(RuntimeError):
    """Fatal loss of the user-visible Chrome session."""


_BROWSER_CLOSED_MARKERS = (
    "target page, context or browser has been closed",
    "browser has been closed",
    "page has been closed",
    "targetclosederror",
    "connection closed while reading from the driver",
    "browser closed",
    "context closed",
)


def is_browser_session_closed_error(error: object) -> bool:
    text = str(error or "").strip().lower()
    return any(marker in text for marker in _BROWSER_CLOSED_MARKERS)


def is_external_browser_alive(session) -> bool:
    proc = getattr(session, "_chrome_proc", None)
    if proc is None or proc.poll() is not None:
        return False
    page = getattr(session, "_page", None)
    try:
        return bool(page is not None and not page.is_closed())
    except Exception:
        return False


def terminate_external_browser_process(session) -> None:
    """Terminate Chrome and its children for managed external sessions."""
    proc = getattr(session, "_chrome_proc", None)
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class _BrowserAwarePage:
    """Tiny proxy that converts Playwright TargetClosed into a fatal full-cycle error."""

    def __init__(self, session, page):
        self._session = session
        self._page = page

    def __getattr__(self, name):
        if not self._session.is_browser_alive():
            raise BrowserSessionClosedError("Chrome был закрыт")
        try:
            attr = getattr(self._page, name)
        except Exception as exc:
            if is_browser_session_closed_error(exc) or not self._session.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт во время чтения page property") from exc
            raise
        if not callable(attr):
            return attr

        def _call(*args, **kwargs):
            if not self._session.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт")
            try:
                if name == "goto" and args:
                    return profiled_page_goto(
                        self._page,
                        args[0],
                        *args[1:],
                        operation="source.chrome.goto",
                        **kwargs,
                    )
                return attr(*args, **kwargs)
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not self._session.is_browser_alive():
                    raise BrowserSessionClosedError("Chrome был закрыт во время browser operation") from exc
                raise

        return _call


class SafeManagerExternalChromeSession(ManagerExternalChromeSession):
    """Application wrapper around the shared Chrome session.

    It adds only lifecycle guarantees: browser-loss detection and process-tree
    termination. Parsing/navigation behavior stays untouched.
    """

    @property
    def page(self):
        raw = getattr(self, "_page", None)
        return _BrowserAwarePage(self, raw) if raw is not None else None

    def is_browser_alive(self) -> bool:
        return is_external_browser_alive(self)

    def terminate_browser_process(self) -> None:
        """Kill the owned Chrome process tree without touching Playwright objects."""
        terminate_external_browser_process(self)

    def goto_get_html_wait(
        self,
        page_url: str,
        ui_log_fn,
        wait_css_list,
        timeout_sec: int = 90,
        abort_event=None,
        abort_cb=None,
    ) -> str:
        """Compatible wait with immediate abort when Chrome disappears."""
        page = getattr(self, "_page", None)
        if page is None or not self.is_browser_alive():
            raise BrowserSessionClosedError("Chrome был закрыт")
        ui_log_fn = ui_log_fn or (lambda _message: None)

        def _is_aborted() -> bool:
            try:
                if abort_event is not None and abort_event.is_set():
                    return True
            except Exception:
                pass
            try:
                return bool(abort_cb and abort_cb())
            except Exception:
                return False

        try:
            profiled_page_goto(page, page_url, wait_until="domcontentloaded", timeout=max(10, int(timeout_sec)) * 1000, operation="source.session.goto")
        except Exception as exc:
            if is_browser_session_closed_error(exc) or not self.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт во время навигации") from exc
            raise

        started = time.monotonic()
        wait_css = [str(value).strip() for value in (wait_css_list or []) if str(value).strip()]
        while time.monotonic() - started < max(5, int(timeout_sec)):
            if _is_aborted():
                raise RuntimeError("aborted")
            if not self.is_browser_alive():
                raise BrowserSessionClosedError("Chrome был закрыт во время ожидания страницы")
            for css in wait_css:
                try:
                    locator = page.locator(css).first
                    if locator.count() > 0 and locator.is_visible():
                        page.wait_for_timeout(500)
                        return page.content()
                except Exception as exc:
                    if is_browser_session_closed_error(exc) or not self.is_browser_alive():
                        raise BrowserSessionClosedError("Chrome был закрыт во время ожидания селектора") from exc
                    continue

            try:
                page.wait_for_timeout(300)
            except Exception as exc:
                if is_browser_session_closed_error(exc) or not self.is_browser_alive():
                    raise BrowserSessionClosedError("Chrome был закрыт во время ожидания страницы") from exc
                time.sleep(0.3)

        ui_log_fn(f"[CHINA_TEXT] wait timeout {timeout_sec}s | url={page_url}")
        return page.content()

    def close(self):
        # Kill the whole Chrome tree first; existing close then safely tears down CDP/Playwright.
        if not bool(getattr(self, "keep_browser_open", False)):
            self.terminate_browser_process()
        super().close()
