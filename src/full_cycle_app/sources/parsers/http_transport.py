from __future__ import annotations

from dataclasses import dataclass
from html import unescape
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
import queue
import random
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .chapter_storage import unpack_page
from .chapter_pipeline import build_chapter_execution_plan, extract_chapter_page, next_chapter_page_url
from .site_runtime import SiteParserRuntime, get_site_runtime
from .text_policy import chapter_text_is_present, configured_short_text_warning_len, is_short_chapter_text


HTTP_DIRECT = "HTTP_DIRECT"
BROWSER_FETCH = "BROWSER_FETCH"
BROWSER_NAV = "BROWSER_NAV"


@dataclass(frozen=True, slots=True)
class SourceFetchResult:
    html: str
    final_url: str
    mode: str
    status_code: int = 200


class SourceTransportStopped(RuntimeError):
    """Cooperative source-transport cancellation requested by the operator."""


class SourceHttpTransport:
    def __init__(self, session: requests.Session | None = None, *, log_fn=None):
        # Создаёт reusable requests.Session для дешёвого HTTP-first source transport.
        self.session = session or requests.Session()
        self._log_fn = log_fn
        self._next_allowed_at: dict[str, float] = {}
        self._pacing_multiplier: dict[str, float] = {}
        self._pacing_success_streak: dict[str, int] = {}
        # Indirection makes pacing deterministic in regression tests without real sleeps.
        self._sleep = time.sleep
        self._monotonic = time.monotonic
        self._uniform = random.uniform
        self._stop_flag = None
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7,zh-CN;q=0.6",
                "Cache-Control": "no-cache",
            }
        )

    def _log(self, message: str) -> None:
        if callable(self._log_fn):
            self._log_fn(str(message or ""))

    def set_stop_flag(self, stop_flag) -> None:
        # Worker injects its cooperative stop predicate after construction so existing tests/mocks remain compatible.
        self._stop_flag = stop_flag if callable(stop_flag) else None

    def stop_requested(self) -> bool:
        flag = self._stop_flag
        if not callable(flag):
            return False
        try:
            return bool(flag())
        except Exception:
            return False

    def _sleep_interruptibly(self, seconds: float) -> None:
        wait = max(0.0, float(seconds or 0.0))
        if wait <= 0:
            return
        # Keep the legacy single sleep when no stop predicate exists (also preserves deterministic tests).
        if not callable(self._stop_flag):
            self._sleep(wait)
            return
        deadline = self._monotonic() + wait
        while True:
            if self.stop_requested():
                self._log("[CHINA_PARSE][RATE_LIMIT] wait interrupted by stop")
                raise SourceTransportStopped("source transport stopped by user")
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return
            self._sleep(min(0.10, remaining))

    def _request_interruptibly(self, url: str, *, timeout: int):
        # requests does not expose cross-thread cancellation for an in-flight socket.
        # When a worker has a stop predicate, isolate the blocking call in a daemon
        # thread so the source worker can honor Stop within one polling interval.
        if not callable(self._stop_flag):
            return self.session.get(url, timeout=timeout, allow_redirects=True)

        result_queue: queue.Queue = queue.Queue(maxsize=1)

        def run_request() -> None:
            try:
                result = (True, self.session.get(url, timeout=timeout, allow_redirects=True))
            except Exception as exc:
                result = (False, exc)
            try:
                result_queue.put_nowait(result)
            except queue.Full:
                pass

        thread = threading.Thread(target=run_request, name='source-http-request', daemon=True)
        thread.start()
        while True:
            if self.stop_requested():
                self._log('[CHINA_PARSE][HTTP] active request detached by stop')
                raise SourceTransportStopped('source transport stopped by user')
            try:
                ok, value = result_queue.get(timeout=0.10)
            except queue.Empty:
                continue
            if ok:
                return value
            raise value

    @staticmethod
    def _domain(url: str, site: SiteParserRuntime) -> str:
        return str(site.domain or urlparse(str(url or "")).netloc or "-").lower().removeprefix("www.")

    @staticmethod
    def _retry_after_seconds(response: Any) -> float:
        headers = getattr(response, "headers", {}) or {}
        raw = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
        if not raw:
            return 0.0
        try:
            return max(0.0, min(300.0, float(raw)))
        except (TypeError, ValueError):
            pass
        try:
            moment = parsedate_to_datetime(raw)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return max(0.0, min(300.0, (moment - datetime.now(timezone.utc)).total_seconds()))
        except Exception:
            return 0.0

    def _wait_for_domain(self, domain: str, *, reason: str = "pacing") -> None:
        if self.stop_requested():
            raise SourceTransportStopped("source transport stopped by user")
        ready_at = float(self._next_allowed_at.get(domain, 0.0) or 0.0)
        wait_sec = max(0.0, ready_at - self._monotonic())
        if wait_sec <= 0:
            return
        self._log(
            f"[CHINA_PARSE][RATE_LIMIT] domain={domain} | {reason} | "
            f"wait={wait_sec:.2f}s"
        )
        self._sleep_interruptibly(wait_sec)

    def _schedule_normal_pacing(self, domain: str, site: SiteParserRuntime) -> None:
        low, high = site.http_request_delay_range()
        if high <= 0:
            self._next_allowed_at.pop(domain, None)
            return
        multiplier = max(1.0, float(self._pacing_multiplier.get(domain, 1.0) or 1.0))
        low *= multiplier
        high *= multiplier
        delay = self._uniform(low, high) if high > low else low
        self._next_allowed_at[domain] = self._monotonic() + max(0.0, float(delay))

    def _note_rate_limit(self, domain: str, site: SiteParserRuntime) -> None:
        bump = site.http_429_pacing_multiplier()
        maximum = max(1.0, site.http_429_pacing_max_multiplier())
        if bump <= 1.0 or maximum <= 1.0:
            return
        current = max(1.0, float(self._pacing_multiplier.get(domain, 1.0) or 1.0))
        updated = min(maximum, current * bump)
        self._pacing_success_streak[domain] = 0
        if updated > current + 1e-9:
            self._pacing_multiplier[domain] = updated
            self._log(
                f"[CHINA_PARSE][RATE_LIMIT] domain={domain} | adaptive pacing x{updated:.2f}"
            )

    def _note_success(self, domain: str, site: SiteParserRuntime) -> None:
        current = max(1.0, float(self._pacing_multiplier.get(domain, 1.0) or 1.0))
        recovery = site.http_pacing_recovery_successes()
        if current <= 1.0 or recovery <= 0:
            return
        streak = int(self._pacing_success_streak.get(domain, 0) or 0) + 1
        if streak < recovery:
            self._pacing_success_streak[domain] = streak
            return
        # Recover conservatively: one successful window removes one previous
        # 429 bump. Repeated throttling therefore slows a long batch, while a
        # stable site eventually returns to its normal profile rate.
        bump = max(1.0, site.http_429_pacing_multiplier())
        updated = max(1.0, current / bump)
        self._pacing_success_streak[domain] = 0
        if updated <= 1.0 + 1e-9:
            self._pacing_multiplier.pop(domain, None)
            updated = 1.0
        else:
            self._pacing_multiplier[domain] = updated
        self._log(
            f"[CHINA_PARSE][RATE_LIMIT] domain={domain} | pacing recovery x{updated:.2f}"
        )

    def fetch(self, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
        # Получает статический HTML без запуска Chrome. Для сайтов, явно
        # объявивших rate-limit policy, выдерживает межзапросную паузу и делает
        # bounded retry HTTP 429 после cooldown вместо мгновенного retry-storm.
        clean_url = str(url or "").strip()
        site = get_site_runtime(clean_url)
        domain = self._domain(clean_url, site)
        cooldowns = site.http_429_cooldown_schedule_sec()
        timeout = max(3, int(timeout_sec or 20))

        for attempt in range(len(cooldowns) + 1):
            if self.stop_requested():
                raise SourceTransportStopped("source transport stopped by user")
            self._wait_for_domain(domain)
            if self.stop_requested():
                raise SourceTransportStopped("source transport stopped by user")
            response = self._request_interruptibly(clean_url, timeout=timeout)
            if self.stop_requested():
                raise SourceTransportStopped("source transport stopped by user")
            status = int(getattr(response, "status_code", 0) or 0)

            if status == 429 and attempt < len(cooldowns):
                self._note_rate_limit(domain, site)
                profile_delay = float(cooldowns[attempt])
                retry_after = self._retry_after_seconds(response)
                cooldown = max(profile_delay, retry_after)
                self._next_allowed_at[domain] = self._monotonic() + cooldown
                self._log(
                    f"[CHINA_PARSE][RATE_LIMIT] domain={domain} | HTTP 429 | "
                    f"cooldown={cooldown:.2f}s | retry={attempt + 1}/{len(cooldowns)}"
                    + (f" | Retry-After={retry_after:.2f}s" if retry_after > 0 else "")
                )
                continue

            response.raise_for_status()
            html = str(response.text or "")
            if not html.strip():
                raise RuntimeError("HTTP_DIRECT returned empty body")
            self._note_success(domain, site)
            self._schedule_normal_pacing(domain, site)
            return SourceFetchResult(
                html=html,
                final_url=str(response.url or clean_url),
                mode=HTTP_DIRECT,
                status_code=status,
            )

        raise RuntimeError(f"HTTP_DIRECT exhausted rate-limit retries for {clean_url}")

    def close(self) -> None:
        # Закрывает underlying requests session после batch worker lifecycle.
        self.session.close()


def browser_context_fetch(session: Any, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
    # Использует Playwright BrowserContext.request с cookies профиля без навигации видимой вкладки.
    context = getattr(session, "_ctx", None)
    request = getattr(context, "request", None)
    if request is None:
        raise RuntimeError("BROWSER_FETCH request context is unavailable")
    response = request.get(str(url or ""), timeout=max(3, int(timeout_sec or 20)) * 1000)
    status = int(getattr(response, "status", 0) or 0)
    if status >= 400:
        raise RuntimeError(f"BROWSER_FETCH HTTP {status}")
    html = str(response.text() or "")
    if not html.strip():
        raise RuntimeError("BROWSER_FETCH returned empty body")
    return SourceFetchResult(html=html, final_url=str(getattr(response, "url", "") or url), mode=BROWSER_FETCH, status_code=status)


def chapter_selector_parts(selectors: Any) -> tuple[str, list[str]]:
    # Нормализует existing SiteSelectors/dict в один content CSS и плоский remove-list.
    if not selectors:
        return "body", []
    if isinstance(selectors, dict):
        content_css = selectors.get("content_css") or "body"
        remove_css = selectors.get("remove_css") or []
    else:
        content_css = getattr(selectors, "content_css", "body") or "body"
        remove_css = getattr(selectors, "remove_css", []) or []
    if isinstance(content_css, list):
        content = ", ".join(str(value).strip() for value in content_css if str(value).strip()) or "body"
    else:
        content = str(content_css or "body").strip() or "body"
    flat: list[str] = []
    values = [remove_css] if isinstance(remove_css, str) else list(remove_css or [])
    for value in values:
        nested = value if isinstance(value, list) else [value]
        flat.extend(str(item or "").strip() for item in nested if str(item or "").strip())
    return content, flat


def chapter_requires_navigation(selectors: Any) -> bool:
    # Запрещает non-navigation transport для multi-page chapter profiles, чтобы не обрезать продолжение главы.
    if not selectors:
        return False
    if isinstance(selectors, dict):
        next_css = selectors.get("next_css") or []
        max_pages = int(selectors.get("max_pages") or 1)
    else:
        next_css = getattr(selectors, "next_css", []) or []
        max_pages = int(getattr(selectors, "max_pages", 1) or 1)
    values = [next_css] if isinstance(next_css, str) else list(next_css or [])
    return max_pages > 1 and any(str(value or "").strip() for value in values)


def chapter_min_text_len(selectors: Any) -> int:
    # Backward-compatible name: this value is now a warning threshold, not a hard reject gate.
    return configured_short_text_warning_len(selectors, default=0)


def parse_chapter_html(html_text: str, *, title: str, url: str, selectors: Any) -> dict[str, str]:
    # One static-page parser for every source. Built-in site profiles override stale
    # caller selectors; extraction/cleanup/validation can be customized in site_*.py.
    plan = build_chapter_execution_plan(url, selectors)
    if not plan.site.chapter_html_usable(
        html_text,
        page_url=url,
        content_css=list(plan.selectors.content_css or []),
    ):
        raise ValueError(f"HTML главы не готов для извлечения: {plan.site.domain or url}")

    page = extract_chapter_page(
        html_text,
        page_url=url,
        plan=plan,
        title_hint=title,
    )
    clean_title = str(title or page.logical_title or page.page_title or "").strip()
    return {
        "title": clean_title,
        "url": str(url or "").strip(),
        "text": page.text,
        "block": f"=== {clean_title} ===\n\n{page.text}\n\n",
        "warning": page.warning,
    }

def _fetch_paginated_chapter_without_navigation(
    *,
    site: SiteParserRuntime,
    start_url: str,
    title: str,
    selectors: Any,
    mode: str,
    http_transport: SourceHttpTransport,
    external_session: Any,
    timeout_sec: int,
) -> dict[str, str]:
    # Only an explicit per-site chapter_next_page_url hook is trusted on cheap
    # transports. This prevents a generic "next" button from silently joining the
    # next logical chapter.
    plan = build_chapter_execution_plan(start_url, selectors)
    if not site.has_custom_chapter_pagination:
        raise RuntimeError("multi-page chapter requires site-owned pagination hook")

    max_pages = max(1, int(plan.selectors.max_pages or 1))
    current = str(start_url or "").strip()
    visited: set[str] = set()
    texts: list[str] = []
    last_url = current
    next_url = ""
    warnings: list[str] = []

    for _page_no in range(1, max_pages + 1):
        if not current or current in visited:
            break
        visited.add(current)
        if mode == HTTP_DIRECT:
            fetched = http_transport.fetch(current, timeout_sec=timeout_sec)
        elif mode == BROWSER_FETCH:
            if external_session is None:
                raise RuntimeError("BROWSER_FETCH requires external session")
            fetched = browser_context_fetch(external_session, current, timeout_sec=timeout_sec)
        else:
            raise ValueError(f"Unsupported non-navigation transport: {mode}")

        effective_url = str(fetched.final_url or current)
        if not plan.site.chapter_html_usable(
            fetched.html,
            page_url=effective_url,
            content_css=list(plan.selectors.content_css or []),
        ):
            raise RuntimeError(f"{mode} returned unusable chapter HTML")
        page = extract_chapter_page(
            fetched.html,
            page_url=effective_url,
            plan=plan,
            title_hint=title,
        )
        if chapter_text_is_present(page.text):
            texts.append(page.text)
        if page.warning:
            warnings.append(page.warning)
        last_url = effective_url
        next_url = next_chapter_page_url(
            fetched.html,
            page_url=effective_url,
            plan=plan,
            logical_url=start_url,
            title_hint=title,
        )
        if not next_url:
            break
        current = next_url
    else:
        if next_url:
            raise RuntimeError(f"{site.domain or 'site'} chapter pagination exceeds max_pages={max_pages}")

    text = "\n\n".join(part for part in texts if part).strip()
    valid, final_warning = plan.site.validate_chapter_text(
        text,
        title=title,
        page_url=last_url,
        selectors=plan.selectors,
    )
    if not valid:
        raise ValueError("Пустой или невалидный текст главы")
    warning = final_warning or (warnings[0] if warnings else "")
    clean_title = str(title or "").strip()
    return {
        "title": clean_title,
        "url": last_url,
        "text": text,
        "block": f"=== {clean_title} ===\n\n{text}\n\n",
        "warning": warning,
    }

def _normalized_saved_page(block: str) -> str:
    # Нормализует сохранённую existing-page для точного adjacent duplicate comparison.
    parsed = unpack_page(block)
    if str(parsed.get("status") or "") != "saved":
        return ""
    text = unescape(str(parsed.get("text") or "")).lower().replace("\u3000", " ")
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    return text.strip()


def drop_adjacent_duplicate_pages(pages: list[str]) -> tuple[list[str], int]:
    # Удаляет точные соседние дубли внутри дешёвого HTTP/BROWSER_FETCH chunk.
    out: list[str] = []
    previous = ""
    removed = 0
    for page in pages:
        current = _normalized_saved_page(page)
        if current and previous and current == previous:
            removed += 1
            continue
        out.append(page)
        if current:
            previous = current
    return out, removed


def fetch_chunk_without_navigation(
    entries: list[dict],
    *,
    selectors: Any,
    mode: str,
    http_transport: SourceHttpTransport,
    external_session: Any = None,
    timeout_sec: int = 20,
    log_fn=None,
    stop_flag=None,
) -> tuple[list[str], int]:
    # Collect a chunk with one non-navigation transport. Each entry resolves its
    # own site-owned chapter plan, so stale UI/config selectors cannot diverge from
    # builtin_sites/site_*.py.
    pages: list[str] = []
    for entry in entries:
        if callable(stop_flag) and bool(stop_flag()):
            break
        url = str(entry.get("chapter_url") or "").strip()
        title = str(entry.get("chapter_title") or "").strip()
        if not url:
            raise ValueError("Пустой chapter_url")

        plan = build_chapter_execution_plan(url, selectors)
        effective_timeout = max(3, int(timeout_sec or plan.http_timeout_sec))
        requires_pagination = int(plan.selectors.max_pages or 1) > 1 and bool(plan.selectors.next_css)

        try:
            if requires_pagination:
                if not plan.site.has_custom_chapter_pagination:
                    raise RuntimeError("chapter profile requires BROWSER_NAV for generic multi-page continuation")
                parsed = _fetch_paginated_chapter_without_navigation(
                    site=plan.site,
                    start_url=url,
                    title=title,
                    selectors=plan.selectors,
                    mode=mode,
                    http_transport=http_transport,
                    external_session=external_session,
                    timeout_sec=effective_timeout,
                )
            else:
                if mode == HTTP_DIRECT:
                    fetched = http_transport.fetch(url, timeout_sec=effective_timeout)
                elif mode == BROWSER_FETCH:
                    if external_session is None:
                        raise RuntimeError("BROWSER_FETCH requires external session")
                    fetched = browser_context_fetch(external_session, url, timeout_sec=effective_timeout)
                else:
                    raise ValueError(f"Unsupported non-navigation transport: {mode}")

                effective_url = str(fetched.final_url or url)
                if not plan.site.chapter_html_usable(
                    fetched.html,
                    page_url=effective_url,
                    content_css=list(plan.selectors.content_css or []),
                ):
                    raise RuntimeError(f"{mode} returned unusable chapter HTML")
                page = extract_chapter_page(
                    fetched.html,
                    page_url=effective_url,
                    plan=plan,
                    title_hint=title,
                )
                parsed = {
                    "title": title,
                    "url": effective_url,
                    "text": page.text,
                    "block": f"=== {title} ===\n\n{page.text}\n\n",
                    "warning": page.warning,
                }
        except SourceTransportStopped:
            break

        warning = str(parsed.get("warning") or "")
        if warning and callable(log_fn):
            log_fn(
                f"[CHINA_PARSE] WARNING short chapter accepted | "
                f"title={title} | len={len(parsed['text'])} | "
                f"warn_below={configured_short_text_warning_len(plan.selectors)}"
            )
        pages.append(parsed["block"])
        if callable(stop_flag) and bool(stop_flag()):
            break
    return drop_adjacent_duplicate_pages(pages)

