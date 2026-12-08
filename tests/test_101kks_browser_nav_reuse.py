from __future__ import annotations

import pytest

from full_cycle_app.sources.china import continuous
from full_cycle_app.sources.parsers.chapter_pipeline import build_chapter_execution_plan


URL = "https://101kks.com/txt/42031/14501492.html"
TITLE = "第150章 十二年"
BODY = "正文" * 400


class _Locator:
    def __init__(self, text: str = BODY) -> None:
        self._text = text

    def count(self) -> int:
        return 1

    def is_visible(self) -> bool:
        return True

    def inner_text(self) -> str:
        return self._text


class _Page:
    def __init__(self, html: str, *, url: str = URL) -> None:
        self.url = url
        self.html = html
        self.goto_calls: list[str] = []

    def title(self) -> str:
        marker = "<title>"
        if marker in self.html.lower():
            lower = self.html.lower()
            start = lower.find(marker) + len(marker)
            end = lower.find("</title>", start)
            if end > start:
                return self.html[start:end]
        return TITLE

    def content(self) -> str:
        return self.html

    def locator(self, css: str):
        assert css == "#txtcontent"
        return _Locator(BODY if "txtcontent" in self.html else "")

    def query_selector(self, css: str):
        assert css == "#txtcontent"
        if "txtcontent" not in self.html:
            return None
        return _Locator(BODY)

    def wait_for_timeout(self, _ms: int) -> None:
        return None

    def goto(self, url: str, **_kwargs):
        self.goto_calls.append(url)
        raise AssertionError("same chapter must be reused instead of re-navigation")


class _Session:
    def __init__(self, page: _Page) -> None:
        self.page = page


def _ready_html() -> str:
    return f"<html><body><h1>{TITLE}</h1><div id='txtcontent'>{BODY}</div></body></html>"


def test_101kks_profile_uses_browser_only_for_exact_china_manager_flow() -> None:
    plan = build_chapter_execution_plan(URL)
    assert plan.transport_order == ("BROWSER_NAV",)
    assert plan.browser_timeout_sec == 45


def test_browser_nav_reuses_already_open_first_chapter(monkeypatch) -> None:
    page = _Page(_ready_html())
    logs: list[str] = []
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)

    result = continuous.parse_china_text_continuous(
        entries=[{"chapter_index": 150, "chapter_title": TITLE, "chapter_url": URL}],
        selectors=None,
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=logs.append,
    )

    assert result["error_count"] == 0
    assert len(result["pages"]) == 1
    assert "正文" * 100 in result["pages"][0]
    assert page.goto_calls == []
    assert any("reuse current chapter page" in line for line in logs)
    assert any("chapter page ready" in line for line in logs)


def test_verification_on_already_open_chapter_is_deferred_without_reload(monkeypatch) -> None:
    page = _Page("<html><head><title>Just a moment...</title></head><body><div class='cf-challenge'>Checking</div></body></html>")
    logs: list[str] = []
    waits: list[int] = []

    def _must_not_wait(*_args, **_kwargs):
        waits.append(1)
        raise AssertionError("101-family verification must defer the chapter instead of waiting")

    monkeypatch.setattr(continuous, "wait_for_cf_or_content_playwright", _must_not_wait)
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)

    result = continuous.parse_china_text_continuous(
        entries=[{"chapter_index": 150, "chapter_title": TITLE, "chapter_url": URL}],
        selectors=None,
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=logs.append,
    )

    assert result["error_count"] == 1
    assert waits == []
    assert page.goto_calls == []
    assert any("defer current chapter and continue" in line for line in logs)


def test_verification_redirect_on_same_chapter_path_is_not_restarted(monkeypatch) -> None:
    challenge_url = URL + "?__cf_chl_rt_tk=test-token"
    page = _Page(
        "<html><head><title>Just a moment...</title></head><body><div class='cf-challenge'>Checking</div></body></html>",
        url=challenge_url,
    )
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)

    result = continuous.parse_china_text_continuous(
        entries=[{"chapter_index": 150, "chapter_title": TITLE, "chapter_url": URL}],
        selectors=None,
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=lambda _message: None,
    )

    assert result["error_count"] == 1
    assert page.goto_calls == []


class _FamilyWalkPage(_Page):
    def __init__(self, first_url: str, ready_urls: set[str], blocked_urls: set[str]) -> None:
        super().__init__(_ready_html(), url=first_url)
        self.ready_urls = set(ready_urls)
        self.blocked_urls = set(blocked_urls)

    def goto(self, url: str, **_kwargs):
        self.goto_calls.append(url)
        self.url = url
        if url in self.blocked_urls:
            self.url = url + "?__cf_chl_rt_tk=test-token"
            self.html = "<html><head><title>Just a moment...</title></head><body><div class='cf-challenge'>Checking</div></body></html>"
        else:
            self.html = _ready_html()
        return type("_Response", (), {"status": 200})()


def test_cloudflare_on_one_101kks_chapter_does_not_stop_later_chapters(monkeypatch) -> None:
    url1 = "https://101kks.com/txt/9829/7170856.html"
    url2 = "https://101kks.com/txt/9829/7170859.html"
    url3 = "https://101kks.com/txt/9829/7170862.html"
    page = _FamilyWalkPage(url1, ready_urls={url1, url3}, blocked_urls={url2})
    logs: list[str] = []
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        continuous,
        "wait_for_cf_or_content_playwright",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("family skip policy must not wait")),
    )

    result = continuous.parse_china_text_continuous(
        entries=[
            {"chapter_index": 268, "chapter_title": "第268章", "chapter_url": url1},
            {"chapter_index": 269, "chapter_title": "第269章", "chapter_url": url2},
            {"chapter_index": 270, "chapter_title": "第270章", "chapter_url": url3},
        ],
        selectors=None,
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=logs.append,
    )

    assert result["error_count"] == 1
    assert url2 in page.goto_calls
    assert url3 in page.goto_calls
    assert any("previous chapter is still on verification; navigate next target" in line for line in logs)
    assert any("chapter page ready" in line and url3 in line for line in logs)


def test_101_family_profiles_use_skip_verification_policy() -> None:
    urls = [
        "https://101kks.com/txt/1/2.html",
        "https://101kanshu.com/txt/1/2.html",
        "https://twkan.com/txt/1/2.html",
        "https://www.twbook.cc/123/456.html",
    ]
    for url in urls:
        plan = build_chapter_execution_plan(url)
        assert plan.site.chapter_verification_policy() == "skip"


def test_real_101kks_content_beats_benign_cloudflare_marker(monkeypatch) -> None:
    html = (
        f"<html><head><script>window.cdn='cloudflare';</script></head>"
        f"<body><h1>{TITLE}</h1><div id='txtcontent'>{BODY}</div></body></html>"
    )
    page = _Page(html)
    waits: list[int] = []

    def _must_not_wait(*_args, **_kwargs):
        waits.append(1)
        raise AssertionError("real chapter content must win over a benign Cloudflare string")

    monkeypatch.setattr(continuous, "wait_for_cf_or_content_playwright", _must_not_wait)
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)

    result = continuous.parse_china_text_continuous(
        entries=[{"chapter_index": 150, "chapter_title": TITLE, "chapter_url": URL}],
        selectors=None,
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=lambda _message: None,
    )

    assert result["error_count"] == 0
    assert waits == []


def test_101kks_runtime_does_not_call_plain_cloudflare_string_a_challenge() -> None:
    plan = build_chapter_execution_plan(URL)
    html = f"<html><script>var provider='cloudflare';</script><div id='txtcontent'>{BODY}</div></html>"
    assert plan.site.looks_like_verification(html, page_title=TITLE, page_url=URL) is False


def test_101kks_runtime_detects_real_challenge_without_content() -> None:
    plan = build_chapter_execution_plan(URL)
    html = "<html><title>Just a moment...</title><body><div class='cf-challenge'>Checking</div></body></html>"
    assert plan.site.looks_like_verification(html, page_title="Just a moment...", page_url=URL) is True
