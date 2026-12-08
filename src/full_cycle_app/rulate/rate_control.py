"""Conservative request-level pacing for account-owned Rulate sync.

One pacer is shared by both bulk phases. 429/503 responses increase the request
interval by 5% and impose a much longer, interruptible cooldown; successes
cannot immediately undo the reduction. This is not a way around server access
controls: responses are respected and no proxy/identity rotation is attempted.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Mapping

from full_cycle_app.config.paths import app_data_dir


class RulateRateLimited(RuntimeError):
    """A server-side limit already registered with the request pacer."""

    def __init__(self, status: int, wait_seconds: float):
        self.status = int(status)
        self.wait_seconds = float(wait_seconds)
        super().__init__(
            f"Rulate rate limit / перегрузка сайта: HTTP {status}; "
            f"ожидание {wait_seconds:.0f} с до следующего запроса"
        )


def parse_retry_after(value: object, *, now_epoch: float | None = None) -> float | None:
    """Parse an RFC Retry-After value (seconds or HTTP-date), if meaningful."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            number = when.timestamp() - (time.time() if now_epoch is None else now_epoch)
        except (ValueError, TypeError, OverflowError, IndexError):
            return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


class RulateAdaptivePacer:
    """One serialized request clock, retained across books and visibility phases.

    The only rate feedback is server HTTP status. A healthy 2xx response does
    not prove an optimal speed; 60 successful requests *and* 5 quiet minutes
    are required for a small (1%) speed recovery. Server retry deadlines and
    the learned interval survive application restarts in local app data.
    """

    MIN_SECONDS = 1.5
    MAX_SECONDS = 30.0
    MULTIPLIER = 1.05
    RECOVERY_MULTIPLIER = 1.01
    RECOVERY_SUCCESSES = 60
    RECOVERY_QUIET_SECONDS = 300.0
    MAX_DEFAULT_COOLDOWN = 300.0
    MAX_SERVER_COOLDOWN = 86400.0

    def __init__(
        self,
        *,
        status: Callable[[str], None] | None = None,
        state_path: str | Path | None = None,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._status = status or (lambda _message: None)
        self._clock = clock or time.monotonic
        self._wall = wall_clock or time.time
        self._sleep = sleeper or time.sleep
        self._path = Path(state_path) if state_path is not None else app_data_dir() / "rulate_request_pacing.json"
        self.interval_seconds = self.MIN_SECONDS
        self._cooldown_until = 0.0
        self._next_request_at = 0.0
        self._last_throttle_at = float("-inf")
        self._throttle_streak = 0
        self._successes = 0
        self.request_count = 0
        self.throttle_count = 0
        self._restore()

    def _restore(self) -> None:
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or state.get("version") != 1:
                return
            value = float(state.get("interval_seconds", self.MIN_SECONDS))
            if math.isfinite(value):
                self.interval_seconds = min(self.MAX_SECONDS, max(self.MIN_SECONDS, value))
            until = float(state.get("cooldown_until_epoch", 0))
            if math.isfinite(until):
                remaining = max(0.0, min(self.MAX_SERVER_COOLDOWN, until - self._wall()))
                self._cooldown_until = self._clock() + remaining
            since = float(state.get("last_throttle_epoch", 0))
            if since > 0 and 0 <= self._wall() - since <= 900:
                self._last_throttle_at = self._clock() - (self._wall() - since)
                self._throttle_streak = max(0, min(5, int(state.get("throttle_streak", 0))))
        except (OSError, ValueError, TypeError, OverflowError):
            return

    def _save(self) -> None:
        # Rate state is not application data: failure to write must not interrupt collection.
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            cooldown_remaining = max(0.0, self._cooldown_until - self._clock())
            last_epoch = 0.0
            if self._last_throttle_at != float("-inf"):
                last_epoch = max(0.0, self._wall() - max(0.0, self._clock() - self._last_throttle_at))
            state = {
                "version": 1,
                "interval_seconds": round(self.interval_seconds, 5),
                "cooldown_until_epoch": self._wall() + cooldown_remaining,
                "last_throttle_epoch": last_epoch,
                "throttle_streak": self._throttle_streak,
            }
            fd, name = tempfile.mkstemp(prefix=".rulate-pacing-", suffix=".json", dir=self._path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as dest:
                    json.dump(state, dest, ensure_ascii=False)
                os.replace(name, self._path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        except OSError:
            pass

    def _wait_until(self, deadline: float, check_stop: Callable[[], None]) -> None:
        remaining = deadline - self._clock()
        if remaining > 4:
            self._status(f"[RULATE RATE] ожидание {remaining:.0f} с (лимит сайта)")
        while True:
            check_stop()
            remaining = deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.25, remaining))
        check_stop()

    def before_request(self, *, check_stop: Callable[[], None] | None = None) -> None:
        """Reserve one next request, with interruptible pause and no busy loop."""
        check = check_stop or (lambda: None)
        self._wait_until(max(self._cooldown_until, self._next_request_at), check)
        self._next_request_at = self._clock() + self.interval_seconds
        self.request_count += 1

    def observe_http(self, status: int, *, retry_after: object = None) -> None:
        code = int(status or 0)
        if code in (429, 503):
            self.register_throttle(code, retry_after=retry_after)
            raise RulateRateLimited(code, max(0.0, self._cooldown_until - self._clock()))
        if 200 <= code < 400:
            self._successes += 1
            if (
                self._successes >= self.RECOVERY_SUCCESSES
                and self._clock() - self._last_throttle_at >= self.RECOVERY_QUIET_SECONDS
                and self.interval_seconds > self.MIN_SECONDS
            ):
                self.interval_seconds = max(self.MIN_SECONDS, self.interval_seconds / self.RECOVERY_MULTIPLIER)
                self._successes = 0
                self._throttle_streak = 0
                self._save()
                self._status(f"[RULATE RATE] устойчивый доступ; интервал {self.interval_seconds:.2f} с")

    def observe_response(self, response) -> None:
        if response is None:
            return
        headers = getattr(response, "headers", {}) or {}
        retry_after = headers.get("retry-after") if isinstance(headers, Mapping) else None
        self.observe_http(int(getattr(response, "status", 200) or 200), retry_after=retry_after)

    def register_throttle(self, status: int, *, retry_after: object = None) -> None:
        """Slow down by exactly 5% and honor the longer server/quiet deadline."""
        now = self._clock()
        self._throttle_streak = (self._throttle_streak + 1) if now - self._last_throttle_at < 900 else 1
        self._last_throttle_at = now
        self._successes = 0
        self.throttle_count += 1
        self.interval_seconds = min(self.MAX_SECONDS, self.interval_seconds * self.MULTIPLIER)
        fallback = min(self.MAX_DEFAULT_COOLDOWN, (30 if int(status) == 429 else 20) * 2 ** min(self._throttle_streak - 1, 4))
        header_seconds = parse_retry_after(retry_after, now_epoch=self._wall())
        if header_seconds is not None:
            header_seconds = min(self.MAX_SERVER_COOLDOWN, header_seconds)
        wait = max(fallback, header_seconds or 0)
        self._cooldown_until = max(self._cooldown_until, now + wait)
        self._next_request_at = max(self._next_request_at, self._cooldown_until)
        self._save()
        self._status(
            f"[RULATE RATE] HTTP {int(status)}: +5% к интервалу => "
            f"{self.interval_seconds:.2f} с; пауза {wait:.0f} с"
            + (" (Retry-After учтён)" if header_seconds is not None else "")
        )

    def statistics(self) -> dict[str, float | int]:
        return {
            "requests": self.request_count,
            "rate_limits": self.throttle_count,
            "interval_seconds": round(self.interval_seconds, 3),
            "cooldown_remaining": round(max(0.0, self._cooldown_until - self._clock()), 1),
        }
