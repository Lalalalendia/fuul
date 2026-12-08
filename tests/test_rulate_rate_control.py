"""Deterministic tests of per-request pacing and server-mandated cooldowns."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from full_cycle_app.rulate.rate_control import (
    RulateAdaptivePacer, RulateRateLimited, parse_retry_after,
)


class Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)
        self.slept = []

    def monotonic(self):
        return self.now

    def wall(self):
        return self.now + 1_700_000_000

    def sleep(self, secs):
        self.slept.append(secs)
        self.now += secs


def pacer(tmp_path, clock, messages=None):
    return RulateAdaptivePacer(
        state_path=tmp_path / "learned.json", status=(messages if messages is not None else []).append,
        clock=clock.monotonic, wall_clock=clock.wall, sleeper=clock.sleep,
    )


def test_all_requests_are_spaced_even_across_books(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    p.before_request()
    assert c.now == 1000.0
    p.observe_http(200)
    p.before_request()
    assert c.now == pytest.approx(1001.5)
    p.observe_http(200)
    p.before_request()
    assert c.now == pytest.approx(1003.0)
    assert max(c.slept) <= 0.25
    assert p.request_count == 3


def test_429_five_percent_and_no_immediate_hammer(tmp_path):
    c = Clock()
    notes = []
    p = pacer(tmp_path, c, notes)
    p.before_request()
    with pytest.raises(RulateRateLimited, match="HTTP 429"):
        p.observe_response(SimpleNamespace(status=429, headers={"retry-after": "45"}))
    assert p.interval_seconds == pytest.approx(1.5 * 1.05)
    assert p.throttle_count == 1
    p.before_request()
    assert c.now == pytest.approx(1045)
    assert len(c.slept) > 10  # interrupted short sleep slices, not a busy-spin
    assert any("+5%" in note and "Retry-After" in note for note in notes)


def test_second_throttle_slows_another_five_percent_and_doubles_quiet_period(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    with pytest.raises(RulateRateLimited):
        p.observe_http(429)
    p.before_request()
    with pytest.raises(RulateRateLimited):
        p.observe_http(429)
    assert p.interval_seconds == pytest.approx(1.5 * 1.05 ** 2)
    now = c.now
    p.before_request()
    assert c.now - now == pytest.approx(60)


def test_successes_only_recover_slowly_after_stability(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    with pytest.raises(RulateRateLimited):
        p.observe_http(429)
    first = p.interval_seconds
    for _ in range(120):
        p.observe_http(200)
    assert p.interval_seconds == first  # no immediate 25% acceleration per book
    c.now += 301
    p.observe_http(200)
    assert p.interval_seconds == pytest.approx(first / 1.01)
    assert p.interval_seconds >= 1.5


def test_retry_after_date_and_invalid_values():
    now = datetime(2026, 10, 16, 0, 0, tzinfo=timezone.utc)
    date = format_datetime(now + timedelta(seconds=123), usegmt=True)
    assert parse_retry_after(date, now_epoch=now.timestamp()) == pytest.approx(123)
    assert parse_retry_after("13") == 13
    assert parse_retry_after("-100") is None
    assert parse_retry_after("garbage") is None


def test_persisted_speed_and_cooldown_survive_restart(tmp_path):
    c = Clock()
    first = pacer(tmp_path, c)
    with pytest.raises(RulateRateLimited):
        first.observe_http(429, retry_after="120")
    second = pacer(tmp_path, c)
    assert second.interval_seconds == pytest.approx(1.575)
    second.before_request()
    assert c.now == pytest.approx(1120)
    assert (tmp_path / "learned.json").is_file()


def test_stop_during_a_long_cooldown_is_immediate_and_safe(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    with pytest.raises(RulateRateLimited):
        p.observe_http(429, retry_after="3600")
    def stop():
        if c.now > 1000.5:
            raise InterruptedError("user stop")
    with pytest.raises(InterruptedError):
        p.before_request(check_stop=stop)
    assert c.now < 1001


def test_503_honors_retry_after_even_without_429(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    with pytest.raises(RulateRateLimited, match="503"):
        p.observe_http(503, retry_after="90")
    assert p.statistics()["cooldown_remaining"] == 90.0
    p.before_request()
    assert c.now == pytest.approx(1090)


def test_does_not_speed_up_on_403(tmp_path):
    c = Clock()
    p = pacer(tmp_path, c)
    p.observe_http(403)
    assert p.interval_seconds == 1.5
    assert p.statistics()["rate_limits"] == 0
