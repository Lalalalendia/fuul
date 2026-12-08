from __future__ import annotations

import requests

from full_cycle_app.sources.parsers.http_transport import SourceHttpTransport
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        value = max(0.0, float(seconds))
        self.sleeps.append(value)
        self.now += value


class _Response:
    def __init__(self, status: int, *, url: str, text: str = "<html>ok</html>", retry_after: str = "") -> None:
        self.status_code = int(status)
        self.url = url
        self.text = text
        self.headers = {"Retry-After": retry_after} if retry_after else {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


class _Session:
    def __init__(self, statuses: list[int], *, retry_after: str = "") -> None:
        self.headers = {}
        self.statuses = list(statuses)
        self.retry_after = retry_after
        self.calls: list[str] = []

    def get(self, url: str, **_kwargs):
        self.calls.append(url)
        status = self.statuses.pop(0) if self.statuses else 200
        return _Response(status, url=url, retry_after=self.retry_after if status == 429 else "")

    def close(self) -> None:
        return None


def _transport(session: _Session, clock: _Clock, logs: list[str]) -> SourceHttpTransport:
    transport = SourceHttpTransport(session, log_fn=logs.append)
    transport._sleep = clock.sleep
    transport._monotonic = clock.monotonic
    transport._uniform = lambda low, _high: float(low)
    return transport


def test_timotxt_profile_declares_conservative_http_pacing_and_bounded_cooldowns() -> None:
    site = get_site_runtime("https://www.timotxt.com/2010493463/10.html")
    assert site.http_request_delay_range() == (1.15, 1.65)
    assert site.http_429_cooldown_schedule_sec() == (15.0, 30.0, 60.0)
    assert site.chapter_transport_order() == ("HTTP_DIRECT",)


def test_timotxt_successful_requests_are_paced_without_sleeping_before_first_request() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session([200, 200])
    transport = _transport(session, clock, logs)
    url1 = "https://www.timotxt.com/2010493463/1.html"
    url2 = "https://www.timotxt.com/2010493463/2.html"

    transport.fetch(url1)
    assert clock.sleeps == []

    transport.fetch(url2)
    assert len(clock.sleeps) == 1
    assert abs(clock.sleeps[0] - 1.15) < 1e-9
    assert session.calls == [url1, url2]
    assert any("domain=timotxt.com" in row and "pacing" in row for row in logs)


def test_timotxt_429_waits_for_cooldown_and_retries_same_url() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session([429, 200])
    transport = _transport(session, clock, logs)
    url = "https://www.timotxt.com/2010493463/10.html"

    result = transport.fetch(url)

    assert result.status_code == 200
    assert session.calls == [url, url]
    assert len(clock.sleeps) == 1
    assert abs(clock.sleeps[0] - 15.0) < 1e-9
    assert any("HTTP 429" in row and "cooldown=15.00s" in row and "retry=1/3" in row for row in logs)


def test_timotxt_retry_after_can_extend_profile_cooldown() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session([429, 200], retry_after="22")
    transport = _transport(session, clock, logs)

    transport.fetch("https://www.timotxt.com/2010493463/10.html")

    assert len(clock.sleeps) == 1
    assert abs(clock.sleeps[0] - 22.0) < 1e-9
    assert any("Retry-After=22.00s" in row for row in logs)


def test_non_timotxt_domain_keeps_legacy_no_pacing_and_no_429_retry() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session([429])
    transport = _transport(session, clock, logs)

    try:
        transport.fetch("https://example.test/1.html")
    except requests.HTTPError:
        pass
    else:
        raise AssertionError("generic domains must preserve immediate HTTP 429 failure")

    assert len(session.calls) == 1
    assert clock.sleeps == []
    assert not any("cooldown=" in row for row in logs)


def test_timotxt_429_adapts_following_batch_pacing_instead_of_returning_to_burst_rate() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session([429, 200, 200])
    transport = _transport(session, clock, logs)
    first = "https://www.timotxt.com/2010493463/10.html"
    second = "https://www.timotxt.com/2010493463/11.html"

    transport.fetch(first)
    # 15s retry cooldown happened inside the first fetch.
    assert abs(clock.sleeps[0] - 15.0) < 1e-9

    transport.fetch(second)
    # After the 429, base 1.15s pacing is multiplied by 1.6.
    assert abs(clock.sleeps[-1] - (1.15 * 1.6)) < 1e-9
    assert any("adaptive pacing x1.60" in row for row in logs)
