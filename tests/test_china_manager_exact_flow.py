from __future__ import annotations

from dataclasses import dataclass

import pytest

from full_cycle_app.sources.china import china_manager_exact
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


@dataclass
class _Selectors:
    content_css: list[str]
    remove_css: list[str]


class _FakePage:
    def __init__(self):
        self.calls: list[tuple[str, int, str]] = []
        self.waits: list[tuple[str, int]] = []
        self.attempts: dict[str, int] = {}
        self.current_url = ""

    def goto(self, url: str, *, timeout: int, wait_until: str):
        self.calls.append((url, timeout, wait_until))
        self.current_url = url
        self.attempts[url] = self.attempts.get(url, 0) + 1
        return None

    def wait_for_selector(self, css: str, *, timeout: int):
        self.waits.append((css, timeout))
        return None

    def content(self) -> str:
        # Chapter 2 gets a verification-like shell on its first attempt.  The
        # preserved ChinaManager code does not enter a special 45s wait: it
        # simply fails this chapter, slows down, walks chapter 3, then retries 2.
        if self.current_url == "https://101kks.com/txt/1/2.html" and self.attempts.get(self.current_url) == 1:
            return "<html><title>Just a moment...</title><body><div>cf-challenge</div></body></html>"
        body = ("正文内容" * 80) + self.current_url
        return f"<html><body><div id='txtcontent'>{body}</div></body></html>"


class _Session:
    def __init__(self, page):
        self.page = page


def test_exact_china_manager_walk_keeps_original_navigation_and_pacing(monkeypatch):
    page = _FakePage()
    sleeps: list[float] = []
    monkeypatch.setattr(china_manager_exact.time, "sleep", lambda value: sleeps.append(float(value)))

    entries = [
        {"chapter_title": "第1章", "chapter_url": "https://101kks.com/txt/1/1.html"},
        {"chapter_title": "第2章", "chapter_url": "https://101kks.com/txt/1/2.html"},
        {"chapter_title": "第3章", "chapter_url": "https://101kks.com/txt/1/3.html"},
    ]
    logs: list[str] = []

    result = china_manager_exact.parse_china_text_china_manager_exact(
        entries=entries,
        selectors=_Selectors(content_css=["#txtcontent"], remove_css=[]),
        external_session=_Session(page),
        stop_flag=lambda: False,
        log_fn=logs.append,
    )

    assert [call[0] for call in page.calls] == [
        "https://101kks.com/txt/1/1.html",
        "https://101kks.com/txt/1/2.html",
        "https://101kks.com/txt/1/3.html",
        "https://101kks.com/txt/1/2.html",
    ]
    assert all(timeout == 30000 for _, timeout, _ in page.calls)
    assert all(wait_until == "domcontentloaded" for _, _, wait_until in page.calls)
    assert page.waits == [("#txtcontent", 5000)] * 4

    # Literal ChinaManager pacing: pass 1 base=.8; failure adds +1 dynamic;
    # success removes it; 3s between passes; pass 2 base rounds to 1.4.
    assert sleeps == pytest.approx([0.8, 1.8, 0.8, 3.0, 1.4])
    assert result["error_count"] == 0
    assert len(result["pages"]) == 3
    assert any("Не удалось собрать" in line and "第2章" in line for line in logs)
    assert any("НАЧАЛО ПРОХОДА 2/30" in line for line in logs)
    assert not any("waiting up to 45" in line.lower() for line in logs)


def test_related_family_uses_exact_china_manager_text_flow():
    for domain in ("101kks.com", "101kanshu.com", "twkan.com", "twbook.cc"):
        runtime = get_site_runtime(domain)
        assert runtime.china_manager_exact_text_flow is True
        assert runtime.chapter_transport_order(requested_mode="auto") == ("BROWSER_NAV",)

    assert get_site_runtime("greatlyname.com").china_manager_exact_text_flow is False
