from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DomainOpenState:
    consecutive_failures: int = 0
    successes: int = 0
    blocked: bool = False


class DomainOpenHealth:
    """Session-local circuit breaker for source domains.

    A domain is blocked only after ``threshold`` consecutive browser/open
    failures. Any successful source TOC cycle resets the failure streak. The
    state intentionally lives only for one batch run; a temporary outage must
    not permanently blacklist a domain across application restarts.
    """

    def __init__(self, threshold: int = 5):
        self.threshold = max(1, int(threshold or 5))
        self._states: dict[str, DomainOpenState] = {}

    @staticmethod
    def normalize_domain(domain: str) -> str:
        return str(domain or "").strip().lower().removeprefix("www.")

    def state(self, domain: str) -> DomainOpenState:
        key = self.normalize_domain(domain)
        return self._states.setdefault(key, DomainOpenState())

    def is_blocked(self, domain: str) -> bool:
        return bool(self.state(domain).blocked)

    def record_success(self, domain: str) -> DomainOpenState:
        st = self.state(domain)
        st.successes += 1
        st.consecutive_failures = 0
        st.blocked = False
        return st

    def record_open_failure(self, domain: str) -> DomainOpenState:
        st = self.state(domain)
        st.consecutive_failures += 1
        if st.consecutive_failures >= self.threshold:
            st.blocked = True
        return st


_NETWORK_ERROR_MARKERS = (
    "chrome-error://chromewebdata",
    "err_name_not_resolved",
    "dns_probe_finished_nxdomain",
    "err_connection_timed_out",
    "err_connection_refused",
    "err_connection_reset",
    "err_address_unreachable",
    "err_internet_disconnected",
    "err_proxy_connection_failed",
    "err_network_changed",
    "err_tunnel_connection_failed",
)


def detect_browser_network_error(*, page_url: str = "", html_text: str = "") -> str:
    """Return a browser/network error marker when Chrome rendered an error page.

    Chromium's localized error pages still keep the stable ERR_* token in the
    DOM, so matching those tokens is substantially safer than matching UI text.
    """
    haystack = f"{page_url or ''}\n{html_text or ''}".lower()
    for marker in _NETWORK_ERROR_MARKERS:
        if marker in haystack:
            return marker
    return ""


class PageActivityWatchdog:
    """Detect a page that stopped making observable progress.

    ``observe`` should receive a cheap fingerprint such as
    ``(url, html_length, html_tail)``. Any change resets the timer. The caller
    decides what to do when ``True`` is returned; the class itself has no
    browser dependency and is easy to unit-test.
    """

    def __init__(self, stall_timeout_sec: float = 10.0):
        self.stall_timeout_sec = max(1.0, float(stall_timeout_sec or 10.0))
        self._last_signature = None
        self._last_change_at: float | None = None

    def observe(self, signature, *, now: float) -> bool:
        now = float(now)
        if self._last_change_at is None or signature != self._last_signature:
            self._last_signature = signature
            self._last_change_at = now
            return False
        return (now - self._last_change_at) >= self.stall_timeout_sec
