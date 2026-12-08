# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Callable
from typing import Optional
from pathlib import Path
from full_cycle_app.browser.profiles import ProfileInUseError
from full_cycle_app.browser.profiles import acquire_profile
from full_cycle_app.common.utils import ensure_dir
from full_cycle_app.browser.profiles import ensure_fresh_profile
from full_cycle_app.browser.profiles import get_profile_busy_user_message
from full_cycle_app.browser.profiles import get_profile_lock_path
from full_cycle_app.common.utils import log_msg
import os
import random
from full_cycle_app.browser.profiles import release_profile
import requests
import socket
import subprocess
import sys
import time
import traceback
from full_cycle_app.browser.profiles import write_profile_marker
from .site_runtime import get_site_runtime
from .text_policy import chapter_text_is_present

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
except Exception:  # pragma: no cover
    sync_playwright = None
    PlaywrightTimeoutError = Exception

try:
    from playwright_stealth import stealth_sync
except ImportError:
    stealth_sync = None

ABORTED_ERROR_TEXT = "aborted"

def _fix_playwright_browsers_path() -> Path:
    start = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

    # ищем существующую .local-browsers вверх по дереву
    for p in [start, *start.parents]:
        cand = p / ".local-browsers"
        if cand.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cand)
            return cand

    # если не нашли — создаём рядом со start
    cand = start / ".local-browsers"
    cand.mkdir(parents=True, exist_ok=True)
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cand)
    return cand

_fix_playwright_browsers_path()

def _is_abort_requested(abort_event=None, abort_cb: Optional[Callable[[], bool]] = None) -> bool:
    try:
        if abort_event is not None and abort_event.is_set():
            return True
    except Exception:
        pass
    try:
        return bool(abort_cb and abort_cb())
    except Exception:
        return False

def _raise_if_aborted(abort_event=None, abort_cb: Optional[Callable[[], bool]] = None):
    if _is_abort_requested(abort_event=abort_event, abort_cb=abort_cb):
        raise RuntimeError(ABORTED_ERROR_TEXT)

def wait_for_cloudflare_playwright(page, ui_log_fn, timeout_sec: int = 300, poll_sec: float = 1.0, abort_event=None, abort_cb: Optional[Callable[[], bool]] = None) -> bool:
    t0 = time.time()

    def logp(msg):
        log_msg(ui_log_fn, "\U0001f6e1\ufe0f", msg)

    def is_cf() -> bool:
        try:
            title = (page.title() or "").lower()
        except Exception:
            title = ""
        try:
            html_now = page.content() or ""
        except Exception:
            html_now = ""
        try:
            page_url = str(page.url or "")
        except Exception:
            page_url = ""
        return get_site_runtime(page_url).looks_like_verification(
            html_now, page_title=title, page_url=page_url
        )

    if not is_cf():
        time.sleep(1.0)
        return True

    wait_limit = max(1, int(timeout_sec or 300))
    logp(f"Cloudflare/verify detected. Browser stays open; waiting up to {wait_limit}s.")

    while True:
        if _is_abort_requested(abort_event=abort_event, abort_cb=abort_cb):
            logp("Cloudflare wait aborted by user.")
            raise RuntimeError(ABORTED_ERROR_TEXT)

        elapsed = time.time() - t0
        if elapsed > wait_limit:
            logp(f"Cloudflare wait timeout: {wait_limit}s.")
            return False

        try:
            if not is_cf():
                logp(f"Cloudflare/verify cleared after {elapsed:.0f}s.")
                time.sleep(1.0)
                return True
        except Exception as e:
            log_msg(ui_log_fn, "\u26a0\ufe0f", f"Cloudflare wait poll error: err={e}")

        time.sleep(poll_sec)

def page_has_nonempty_content(page, content_css_list) -> bool:
    # A short chapter is still ready content; only an empty container should keep waiting.
    for css in (content_css_list or []):
        try:
            el = page.query_selector(css)
            if el and chapter_text_is_present(el.inner_text()):
                return True
        except Exception:
            continue
    return False


def wait_for_cf_or_content_playwright(
    page,
    ui_log_fn,
    content_css_list,
    timeout_sec: int = 30,
    poll_sec: float = 1.0,
    abort_event=None,
    abort_cb: Optional[Callable[[], bool]] = None,
    verification_timeout_sec: int = 300,
    content_ready_cb: Optional[Callable[[], bool]] = None,
) -> bool:
    started_at = time.time()
    normal_timeout = max(1, int(timeout_sec or 30))
    verification_timeout = max(1, int(verification_timeout_sec or 300))
    verification_started_at = None
    post_verification_started_at = None
    verification_logged = False

    def logp(msg: str):
        log_msg(ui_log_fn, "\U0001f6e1\ufe0f", msg)

    def has_content() -> bool:
        if callable(content_ready_cb):
            try:
                return bool(content_ready_cb())
            except Exception:
                return False
        return page_has_nonempty_content(page, content_css_list)

    def is_cf() -> bool:
        try:
            title = (page.title() or "").lower()
        except Exception:
            title = ""
        try:
            html_now = page.content() or ""
        except Exception:
            html_now = ""
        try:
            page_url = str(page.url or "")
        except Exception:
            page_url = ""
        return get_site_runtime(page_url).looks_like_verification(
            html_now, page_title=title, page_url=page_url
        )

    while True:
        if _is_abort_requested(abort_event=abort_event, abort_cb=abort_cb):
            logp("Cloudflare wait aborted by user.")
            raise RuntimeError(ABORTED_ERROR_TEXT)

        if has_content():
            if verification_started_at is not None:
                elapsed = time.time() - verification_started_at
                logp(f"Content appeared after verification in {elapsed:.0f}s.")
            time.sleep(0.7)
            return True

        now = time.time()
        cf_now = is_cf()
        if cf_now:
            post_verification_started_at = None
            if verification_started_at is None:
                verification_started_at = now
            if not verification_logged:
                logp(
                    f"Cloudflare/verify detected. Browser stays open; waiting up to "
                    f"{verification_timeout}s for the user/site to finish verification."
                )
                verification_logged = True
            if now - verification_started_at > verification_timeout:
                logp(f"Cloudflare wait timeout: {verification_timeout}s.")
                return False
            time.sleep(poll_sec)
            continue

        if verification_started_at is not None:
            if post_verification_started_at is None:
                post_verification_started_at = now
                logp("Cloudflare/verify cleared. Waiting for page content.")
            if now - post_verification_started_at > normal_timeout:
                logp(f"Content wait timeout after verification: {normal_timeout}s.")
                return False
        elif now - started_at > normal_timeout:
            logp(f"Content wait timeout: {normal_timeout}s.")
            return False

        time.sleep(poll_sec)

def simulate_human_reading(page, ui_log_fn=None):
    """
    Имитация чтения с обязательной дочиткой страницы до конца.
    Особенности:
    - почти всегда идёт вниз до самого низа
    - паузы неровные, без слишком ботского ритма
    - иногда слегка двигает мышь
    - иногда делает маленький откат вверх
    - в финале гарантированно доскролливает до конца
    """
    if not page or page.is_closed():
        return

    started_at = time.time()

    def _safe_sleep(sec: float):
        try:
            time.sleep(max(0.0, float(sec)))
        except Exception:
            pass

    def _elapsed() -> float:
        return time.time() - started_at

    def _time_left(limit_sec: float) -> float:
        return max(0.0, limit_sec - _elapsed())

    def _rand_pause(a: float, b: float, limit_sec: float) -> bool:
        left = _time_left(limit_sec)
        if left <= 0:
            return False
        _safe_sleep(min(random.uniform(a, b), left))
        return _time_left(limit_sec) > 0

    def _page_metrics():
        try:
            return page.evaluate(
                """() => {
                    const de = document.documentElement || {};
                    const body = document.body || {};
                    return {
                        scrollY: window.scrollY || window.pageYOffset || 0,
                        innerH: window.innerHeight || de.clientHeight || 800,
                        scrollH: Math.max(
                            body.scrollHeight || 0,
                            de.scrollHeight || 0,
                            body.offsetHeight || 0,
                            de.offsetHeight || 0,
                            body.clientHeight || 0,
                            de.clientHeight || 0
                        )
                    };
                }"""
            ) or {}
        except Exception:
            return {"scrollY": 0, "innerH": 800, "scrollH": 2000}

    def _move_mouse_soft():
        try:
            vp = page.viewport_size or {"width": 1280, "height": 800}
            w = int(vp.get("width") or 1280)
            h = int(vp.get("height") or 800)

            x1 = random.randint(max(20, int(w * 0.25)), max(40, int(w * 0.75)))
            y1 = random.randint(max(20, int(h * 0.20)), max(40, int(h * 0.75)))
            page.mouse.move(x1, y1, steps=random.randint(8, 18))

            if random.random() < 0.55:
                x2 = max(10, min(w - 10, x1 + random.randint(-120, 120)))
                y2 = max(10, min(h - 10, y1 + random.randint(-80, 80)))
                page.mouse.move(x2, y2, steps=random.randint(5, 14))
        except Exception as e:
            log_msg(ui_log_fn, "⚠️", f"simulate_human_reading mouse move failed: {e}")

    def _scroll_by(delta: int):
        try:
            page.mouse.wheel(0, int(delta))
            return True
        except Exception:
            try:
                page.evaluate("(dy) => window.scrollBy(0, dy)", int(delta))
                return True
            except Exception as e:
                log_msg(ui_log_fn, "⚠️", f"simulate_human_reading scroll failed: {e}")
                return False

    try:
        scenarios = [
            "full_read_fast",
            "full_read_normal",
            "full_read_slow",
        ]
        scenario = random.choices(
            population=scenarios,
            weights=[30, 50, 20],
            k=1
        )[0]

        time_budget = {
            "full_read_fast": random.uniform(4.5, 7.5),
            "full_read_normal": random.uniform(7.0, 11.5),
            "full_read_slow": random.uniform(10.0, 15.0),
        }[scenario]

        log_msg(ui_log_fn, "🚶", f"Имитирую чтение до конца: scenario={scenario}, budget={time_budget:.1f}s")

        if random.random() < 0.70:
            _move_mouse_soft()
            _rand_pause(0.08, 0.25, time_budget)

        metrics = _page_metrics()
        scroll_y = int(metrics.get("scrollY") or 0)
        inner_h = max(1, int(metrics.get("innerH") or 800))
        scroll_h = max(inner_h, int(metrics.get("scrollH") or inner_h))
        max_scroll = max(0, scroll_h - inner_h)

        # короткая страница — всё равно мягко дойти до конца
        if max_scroll <= 120:
            if max_scroll > 0:
                _scroll_by(max_scroll)
            _rand_pause(0.4, 1.1, time_budget)
            return

        last_real_scroll = scroll_y
        no_progress_count = 0

        # Основной проход вниз
        while _time_left(time_budget) > 0:
            metrics = _page_metrics()
            real_scroll = int(metrics.get("scrollY") or 0)
            inner_h = max(1, int(metrics.get("innerH") or inner_h))
            scroll_h = max(inner_h, int(metrics.get("scrollH") or scroll_h))
            max_scroll = max(0, scroll_h - inner_h)

            # если уже у низа — выходим в финальный доскролл
            if real_scroll >= max_scroll - 8:
                break

            remaining = max_scroll - real_scroll

            # чем дальше вниз, тем иногда шаг крупнее
            if remaining > 2200:
                step = random.randint(220, 420)
            elif remaining > 1200:
                step = random.randint(180, 340)
            else:
                step = random.randint(120, 260)

            if random.random() < 0.24:
                if not _rand_pause(0.45, 1.20, time_budget):
                    break

            if not _scroll_by(step):
                break

            if random.random() < 0.30:
                _move_mouse_soft()

            if not _rand_pause(0.18, 0.75, time_budget):
                break

            metrics = _page_metrics()
            new_scroll = int(metrics.get("scrollY") or 0)

            if new_scroll <= last_real_scroll + 3:
                no_progress_count += 1
            else:
                no_progress_count = 0

            last_real_scroll = new_scroll

            # изредка небольшой откат вверх
            if new_scroll > 300 and random.random() < 0.10 and _time_left(time_budget) > 0.5:
                back_step = random.randint(50, 160)
                _scroll_by(-back_step)
                _rand_pause(0.12, 0.35, time_budget)

                metrics = _page_metrics()
                last_real_scroll = int(metrics.get("scrollY") or last_real_scroll)

            # если страница не движется несколько раз подряд — прерываем основной цикл
            if no_progress_count >= 3:
                break

        # Финальный гарантированный доскролл до самого низа
        final_guard = 0
        while final_guard < 20:
            metrics = _page_metrics()
            real_scroll = int(metrics.get("scrollY") or 0)
            inner_h = max(1, int(metrics.get("innerH") or inner_h))
            scroll_h = max(inner_h, int(metrics.get("scrollH") or scroll_h))
            max_scroll = max(0, scroll_h - inner_h)

            remaining = max_scroll - real_scroll
            if remaining <= 8:
                break

            step = min(remaining, random.randint(220, 500))
            if not _scroll_by(step):
                break

            _safe_sleep(random.uniform(0.08, 0.22))
            final_guard += 1

        # иногда в самом низу короткая пауза
        _safe_sleep(random.uniform(0.25, 0.90))

        # на всякий случай добиваем js-скроллом прямо в низ
        try:
            page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight || document.body.scrollHeight || 999999)")
            _safe_sleep(random.uniform(0.15, 0.40))
        except Exception:
            pass

    except Exception as e:
        log_msg(ui_log_fn, "⚠️", f"simulate_human_reading failed: {e}")

class PlaywrightSession:
    def __init__(
        self,
        user_data_dir: str,
        headless: bool = False,
        account_id: int | None = None,
        locale: Optional[str] = None,
        timezone_id: Optional[str] = None,
        proxy: Optional[dict] = None
    ):
        self.user_data_dir = user_data_dir
        self.headless = headless
        self.account_id = int(account_id) if account_id else None
        self.locale = locale or "ru-RU"
        self.timezone_id = timezone_id or "Europe/Amsterdam"
        self.proxy = proxy

        self._p = None
        self._ctx = None
        self._page = None
        self._lease = None
        self._started = False

    def start(self, ui_log_fn=None):
        from pathlib import Path
        from playwright.sync_api import sync_playwright

        ui_log_fn = ui_log_fn or (lambda x: None)

        if self._started and self._ctx and self._page and not self._page.is_closed():
            return

        ensure_dir(self.user_data_dir)

        if self.account_id is None:
            raise ValueError("account_id is required for shared profile")

        started_ok = False
        self._lease = acquire_profile(Path(self.user_data_dir), int(self.account_id))

        try:
            ensure_fresh_profile(Path(self.user_data_dir), int(self.account_id))
            write_profile_marker(Path(self.user_data_dir), int(self.account_id))

            self._p = sync_playwright().start()

            launch_kwargs = {
                "user_data_dir": self.user_data_dir,
                "headless": self.headless,
                "locale": self.locale,
                "timezone_id": self.timezone_id,
                "viewport": {"width": 1366, "height": 768},
                "ignore_https_errors": False,
                "args": [
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            }

            if self.proxy:
                launch_kwargs["proxy"] = self.proxy

            log_msg(
                ui_log_fn,
                "🌐",
                f"Запускаю Playwright persistent context без CDP-порта: profile={self.user_data_dir}"
            )

            self._ctx = self._p.chromium.launch_persistent_context(**launch_kwargs)

            try:
                self._ctx.set_default_timeout(60000)
            except Exception:
                pass

            pages = list(self._ctx.pages or [])
            self._page = pages[0] if pages else self._ctx.new_page()

            try:
                self._page.set_viewport_size({"width": 1366, "height": 768})
            except Exception:
                pass

            try:
                self._page.set_extra_http_headers({
                    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"
                })
            except Exception:
                pass

            self._started = True
            started_ok = True

        except ProfileInUseError as e:
            log_msg(ui_log_fn, "⛔", get_profile_busy_user_message())
            log_msg(
                ui_log_fn,
                "🧷",
                f"profile_busy: profile_dir={self.user_data_dir} "
                f"lock={get_profile_lock_path(Path(self.user_data_dir))} err={e}"
            )
            raise RuntimeError(f"profile_busy: profile_dir={self.user_data_dir}; err={e}")

        except Exception:
            log_msg(ui_log_fn, "❌", traceback.format_exc())
            raise

        finally:
            if not started_ok:
                self.close()

    def close(self):
        self._started = False
        self._safe_close_context()
        self._safe_stop_playwright()
        self._safe_release_lease()
        self._page = None

    @property
    def page(self):
        return self._page

    def goto_get_html_wait(
        self,
        url: str,
        ui_log_fn,
        content_css_list,
        timeout_sec: int = 60,
        abort_event=None,
        abort_cb: Optional[Callable[[], bool]] = None
    ) -> str:
        if self._page is None or self._page.is_closed():
            self._page = self._ctx.new_page()

        page = self._page

        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        log_msg(ui_log_fn, "🌐", f"Playwright goto: {url}")

        page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=max(1, int(timeout_sec)) * 1000,
        )

        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        wait_for_cf_or_content_playwright(
            page,
            ui_log_fn=ui_log_fn,
            content_css_list=content_css_list or [],
            timeout_sec=timeout_sec,
            poll_sec=1.0,
            abort_event=abort_event,
            abort_cb=abort_cb,
        )

        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        try:
            simulate_human_reading(page, ui_log_fn=ui_log_fn)
        except Exception as e:
            log_msg(ui_log_fn, "⚠️", f"simulate_human_reading skipped: {e}")

        return page.content()

    def _safe_close_context(self) -> None:
        ctx = self._ctx
        self._ctx = None

        try:
            if ctx is not None:
                ctx.close()
        except Exception:
            pass

    def _safe_stop_playwright(self) -> None:
        p = self._p
        self._p = None

        try:
            if p is not None:
                p.stop()
        except Exception:
            pass

    def _safe_release_lease(self) -> None:
        lease = self._lease
        self._lease = None

        try:
            if lease is not None:
                release_profile(lease)
        except Exception:
            pass

def _pick_free_tcp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port

def _wait_cdp_http_ready(port: int, timeout_sec: int = 20) -> str:
    deadline = time.time() + max(1, timeout_sec)
    last_err = None
    url = f"http://127.0.0.1:{port}/json/version"

    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=1.5)
            r.raise_for_status()
            data = r.json()
            ws = (data.get("webSocketDebuggerUrl") or "").strip()
            if ws:
                return ws
        except Exception as e:
            last_err = e
        time.sleep(0.35)

    raise RuntimeError(f"CDP endpoint не поднялся на порту {port}: {last_err}")

class ExternalChromeSession:
    """
    Запускает реальный внешний Chrome с remote debugging и подключается к нему по CDP.
    Это не launch_persistent_context, а attach к настоящему Chrome.

    ВАЖНО:
    - работает через тот же lease/lock профиля, что и остальные модули
    - human simulation включается не всегда, а по вероятности
    - умеет мягко закрывать внешний Chrome и освобождать профиль
    """

    def __init__(
        self,
        chrome_exe: str,
        user_data_dir: str,
        start_url: str = "about:blank",
        account_id: int | None = None,
        locale: Optional[str] = None,
        timezone_id: Optional[str] = None,
        proxy: Optional[dict] = None,
        keep_browser_open: bool = False,
        human_sim_chance: float = 0.23,
        enable_human_simulation: bool = True,
    ):
        self.chrome_exe = chrome_exe
        self.user_data_dir = user_data_dir
        self.start_url = start_url or "about:blank"
        self.account_id = int(account_id) if account_id else None
        self.locale = locale
        self.timezone_id = timezone_id
        self.proxy = proxy
        self.keep_browser_open = bool(keep_browser_open)
        self.human_sim_chance = max(0.0, min(1.0, float(human_sim_chance or 0.0)))
        self.enable_human_simulation = bool(enable_human_simulation)

        self._p = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._chrome_proc = None
        self._cdp_port = None
        self._started = False
        self._lease = None

        self._window_width = None
        self._window_height = None
        self._window_x = None
        self._window_y = None

    def start(self, ui_log_fn=None):
        ui_log_fn = ui_log_fn or (lambda x: None)

        if self._started and self._ctx and self._page:
            return

        if not self.chrome_exe or not os.path.isfile(self.chrome_exe):
            raise RuntimeError(f"Не найден chrome.exe: {self.chrome_exe!r}")

        ensure_dir(self.user_data_dir)

        started_ok = False
        self._lease = None

        try:
            if self.account_id is not None:
                self._lease = acquire_profile(Path(self.user_data_dir), int(self.account_id))
                ensure_fresh_profile(Path(self.user_data_dir), int(self.account_id))
                write_profile_marker(Path(self.user_data_dir), int(self.account_id))

            self._cdp_port = _pick_free_tcp_port()

            self._window_width = random.randint(1180, 1680)
            self._window_height = random.randint(720, 980)
            self._window_x = random.randint(0, 280)
            self._window_y = random.randint(0, 120)

            args = [
                self.chrome_exe,
                f"--user-data-dir={self.user_data_dir}",
                "--profile-directory=Default",
                f"--remote-debugging-port={self._cdp_port}",
                "--remote-allow-origins=*",
                "--no-first-run",
                "--no-default-browser-check",
                f"--window-size={self._window_width},{self._window_height}",
                f"--window-position={self._window_x},{self._window_y}",
                "--new-window",
                self.start_url,
            ]

            log_msg(
                ui_log_fn,
                "🌐",
                f"Запускаю внешний Chrome: port={self._cdp_port} "
                f"window={self._window_width}x{self._window_height}+{self._window_x}+{self._window_y}"
            )

            self._chrome_proc = subprocess.Popen(args, close_fds=True)

            _wait_cdp_http_ready(self._cdp_port, timeout_sec=25)

            self._p = sync_playwright().start()
            self._browser = self._p.chromium.connect_over_cdp(f"http://127.0.0.1:{self._cdp_port}")

            deadline = time.time() + 10
            while time.time() < deadline:
                contexts = list(self._browser.contexts)
                if contexts:
                    self._ctx = contexts[0]
                    break
                time.sleep(0.2)

            if self._ctx is None:
                raise RuntimeError("Не удалось получить browser context у внешнего Chrome по CDP")

            self._page = self._pick_best_page(expected_url=self.start_url)
            if self._page is None:
                self._page = self._ctx.new_page()

            if stealth_sync and self._page is not None:
                try:
                    stealth_sync(self._page)
                except Exception:
                    pass

            started_ok = True
            self._started = True

        except ProfileInUseError as e:
            log_msg(ui_log_fn, "⛔", get_profile_busy_user_message())
            log_msg(
                ui_log_fn,
                "🧷",
                f"profile_busy: profile_dir={self.user_data_dir} "
                f"lock={get_profile_lock_path(Path(self.user_data_dir))} err={e}"
            )
            raise RuntimeError(f"profile_busy: profile_dir={self.user_data_dir}; err={e}")

        finally:
            if not started_ok:
                self.close()

    def _pick_best_page(self, expected_url: str = ""):
        pages = list(self._ctx.pages or [])
        if not pages:
            return None

        expected_url = (expected_url or "").strip()

        if expected_url:
            for p in reversed(pages):
                try:
                    if (p.url or "").strip() == expected_url:
                        return p
                except Exception:
                    pass

            for p in reversed(pages):
                try:
                    if expected_url in (p.url or ""):
                        return p
                except Exception:
                    pass

        for p in reversed(pages):
            try:
                u = (p.url or "").strip().lower()
            except Exception:
                u = ""
            if u and not u.startswith("chrome://") and not u.startswith("devtools://"):
                return p

        return pages[-1]

    def close(self):
        self._started = False

        page = self._page
        self._page = None
        try:
            if page is not None and not page.is_closed():
                page.close()
        except Exception:
            pass

        browser = self._browser
        self._browser = None
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass

        p = self._p
        self._p = None
        try:
            if p is not None:
                p.stop()
        except Exception:
            pass

        proc = self._chrome_proc
        self._chrome_proc = None
        try:
            if not self.keep_browser_open and proc is not None:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=7)
                    except Exception:
                        proc.kill()
                        try:
                            proc.wait(timeout=3)
                        except Exception:
                            pass
        except Exception:
            pass

        # Даем профилю коротко стабилизироваться после внешнего Chrome
        try:
            if not self.keep_browser_open:
                time.sleep(0.8)
        except Exception:
            pass

        lease = self._lease
        self._lease = None
        try:
            if lease is not None:
                release_profile(lease)
        except Exception:
            pass

        self._ctx = None
        self._cdp_port = None

    @property
    def page(self):
        return self._page

    def goto_get_html_wait(
        self,
        url: str,
        ui_log_fn,
        content_css_list,
        timeout_sec: int = 60,
        abort_event=None,
        abort_cb: Optional[Callable[[], bool]] = None,
        allow_human_simulation: Optional[bool] = None,
    ) -> str:
        page = self._page
        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        if page is None or page.is_closed():
            if self._ctx is None:
                raise RuntimeError("External Chrome context is not initialized")
            page = self._ctx.new_page()
            self._page = page

        page.goto(url, wait_until="domcontentloaded", timeout=timeout_sec * 1000)
        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        wait_for_cf_or_content_playwright(
            page,
            ui_log_fn=ui_log_fn,
            content_css_list=content_css_list or [],
            timeout_sec=timeout_sec,
            poll_sec=1.0,
            abort_event=abort_event,
            abort_cb=abort_cb,
        )
        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)
        # случайная пауза между переходами (имитация чтения)
        delay = random.uniform(0.9, 2.2)
        log_msg(ui_log_fn, "⏳", f"Random delay {delay:.2f}s")
        time.sleep(delay)

        use_human_sim = self.enable_human_simulation
        if allow_human_simulation is not None:
            use_human_sim = bool(allow_human_simulation)

        if use_human_sim and random.random() < self.human_sim_chance:
            log_msg(ui_log_fn, "🚶", "Сработала human-reading simulation (external_chrome).")
            try:
                simulate_human_reading(page, ui_log_fn)
            except Exception as e:
                log_msg(ui_log_fn, "⚠️", f"simulate_human_reading failed (external_chrome): {e}")
            _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        return page.content()
