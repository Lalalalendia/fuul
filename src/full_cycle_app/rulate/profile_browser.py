from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto


def _perf_goto(page, url, *args, **kwargs):
    # Выполняет профилируемый переход для ручного браузера Rulate.
    return profiled_page_goto(page, url, *args, operation="rulate.profile_browser", **kwargs)

from pathlib import Path
from threading import Event, Lock
import time
from full_cycle_app.rulate.bookmark_monitor import main_rulate_book_id, record_bookmark_from_page

from PyQt6.QtCore import QThread, pyqtSignal

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.browser.sessions import (
    ManualChromeLease,
    ManualChromeSessionBusyError,
    ManualChromeSessionRegistry,
)
from full_cycle_app.browser.profiles import ProfileInUseError, get_profile_busy_user_message


class RulateProfileBrowserWorker(QThread):
    """Keeps one visible Chrome session alive for a Rulate account profile."""

    status = pyqtSignal(str)
    failed = pyqtSignal(str)
    bookmark_seen = pyqtSignal(int, int)
    expires_soon = pyqtSignal(int)
    automation_close_requested = pyqtSignal()

    DEFAULT_TTL_SECONDS = 15 * 60

    def __init__(self, *, profile_dir: Path, account_id: int, login: str, initial_url: str, ttl_seconds: int = DEFAULT_TTL_SECONDS):
        # Создаёт ручную Chrome-сессию аккаунта с обновляемым TTL.
        super().__init__()
        self.profile_dir = Path(profile_dir)
        self.account_id = int(account_id)
        self.login = str(login or "")
        self.initial_url = str(initial_url or "").strip()
        self._lease = ManualChromeLease(ttl_seconds=ttl_seconds)
        self._pending_urls: list[str] = []
        self._pending_lock = Lock()
        self._stop_event = Event()
        self._closed_event = Event()
        self._automation_decision_event = Event()
        self._automation_close_approved = False
        self._stop_reason = ""

    def open_url(self, url: str) -> None:
        # Добавляет ссылку в текущую ручную сессию и заново отсчитывает её TTL.
        value = str(url or "").strip()
        if not value:
            return
        with self._pending_lock:
            self._pending_urls.append(value)
        self._lease.renew()

    def extend_session(self, seconds: int | None = None) -> None:
        # Продлевает открытую ручную сессию без перезапуска Chrome.
        self._lease.extend(seconds)

    def remaining_seconds(self) -> int:
        # Возвращает оставшееся время ручной Chrome-сессии.
        return self._lease.remaining_seconds()

    def stop(self, reason: str = "user") -> None:
        # Просит worker штатно закрыть Chrome и освободить профиль.
        self._stop_reason = str(reason or "user")
        self._stop_event.set()

    def request_close_for_automation(self, reason: str = "automation") -> bool:
        # Запрашивает явное подтверждение UI перед передачей ручного профиля автоматизации.
        if self._stop_event.is_set():
            return True
        if str(reason or "") != "automation":
            self.stop(reason)
            return True
        self._automation_decision_event.clear()
        self._automation_close_approved = False
        self.automation_close_requested.emit()
        if not self._automation_decision_event.wait(60.0):
            return False
        if not self._automation_close_approved:
            return False
        self.stop("automation")
        return True

    def resolve_automation_close(self, approved: bool) -> None:
        # Передаёт ожидающему automation-thread решение пользователя.
        self._automation_close_approved = bool(approved)
        self._automation_decision_event.set()

    def _take_pending_urls(self) -> list[str]:
        # Забирает накопленные ручные переходы одним атомарным пакетом.
        with self._pending_lock:
            if not self._pending_urls:
                return []
            urls = list(self._pending_urls)
            self._pending_urls.clear()
            return urls

    @staticmethod
    def _navigate(page, url: str) -> None:
        # Открывает ручную страницу и выводит вкладку на передний план.
        _perf_goto(page, url, wait_until="domcontentloaded", timeout=30_000)
        try:
            page.bring_to_front()
        except Exception:
            pass

    def _inspect_open_book_pages(self, ctx) -> None:
        """Catch user-clicked Rulate book tabs, not just programmatic goto().

        Polling page.url is cheap. We parse only new navigations or at most
        once per 20 seconds per open tab, so manual browsing stays responsive.
        """
        now = time.monotonic()
        previous = getattr(self, "_visited_book_tabs", {})
        current = {}
        for tab in ctx.pages:
            try:
                url = str(tab.url or "")
                bid = main_rulate_book_id(url)
                if bid is None:
                    continue
                key = id(tab)
                seen_url, checked_at, previous_count = previous.get(key, ("", 0.0, None))
                if url != seen_url or now - checked_at > 20.0:
                    count = record_bookmark_from_page(tab, url)
                    checked_at = now
                    if count is not None:
                        if url != seen_url or count != previous_count:
                            self.bookmark_seen.emit(bid, count)
                        previous_count = count
                current[key] = (url, checked_at, previous_count)
            except Exception:
                continue
        self._visited_book_tabs = current

    def _emit_expiry_warning_if_needed(self) -> None:
        # Один раз сообщает UI о входе сессии в последнюю минуту TTL.
        remaining = self._lease.take_expiry_warning()
        if remaining is not None:
            self.expires_soon.emit(remaining)

    def run(self) -> None:
        # Держит app-owned Chrome до manual close, automation-preempt или истечения TTL.
        if not self.initial_url:
            self.failed.emit("У проекта не задан URL")
            return

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        token = None
        try:
            token = ManualChromeSessionRegistry.register(
                self.account_id,
                "ручной просмотр",
                self.request_close_for_automation,
                self._closed_event,
            )
            if self._stop_event.is_set():
                return
            with managed_chrome_profile(
                self.profile_dir,
                self.account_id,
                headless=False,
                preempt_manual=False,
            ) as (ctx, page):
                self.status.emit(
                    f"Chrome: открыт профиль {self.login or self.account_id}; ручная сессия 15 минут"
                )
                try:
                    self._navigate(page, self.initial_url)
                except Exception as exc:
                    self.status.emit(f"Chrome: не удалось открыть страницу: {exc}")

                while not self._stop_event.wait(0.35):
                    # Pump Playwright events for tabs opened by clicking links in Chrome.
                    # Otherwise its synchronous dispatcher can miss manual navigation.
                    try:
                        (ctx.pages[0] if ctx.pages else page).wait_for_timeout(1)
                    except Exception:
                        pass
                    for url in self._take_pending_urls():
                        if self._stop_event.is_set():
                            break
                        try:
                            target = ctx.new_page()
                            self._navigate(target, url)
                        except Exception as exc:
                            self.status.emit(f"Chrome: не удалось открыть страницу: {exc}")

                    self._inspect_open_book_pages(ctx)
                    try:
                        if not ctx.pages:
                            self.status.emit("Chrome закрыт пользователем; освобождаю профиль")
                            break
                    except Exception:
                        self.status.emit("Chrome закрыт пользователем; освобождаю профиль")
                        break

                    if self._lease.remaining_seconds() <= 0:
                        self.status.emit("Chrome: ручная сессия закрыта по таймеру 15 минут")
                        break
                    self._emit_expiry_warning_if_needed()

                if self._stop_reason == "automation":
                    self.status.emit("Chrome: ручная сессия закрыта для запуска автоматизации")
        except ManualChromeSessionBusyError as exc:
            self.failed.emit(str(exc))
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f"Не удалось открыть Chrome через профиль аккаунта: {exc}")
        finally:
            self._closed_event.set()
            if token is not None:
                ManualChromeSessionRegistry.unregister(self.account_id, token)
