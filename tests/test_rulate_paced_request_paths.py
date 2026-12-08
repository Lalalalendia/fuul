"""Rulate 429 detection is applied at every explicit network boundary."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtCore")
from full_cycle_app.rulate import chapter_sync, chapter_fetch, book_rescue
from full_cycle_app.rulate.rate_control import RulateAdaptivePacer, RulateRateLimited


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def tick(self, seconds):
        self.now += seconds


def make_pacer(tmp_path):
    clk = FakeClock()
    limiter = RulateAdaptivePacer(
        state_path=tmp_path / "pacing.json",
        clock=lambda: clk.now,
        wall_clock=lambda: clk.now + 1_700_000_000,
        sleeper=clk.tick,
    )
    return limiter, clk


def test_paced_goto_sees_429_and_blocks_next_page(tmp_path, monkeypatch):
    limiter, clk = make_pacer(tmp_path)
    worker = chapter_sync.RulateChapterSyncWorker(project_store=None, project_id=1, mode="toc")
    worker._rate_pacer = limiter
    responses = iter([
        SimpleNamespace(status=200, headers={}),
        SimpleNamespace(status=429, headers={"retry-after": "50"}),
    ])
    called = []
    def goto(_page, url, **_kwargs):
        called.append((url, clk.now))
        return next(responses)
    monkeypatch.setattr(chapter_sync, "_perf_goto", goto)
    worker._goto(object(), "book1")
    with pytest.raises(RulateRateLimited):
        worker._goto(object(), "book2")
    assert called == [("book1", 1000.0), ("book2", 1001.5)]
    assert limiter.interval_seconds == pytest.approx(1.575)
    assert limiter.statistics()["cooldown_remaining"] == 50


def test_first_chapter_preflight_is_not_downloaded_twice(tmp_path, monkeypatch):
    limiter, _ = make_pacer(tmp_path)
    worker = chapter_sync.RulateChapterSyncWorker(project_store=None, project_id=42, mode="text")
    worker._rate_pacer = limiter
    chapters = [
        {"rulate_chapter_id": 1, "chapter_url": "https://tl.rulate.ru/book/33/1", "chapter_title": "First"},
        {"rulate_chapter_id": 2, "chapter_url": "https://tl.rulate.ru/book/33/2", "chapter_title": "Second"},
    ]
    class Store:
        def rulate_sync_counts(self, _pid): return {"total": 2, "synced": 0, "failed": 0}
        def list_rulate_chapters_pending_text(self, _pid): return chapters
        def apply_rulate_text_sync_batch(self, pid, *, successes, failures):
            self.saved = list(successes)
            self.failed = list(failures)
    store = Store()
    worker._store = store
    monkeypatch.setattr(worker, "_project_context", lambda: ({}, {"id": 100}, Path("/unused")))
    class Page:
        def set_default_timeout(self, ms): pass
        def wait_for_timeout(self, ms): pass
    @contextmanager
    def browser(*args, **kwargs):
        yield None, Page()
    monkeypatch.setattr(worker, "_browser", browser)
    urls = []
    monkeypatch.setattr(worker, "_goto", lambda page, url, **kw: urls.append(url))
    class Flow:
        def check_auth_on_page(self, page): pass
        def collect_current_chapter(self, page): return "<p>Saved</p>"
    monkeypatch.setattr(worker, "_fetch_flow", Flow)
    result = worker.collect()
    assert urls == [row["chapter_url"] for row in chapters]
    assert [item[0] for item in store.saved] == [1, 2]
    assert result["done"] == 2


class FragmentPage:
    def __init__(self, *, status=200):
        self.status = status
        self.fetched = []
    def evaluate(self, javascript, arg=None):
        if "return {fragments:" in javascript:
            return {"fragments": ["<p>One</p>"], "urls": ["https://tl.rulate.ru/book/1/2?part=2"]}
        if "await fetch(url" in javascript:
            self.fetched.append(arg)
            return {"status": self.status, "retryAfter": "40", "html": "<div class='text'>part 2</div>"}
        if "DOMParser" in javascript:
            return ["<p>Two</p>"]
        raise AssertionError(javascript)


def test_fragment_fetch_uses_same_rate_clock(tmp_path):
    limiter, clk = make_pacer(tmp_path)
    limiter.before_request()  # Main chapter page was fetched just before fragments.
    page = FragmentPage()
    fetcher = chapter_fetch.ReimportChapterFetchFlow(
        log_fn=lambda _msg: None, check_stop=lambda: None, rate_pacer=limiter,
    )
    text = fetcher._collect_fragments_fast(page)
    assert text == "<p>One</p>\n\n<p>Two</p>"
    assert clk.now == pytest.approx(1001.5)
    assert limiter.request_count == 2
    assert len(page.fetched) == 1


def test_fragment_http_429_is_not_saved_as_html(tmp_path):
    limiter, _ = make_pacer(tmp_path)
    page = FragmentPage(status=429)
    fetcher = chapter_fetch.ReimportChapterFetchFlow(
        log_fn=lambda _msg: None, check_stop=lambda: None, rate_pacer=limiter,
    )
    with pytest.raises(RulateRateLimited):
        fetcher._collect_fragments_fast(page)
    assert limiter.throttle_count == 1
    assert limiter.statistics()["cooldown_remaining"] == 40


def test_cover_request_obeys_global_rate_and_429_stops_fallback(tmp_path):
    limiter, clk = make_pacer(tmp_path)
    limiter.before_request()  # Main TOC was just opened.
    class Store:
        def get_rulate_book_cover(self, *_args, **_kw): return None
    calls = []
    class Requests:
        def get(self, url, **kwargs):
            calls.append((url, clk.now))
            return SimpleNamespace(status=429, headers={"retry-after": "20"}, ok=False)
    page = SimpleNamespace(context=SimpleNamespace(request=Requests()))
    with pytest.raises(RulateRateLimited):
        book_rescue.store_book_cover_from_page(
            Store(), 42, page, "https://tl.rulate.ru/i/book/1/2/3.jpg", rate_pacer=limiter,
        )
    assert len(calls) == 1
    assert calls[0][1] == pytest.approx(1001.5)
    assert limiter.throttle_count == 1
