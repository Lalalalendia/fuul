from full_cycle_app.sources.parsers.domain_health import DomainOpenHealth


def test_domain_is_blocked_after_five_consecutive_open_failures():
    health = DomainOpenHealth(threshold=5)
    for idx in range(4):
        state = health.record_open_failure("www.dead.example")
        assert state.consecutive_failures == idx + 1
        assert not state.blocked
    state = health.record_open_failure("dead.example")
    assert state.consecutive_failures == 5
    assert state.blocked
    assert health.is_blocked("www.dead.example")


def test_success_resets_consecutive_failure_counter():
    health = DomainOpenHealth(threshold=5)
    for _ in range(4):
        health.record_open_failure("example.com")
    state = health.record_success("www.example.com")
    assert state.successes == 1
    assert state.consecutive_failures == 0
    assert not state.blocked
    for _ in range(4):
        health.record_open_failure("example.com")
    assert not health.is_blocked("example.com")


def test_domain_normalization_shares_www_and_bare_host():
    health = DomainOpenHealth(threshold=2)
    health.record_open_failure("WWW.Example.COM")
    state = health.record_open_failure("example.com")
    assert state.blocked
    assert health.is_blocked("www.example.com")

from full_cycle_app.sources.parsers.domain_health import PageActivityWatchdog, detect_browser_network_error


def test_page_activity_watchdog_stalls_after_ten_seconds_without_change():
    watchdog = PageActivityWatchdog(stall_timeout_sec=10)
    sig = ("https://dead.example/book/1", 1234, "head", "tail")
    assert not watchdog.observe(sig, now=0.0)
    assert not watchdog.observe(sig, now=9.99)
    assert watchdog.observe(sig, now=10.0)


def test_page_activity_watchdog_resets_when_page_moves():
    watchdog = PageActivityWatchdog(stall_timeout_sec=10)
    assert not watchdog.observe(("u", 100, "a", "b"), now=0.0)
    assert not watchdog.observe(("u", 200, "a", "c"), now=8.0)
    assert not watchdog.observe(("u", 200, "a", "c"), now=17.9)
    assert watchdog.observe(("u", 200, "a", "c"), now=18.0)


def test_chrome_network_error_marker_is_detected_even_on_localized_page():
    html = "<html><body><div>Не удается получить доступ к сайту</div><div>ERR_NAME_NOT_RESOLVED</div></body></html>"
    assert detect_browser_network_error(page_url="https://www.drxsw.com/", html_text=html) == "err_name_not_resolved"
