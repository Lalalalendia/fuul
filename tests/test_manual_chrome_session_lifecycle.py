from __future__ import annotations

from source_contracts import read_feature_source
from contextlib import contextmanager
from pathlib import Path
import threading

import pytest

from full_cycle_app.browser import runtime as browser_runtime
from full_cycle_app.browser.sessions import (
    ManualChromeLease,
    ManualChromeSessionBusyError,
    ManualChromeSessionRegistry,
)


@pytest.fixture(autouse=True)
def _clear_manual_registry():
    # Изолирует process-local registry между тестами Chrome lifecycle.
    ManualChromeSessionRegistry.clear_for_tests()
    yield
    ManualChromeSessionRegistry.clear_for_tests()


def test_manual_lease_renews_warns_once_and_extends(monkeypatch) -> None:
    # Проверяет TTL, одноразовое предупреждение и продление ручной Chrome-сессии.
    now = [1_000.0]
    monkeypatch.setattr("full_cycle_app.browser.sessions.time.monotonic", lambda: now[0])
    lease = ManualChromeLease(ttl_seconds=120, warning_seconds=60)
    now[0] = 1_030.0
    lease.renew()
    now[0] = 1_090.0
    assert lease.take_expiry_warning() == 60
    assert lease.take_expiry_warning() is None
    lease.extend(120)
    assert lease.remaining_seconds() == 180


def test_registry_waits_for_manual_cleanup_before_automation() -> None:
    # Проверяет, что automation получает профиль только после подтверждённого manual cleanup.
    closed = threading.Event()
    reasons: list[str] = []

    def close(reason: str) -> bool:
        # Имитирует штатное закрытие ручной Chrome-сессии.
        reasons.append(reason)
        closed.set()
        return True

    token = ManualChromeSessionRegistry.register(91001, "ручной просмотр", close, closed)
    try:
        assert ManualChromeSessionRegistry.close_for_automation(91001, timeout_seconds=0.1) is True
        assert reasons == ["automation"]
        assert closed.is_set()
    finally:
        ManualChromeSessionRegistry.unregister(91001, token)


def test_registry_does_not_overwrite_live_manual_owner() -> None:
    # Проверяет, что второй manual worker не затирает регистрацию уже живого владельца профиля.
    closed = threading.Event()
    token = ManualChromeSessionRegistry.register(91002, "авторизация", lambda _reason: True, closed)
    try:
        with pytest.raises(ManualChromeSessionBusyError, match="авторизация"):
            ManualChromeSessionRegistry.register(91002, "ручной просмотр", lambda _reason: True, threading.Event())
        assert ManualChromeSessionRegistry.active_kind(91002) == "авторизация"
    finally:
        closed.set()
        ManualChromeSessionRegistry.unregister(91002, token)


def test_registry_respects_user_denial() -> None:
    # Проверяет, что отказ закрыть manual Chrome не позволяет automation продолжить.
    closed = threading.Event()
    token = ManualChromeSessionRegistry.register(91003, "ручной просмотр", lambda _reason: False, closed)
    try:
        assert ManualChromeSessionRegistry.close_for_automation(91003, timeout_seconds=0.01) is False
        assert not closed.is_set()
    finally:
        closed.set()
        ManualChromeSessionRegistry.unregister(91003, token)



def test_registry_serializes_parallel_automation_preemption() -> None:
    # Проверяет, что параллельные automation workers не показывают два запроса закрытия manual Chrome.
    closed = threading.Event()
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def close(reason: str) -> bool:
        # Имитирует один пользовательский диалог, пока второй automation ждёт тот же close-lock.
        calls.append(reason)
        entered.set()
        release.wait(1.0)
        closed.set()
        return True

    token = ManualChromeSessionRegistry.register(91005, "ручной просмотр", close, closed)
    results: list[bool] = []
    threads = [
        threading.Thread(target=lambda: results.append(ManualChromeSessionRegistry.close_for_automation(91005, 1.0)))
        for _ in range(2)
    ]
    try:
        for thread in threads:
            thread.start()
        assert entered.wait(0.5)
        release.set()
        for thread in threads:
            thread.join(timeout=1.0)
        assert results == [True, True]
        assert calls == ["automation"]
    finally:
        closed.set()
        release.set()
        ManualChromeSessionRegistry.unregister(91005, token)

def test_managed_chrome_profile_preempts_manual_before_acquire(monkeypatch, tmp_path: Path) -> None:
    # Проверяет порядок boundary: manual preempt завершается до donor acquire_profile.
    import full_cycle_app.browser.profiles as profiles
    import playwright.sync_api as sync_api

    calls: list[str] = []

    class FakeContext:
        def __init__(self) -> None:
            # Создаёт минимальный persistent-context для проверки lifecycle boundary.
            self.pages = [object()]

        def new_page(self):
            # Возвращает dummy page, если boundary запросит новую вкладку.
            page = object()
            self.pages.append(page)
            return page

        def close(self) -> None:
            # Фиксирует штатное закрытие browser context.
            calls.append("context_close")

    class FakeChromium:
        def launch_persistent_context(self, **_kwargs):
            # Имитирует запуск Chrome без реального процесса браузера.
            calls.append("launch")
            return FakeContext()

    class FakePlaywright:
        def __init__(self) -> None:
            # Предоставляет chromium API, нужный managed boundary.
            self.chromium = FakeChromium()

    @contextmanager
    def fake_sync_playwright():
        # Имитирует sync_playwright context manager.
        yield FakePlaywright()

    monkeypatch.setattr(
        ManualChromeSessionRegistry,
        "close_for_automation",
        classmethod(lambda cls, _account_id: calls.append("preempt") or True),
    )
    monkeypatch.setattr(profiles, "acquire_profile", lambda _profile, _aid: calls.append("acquire") or object())
    monkeypatch.setattr(profiles, "ensure_fresh_profile", lambda _profile, _aid: calls.append("fresh"))
    monkeypatch.setattr(profiles, "write_profile_marker", lambda _profile, _aid: calls.append("marker"))
    monkeypatch.setattr(profiles, "release_profile", lambda _lease: calls.append("release"))
    monkeypatch.setattr(sync_api, "sync_playwright", fake_sync_playwright)
    monkeypatch.setattr(browser_runtime, "_profile_chrome_root_pids", lambda _profile: set())
    monkeypatch.setattr(browser_runtime, "terminate_owned_profile_chrome", lambda _profile, _pids=None: calls.append("cleanup"))
    monkeypatch.setattr(browser_runtime.time, "sleep", lambda _seconds: None)

    with browser_runtime.managed_chrome_profile(tmp_path / "profile", 91004) as (_ctx, _page):
        calls.append("yield")

    assert calls.index("preempt") < calls.index("acquire") < calls.index("launch")
    assert calls[-2:] == ["cleanup", "release"]


def test_manual_browser_paths_skip_self_preemption() -> None:
    # Проверяет, что оба manual worker-а открывают профиль с preempt_manual=False.
    root = Path(__file__).resolve().parents[1]
    profile_browser = read_feature_source((root / "src/full_cycle_app/rulate/profile_browser.py"))
    donor_worker = read_feature_source((root / "src/full_cycle_app/publishing/worker.py"))
    main_window = read_feature_source((root / "src/full_cycle_app/ui/main_window/window.py"))
    assert "preempt_manual=False" in profile_browser
    assert "preempt_manual=False" in donor_worker
    assert "Продлить на 15 минут" in main_window
    assert "Закрыть Chrome и продолжить" in main_window
