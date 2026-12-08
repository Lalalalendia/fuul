from __future__ import annotations

import sys
import types

import pytest


class _Signal:
    def emit(self, *_args, **_kwargs) -> None:
        return None


class _QObject:
    def __init__(self, *_args, **_kwargs) -> None:
        pass


def _pyqt_signal(*_args, **_kwargs):
    return _Signal()


def _pyqt_slot(*_args, **_kwargs):
    def decorate(fn):
        return fn
    return decorate


try:
    import PyQt6.QtCore  # noqa: F401
except ModuleNotFoundError:
    pyqt6 = types.ModuleType("PyQt6")
    qtcore = types.ModuleType("PyQt6.QtCore")
    qtcore.QObject = _QObject
    qtcore.pyqtSignal = _pyqt_signal
    qtcore.pyqtSlot = _pyqt_slot
    pyqt6.QtCore = qtcore
    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtCore"] = qtcore

from full_cycle_app.sources.parsers import batch_catalog_worker as batch_module
from full_cycle_app.sources.parsers import browser as browser_module
from full_cycle_app.sources.parsers.batch_catalog_worker import SourceCatalogBatchWorker


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def monotonic(self) -> float:
        return self.value

    def time(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += float(seconds)


class _EmptyLocator:
    @property
    def first(self):
        return self

    def count(self) -> int:
        return 0

    def is_visible(self) -> bool:
        return False


class _CatalogPage:
    def __init__(self, clock: _Clock, *, clear_at: float | None) -> None:
        self.clock = clock
        self.clear_at = clear_at
        self.url = "https://www.qidiy.com/book/110839/"

    def is_closed(self) -> bool:
        return False

    def _blocked(self) -> bool:
        return self.clear_at is None or self.clock.value < self.clear_at

    def content(self) -> str:
        if self._blocked():
            return "<html><head><title>Just a moment...</title></head><body><h1>Just a moment...</h1><div>/cdn-cgi/challenge-platform</div></body></html>"
        return "<html><head><title>Book</title></head><body><div class='detail-box'><div class='info'><h1>Book</h1></div></div></body></html>"

    def title(self) -> str:
        return "Just a moment..." if self._blocked() else "Book"

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.clock.value += float(milliseconds) / 1000.0

    def locator(self, _css: str) -> _EmptyLocator:
        return _EmptyLocator()


class _ExternalSession:
    def __init__(self, page) -> None:
        self.page = page

    def is_browser_alive(self) -> bool:
        return True


def test_catalog_browser_waits_through_cloudflare_instead_of_accepting_challenge_h1(tmp_path, monkeypatch) -> None:
    clock = _Clock()
    page = _CatalogPage(clock, clear_at=12.0)
    ext = _ExternalSession(page)
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    logs: list[str] = []
    worker._log = logs.append

    monkeypatch.setattr(batch_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(batch_module.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(worker, "_navigate_external_page", lambda **_kwargs: page)

    html = worker._fetch_html_external(
        ext=ext,
        page_url=page.url,
        wait_css=[".detail-box .info h1"],
        timeout_sec=20,
    )

    assert "<h1>Book</h1>" in html
    assert clock.value >= 12.0
    assert any("[CLOUDFLARE] detected" in line for line in logs)
    assert any("[CLOUDFLARE] cleared" in line for line in logs)


def test_catalog_cloudflare_wait_uses_short_batch_profile_cap(tmp_path, monkeypatch) -> None:
    clock = _Clock()
    page = _CatalogPage(clock, clear_at=None)
    ext = _ExternalSession(page)
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")

    monkeypatch.setattr(batch_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(worker, "_navigate_external_page", lambda **_kwargs: page)
    monkeypatch.setattr(worker, "_reset_external_page", lambda *_args, **_kwargs: page)

    with pytest.raises(RuntimeError, match="45s") as exc_info:
        worker._fetch_html_external(
            ext=ext,
            page_url=page.url,
            wait_css=[".detail-box .info h1"],
            timeout_sec=20,
        )

    assert getattr(exc_info.value, "blocked", False) is True
    assert getattr(exc_info.value, "reason", "") == "cloudflare"
    assert 45.0 <= clock.value < 60.0


class _TextElement:
    def inner_text(self) -> str:
        return "chapter body"


class _ChapterPage:
    def __init__(self, clock: _Clock, *, clear_at: float) -> None:
        self.clock = clock
        self.clear_at = clear_at

    def _blocked(self) -> bool:
        return self.clock.value < self.clear_at

    def title(self) -> str:
        return "Just a moment..." if self._blocked() else "Chapter"

    def content(self) -> str:
        if self._blocked():
            return "<html><body>/cdn-cgi/challenge-platform</body></html>"
        return "<html><body><div id='content'>chapter body</div></body></html>"

    def query_selector(self, css: str):
        if css == "#content" and not self._blocked():
            return _TextElement()
        return None


def test_chapter_content_wait_extends_only_while_cloudflare_is_active(monkeypatch) -> None:
    clock = _Clock()
    page = _ChapterPage(clock, clear_at=45.0)

    monkeypatch.setattr(browser_module.time, "time", clock.time)
    monkeypatch.setattr(browser_module.time, "sleep", clock.sleep)

    ok = browser_module.wait_for_cf_or_content_playwright(
        page,
        ui_log_fn=lambda _message: None,
        content_css_list=["#content"],
        timeout_sec=10,
        poll_sec=1.0,
    )

    assert ok is True
    assert clock.value >= 45.0


class _FalseContentChallengePage:
    def __init__(self, clock: _Clock, *, clear_at: float) -> None:
        self.clock = clock
        self.clear_at = clear_at
        self.url = "https://ttks.tw/novel/chapters/example/1.html"

    def _blocked(self) -> bool:
        return self.clock.value < self.clear_at

    def title(self) -> str:
        return "Just a moment..." if self._blocked() else "第1章"

    def content(self) -> str:
        if self._blocked():
            return "<html><title>Just a moment...</title><div class='content'><p>Verify you are human</p></div><script src='/cdn-cgi/challenge-platform/x.js'></script></html>"
        return "<html><h1>第1章</h1><div class='content'><p>真正正文內容已經出現。</p><p>第二段真正正文內容。</p></div></html>"

    def query_selector(self, css: str):
        # This deliberately reproduces the old bug: the challenge itself has a
        # non-empty .content paragraph, so selector-only readiness is wrong.
        if css in {".content", ".content > p", ".content p"}:
            return _TextElement()
        return None


def test_cloudflare_wait_content_callback_overrides_false_positive_content_selector(monkeypatch) -> None:
    clock = _Clock()
    page = _FalseContentChallengePage(clock, clear_at=6.0)

    monkeypatch.setattr(browser_module.time, "time", clock.time)
    monkeypatch.setattr(browser_module.time, "sleep", clock.sleep)

    ok = browser_module.wait_for_cf_or_content_playwright(
        page,
        ui_log_fn=lambda _message: None,
        content_css_list=[".content"],
        timeout_sec=10,
        poll_sec=1.0,
        verification_timeout_sec=20,
        content_ready_cb=lambda: not page._blocked(),
    )

    assert ok is True
    assert clock.value >= 6.0
