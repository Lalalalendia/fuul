from __future__ import annotations

from dataclasses import dataclass
from inspect import Parameter, signature
from types import ModuleType
from typing import Any, Callable
from urllib.parse import urlparse

from .content import looks_like_verification as _generic_looks_like_verification
from .text_policy import chapter_text_is_present, configured_short_text_warning_len, is_short_chapter_text
from .site_profiles import (
    SiteParserProfile,
    expand_profile_toc,
    extract_profile_toc_entries,
    get_site_parser_profile,
    normalize_profile_domain,
)
from .builtin_sites import registry as builtin_registry


_GENERIC_BOOK_MARKERS = (
    'class="booknav2"',
    'class="bookbox"',
    'id="li_info"',
    'id="tab_info"',
    'class="infolist"',
    "<h1",
)
_GENERIC_TOC_READY_CSS = (
    "#allchapter li a",
    "#tab_chapters ul li a",
    "ul.gustime li a",
    ".catalog li a",
    ".catalog a",
)
_GENERIC_EXPAND_READY_CSS = ("a#loadmore", "#loadmore", "a.more-btn")


def _call_hook_compat(hook, /, *args, **kwargs):
    """Call a built-in hook with only keyword arguments it declares.

    Site hook APIs grow conservatively; older built-ins keep working without
    needing no-op signature edits every time a new optional context value is
    added. Hooks with **kwargs receive the full context.
    """
    try:
        params = signature(hook).parameters
    except Exception:
        return hook(*args, **kwargs)
    if any(param.kind is Parameter.VAR_KEYWORD for param in params.values()):
        return hook(*args, **kwargs)
    supported = {key: value for key, value in kwargs.items() if key in params}
    return hook(*args, **supported)


_GENERIC_MISSING_MARKERS = (
    "not found",
    "error 404",
    "404 error",
    "页面不存在",
    "章节不存在",
    "内容不存在",
    "该书不存在",
    "书籍不存在",
)


@dataclass(slots=True)
class TocCollection:
    entries: list[dict]
    pages: list[str]


@dataclass(slots=True, frozen=True)
class BrowserReadiness:
    """Normalized readiness decision returned by a site module.

    ``ready=None`` means the site did not override the generic readiness rules.
    ``settle_ms`` is a small delay after readiness was reached, while ``poll_ms``
    controls how quickly the generic worker asks again when the page is not ready.
    """

    ready: bool | None = None
    settle_ms: int = 600
    poll_ms: int = 350


@dataclass(slots=True)
class SiteParserRuntime:
    """Runtime behavior for one source site.

    The data contract lives in ``SiteParserProfile``. Optional executable hooks
    live in the same ``builtin_sites/site_<domain>.py`` module as that profile.
    Generic parser code talks only to this runtime object and therefore never
    needs domain-specific ``if domain == ...`` branches.
    """

    domain: str
    profile: SiteParserProfile | None
    module: ModuleType | None

    def _flag(self, name: str, default: bool = False) -> bool:
        if self.module is None:
            return bool(default)
        return bool(getattr(self.module, name, default))

    def _hook(self, name: str) -> Callable[..., Any] | None:
        if self.module is None:
            return None
        hook = getattr(self.module, name, None)
        return hook if callable(hook) else None

    @property
    def toc_first(self) -> bool:
        return self._flag("TOC_FIRST", False)

    @property
    def toc_can_supply_metadata(self) -> bool:
        return self._flag("TOC_CAN_SUPPLY_METADATA", False)

    @property
    def allow_saved_probe_metadata(self) -> bool:
        return self._flag("ALLOW_SAVED_PROBE_METADATA", False)

    @property
    def allow_root_metadata_failure_with_valid_toc(self) -> bool:
        return self._flag("ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC", False)

    @property
    def china_manager_exact_text_flow(self) -> bool:
        """Use the preserved ChinaManager chapter-walk algorithm for this site."""
        return self._flag("CHINA_MANAGER_EXACT_TEXT_FLOW", False)

    @property
    def dynamic_toc(self) -> bool:
        if self.module is not None and hasattr(self.module, "DYNAMIC_TOC"):
            return bool(getattr(self.module, "DYNAMIC_TOC"))
        return bool(self.profile is not None and self.profile.toc_expand_css)

    @property
    def has_browser_toc_expansion(self) -> bool:
        return bool(self._hook("expand_toc") or (self.profile is not None and self.profile.toc_expand_css))

    @property
    def has_browser_toc_collector(self) -> bool:
        """Whether the site owns browser-native catalogue pagination.

        Static transports may safely fetch advertised catalogue URLs directly.
        Some protected sites, however, require the same in-page navigation that a
        user performs in Chrome.  Those rules belong to the site module rather
        than to the common worker.
        """
        return self._hook("collect_toc_entries_browser") is not None

    @property
    def has_custom_toc_extractor(self) -> bool:
        return self._hook("extract_toc_entries") is not None

    @property
    def has_custom_chapter_pagination(self) -> bool:
        return self._hook("chapter_next_page_url") is not None

    @property
    def has_chapter_pagination(self) -> bool:
        if self.has_custom_chapter_pagination:
            return True
        cfg = self.chapter_selector_dict()
        return bool(int(cfg.get("max_pages") or 1) > 1 and cfg.get("next_css"))

    def chapter_selector_dict(self, fallback: Any = None) -> dict[str, Any]:
        """Return the authoritative chapter parser settings for this site.

        Built-in/custom ``SiteParserProfile`` data wins over caller-provided legacy
        selectors.  The fallback exists only for unknown domains and old tests.
        This is the key invariant of the per-site architecture: changing
        ``builtin_sites/site_<domain>.py`` changes every chapter path at once.
        """
        if self.profile is not None:
            return self.profile.chapter_selector_dict()

        if fallback is None:
            return {
                "title_css": ["h1"],
                "content_css": ["body"],
                "next_css": [],
                "remove_css": [],
                "min_text_len": 0,
                "max_pages": 1,
            }
        if isinstance(fallback, dict):
            raw = dict(fallback)
        else:
            raw = {
                "title_css": getattr(fallback, "title_css", ["h1"]),
                "content_css": getattr(fallback, "content_css", ["body"]),
                "next_css": getattr(fallback, "next_css", []),
                "remove_css": getattr(fallback, "remove_css", []),
                "min_text_len": getattr(fallback, "min_text_len", 0),
                "max_pages": getattr(fallback, "max_pages", 1),
            }

        def _list(name: str, default: list[str]) -> list[str]:
            value = raw.get(name, default)
            values = [value] if isinstance(value, str) else list(value or [])
            return [str(item or "").strip() for item in values if str(item or "").strip()]

        return {
            "title_css": _list("title_css", ["h1"]),
            "content_css": _list("content_css", ["body"]) or ["body"],
            "next_css": _list("next_css", []),
            "remove_css": _list("remove_css", []),
            "min_text_len": max(0, int(raw.get("min_text_len") or 0)),
            "max_pages": max(1, int(raw.get("max_pages") or 1)),
        }

    def _transport_order(self, setting_name: str, default: tuple[str, ...]) -> tuple[str, ...]:
        """Normalize a site-owned transport cascade without knowing site names."""
        raw = getattr(self.module, setting_name, None) if self.module is not None else None
        values = list(raw or default)
        allowed = {"HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV"}
        out: list[str] = []
        for value in values:
            mode = str(value or "").strip().upper()
            if mode in allowed and mode not in out:
                out.append(mode)
        return tuple(out or default)

    def catalog_transport_order(self) -> tuple[str, ...]:
        """Return the TOC/book transport cascade owned by the site module.

        Sites that are fully server-rendered can set ``CATALOG_TRANSPORT_ORDER``
        to ``("HTTP_DIRECT",)``.  The batch worker will then never create a
        browser session for that site, even when direct HTTP fails.
        """
        return self._transport_order(
            "CATALOG_TRANSPORT_ORDER",
            ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV"),
        )

    def chapter_transport_order(self, *, requested_mode: str = "auto") -> tuple[str, ...]:
        """Return transport cascade for one chapter.

        A site module may set ``CHAPTER_TRANSPORT_ORDER`` to any ordered subset
        of ``HTTP_DIRECT``, ``BROWSER_FETCH`` and ``BROWSER_NAV``.  An explicit
        browser request still wins by default for backward compatibility.  A
        site that must never launch Chrome can additionally set
        ``ALLOW_EXPLICIT_BROWSER_OVERRIDE = False``.
        """
        requested = str(requested_mode or "auto").strip().lower()
        allow_browser_override = self._flag("ALLOW_EXPLICIT_BROWSER_OVERRIDE", True)
        if requested == "external_chrome" and allow_browser_override:
            return ("BROWSER_NAV",)

        return self._transport_order(
            "CHAPTER_TRANSPORT_ORDER",
            ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV"),
        )

    def chapter_http_timeout_sec(self) -> int:
        value = getattr(self.module, "CHAPTER_HTTP_TIMEOUT_SEC", 20) if self.module is not None else 20
        return max(3, int(value or 20))

    def chapter_browser_timeout_sec(self) -> int:
        value = getattr(self.module, "CHAPTER_BROWSER_TIMEOUT_SEC", 60) if self.module is not None else 60
        return max(5, int(value or 60))

    def chapter_verification_policy(self) -> str:
        """How a chapter parser reacts to a confirmed verification page.

        ``wait`` keeps the browser open and gives the site/user a bounded chance
        to clear the challenge. ``skip`` treats the current chapter as a soft
        failure immediately so the surrounding book pass can continue with the
        next chapter and retry this one on a later pass.
        """
        raw = getattr(self.module, "CHAPTER_VERIFICATION_POLICY", "wait") if self.module is not None else "wait"
        value = str(raw or "wait").strip().lower()
        return value if value in {"wait", "skip"} else "wait"

    def chapter_verification_timeout_sec(self) -> int:
        raw = (
            getattr(self.module, "CHAPTER_VERIFICATION_TIMEOUT_SEC", self.chapter_browser_timeout_sec())
            if self.module is not None
            else self.chapter_browser_timeout_sec()
        )
        return max(3, min(300, int(raw or self.chapter_browser_timeout_sec())))

    def catalog_verification_timeout_sec(self) -> int:
        """Maximum automatic batch wait for Cloudflare/WAF verification.

        Built-in site modules may override ``CATALOG_VERIFICATION_TIMEOUT_SEC``.
        Manual browser flows keep their own longer timeout; batch probing must
        fail fast enough to continue with the remaining domains.
        """
        value = getattr(self.module, "CATALOG_VERIFICATION_TIMEOUT_SEC", 45) if self.module is not None else 45
        return max(5, min(300, int(value or 45)))

    def chapter_page_delay_range(self) -> tuple[float, float]:
        raw = getattr(self.module, "CHAPTER_PAGE_DELAY_RANGE", (0.8, 1.4)) if self.module is not None else (0.8, 1.4)
        try:
            low, high = raw
            low = max(0.0, float(low))
            high = max(low, float(high))
            return low, high
        except Exception:
            return 0.8, 1.4

    def http_request_delay_range(self) -> tuple[float, float]:
        """Return a site-owned delay between HTTP requests to the same domain.

        The default is zero to preserve existing transport throughput. Built-in
        sites with burst throttling can opt in without adding domain branches to
        the shared HTTP transport.
        """
        raw = getattr(self.module, "HTTP_REQUEST_DELAY_RANGE", (0.0, 0.0)) if self.module is not None else (0.0, 0.0)
        try:
            low, high = raw
            low = max(0.0, float(low))
            high = max(low, float(high))
            return low, high
        except Exception:
            return 0.0, 0.0

    def http_429_cooldown_schedule_sec(self) -> tuple[float, ...]:
        """Return bounded cooldowns for consecutive HTTP 429 retries.

        An empty tuple means that HTTP 429 is surfaced immediately, matching the
        legacy behavior. Values are clamped to a sane five-minute ceiling so a
        malformed site profile cannot freeze a source worker indefinitely.
        """
        raw = getattr(self.module, "HTTP_429_COOLDOWN_SCHEDULE_SEC", ()) if self.module is not None else ()
        values = [raw] if isinstance(raw, (int, float)) else list(raw or [])
        out: list[float] = []
        for value in values:
            try:
                delay = max(0.0, min(300.0, float(value)))
            except Exception:
                continue
            if delay > 0:
                out.append(delay)
        return tuple(out)

    def http_429_pacing_multiplier(self) -> float:
        """Multiplier applied to normal pacing after each HTTP 429.

        The default keeps legacy behavior. Burst-limited sites may opt in so a
        worker learns from throttling instead of returning immediately to the
        same request rate after a cooldown.
        """
        raw = getattr(self.module, "HTTP_429_PACING_MULTIPLIER", 1.0) if self.module is not None else 1.0
        try:
            return max(1.0, min(4.0, float(raw or 1.0)))
        except Exception:
            return 1.0

    def http_429_pacing_max_multiplier(self) -> float:
        raw = getattr(self.module, "HTTP_429_PACING_MAX_MULTIPLIER", 1.0) if self.module is not None else 1.0
        try:
            return max(1.0, min(8.0, float(raw or 1.0)))
        except Exception:
            return 1.0

    def http_pacing_recovery_successes(self) -> int:
        raw = getattr(self.module, "HTTP_PACING_RECOVERY_SUCCESSES", 0) if self.module is not None else 0
        try:
            return max(0, min(1000, int(raw or 0)))
        except Exception:
            return 0

    def catalog_config(self, fallback: dict | None = None) -> dict:
        if self.profile is not None:
            return self.profile.catalog_config()
        return dict(fallback or {})

    def toc_url(self, book_id: str | int, *, fallback: str = "") -> str:
        if self.profile is not None:
            value = self.profile.format_toc_url(book_id)
            if value:
                return value
        return str(fallback or "").strip()

    # ------------------------------------------------------------------
    # Page policy hooks
    # ------------------------------------------------------------------
    def page_looks_missing(self, html_text: str, *, page_url: str = "") -> bool:
        """Classify an explicit missing/deleted page.

        Generic HTTP status-like markers remain shared. Site-only markers and
        structural rules live beside that site's profile as ``page_looks_missing``.
        """
        raw = str(html_text or "")
        lowered = raw.lower()
        if any(marker in lowered for marker in _GENERIC_MISSING_MARKERS):
            return True

        # A raw "404" substring is unsafe because source IDs can contain 404.
        # Only accept a rendered status element here.
        import re

        if re.search(
            r"<(?:title|h1|h2|div|p)[^>]*>\s*404\s*</(?:title|h1|h2|div|p)>",
            lowered,
        ):
            return True

        hook = self._hook("page_looks_missing")
        if hook is None:
            return False
        try:
            return bool(hook(raw, page_url=page_url))
        except TypeError:
            # Compatibility for tiny experimental modules written before page_url
            # was added to the hook contract.
            return bool(hook(raw))

    def looks_like_verification(
        self,
        html_text: str,
        *,
        page_title: str = "",
        page_url: str = "",
    ) -> bool:
        """Decide whether HTML is an anti-bot/verification page.

        A code-owned site hook is authoritative when it returns ``True`` or
        ``False``.  Returning ``None`` delegates to the common detector.  This
        ordering matters for sites whose normal HTML contains benign
        Cloudflare/CDN strings: useful site-specific content is stronger
        evidence than a broad generic marker.
        """
        hook = self._hook("looks_like_verification")
        if hook is not None:
            decision = hook(html_text, page_title=page_title, page_url=page_url)
            if decision is not None:
                return bool(decision)

        if _generic_looks_like_verification(html_text):
            return True
        title = str(page_title or "").lower()
        if "just a moment" in title or "cloudflare" in title:
            return True

        markers = getattr(self.module, "VERIFICATION_MARKERS", ()) if self.module is not None else ()
        lowered = str(html_text or "").lower()
        for marker in markers or ():
            if str(marker or "").lower() in lowered:
                return True
        return False

    @staticmethod
    def _selector_visible(page, css: str) -> bool:
        try:
            loc = page.locator(css).first
            return bool(loc.count() > 0 and loc.is_visible())
        except Exception:
            return False

    @staticmethod
    def _selector_exists(page, css: str) -> bool:
        try:
            return bool(page.locator(css).count() > 0)
        except Exception:
            try:
                return page.query_selector(css) is not None
            except Exception:
                return False

    def _generic_browser_readiness(
        self,
        page,
        *,
        html_text: str,
        wait_css: list[str] | None,
    ) -> BrowserReadiness:
        lowered = str(html_text or "").lower()
        book_ready = any(marker in lowered for marker in _GENERIC_BOOK_MARKERS)
        toc_ready = any(self._selector_exists(page, css) for css in _GENERIC_TOC_READY_CSS)
        expand_ready = any(self._selector_visible(page, css) for css in _GENERIC_EXPAND_READY_CSS)
        explicit_ready = any(
            self._selector_visible(page, str(css).strip())
            for css in (wait_css or [])
            if str(css).strip()
        )
        return BrowserReadiness(
            ready=bool(book_ready or toc_ready or expand_ready or explicit_ready),
            settle_ms=600,
            poll_ms=350,
        )

    def browser_readiness(
        self,
        page,
        *,
        page_url: str,
        html_text: str,
        wait_css: list[str] | None = None,
    ) -> BrowserReadiness:
        """Return the current browser-readiness decision for this site.

        A site module may define ``browser_readiness(page, page_url=...,\n        html_text=..., wait_css=...)`` and return one of:

        - ``None``: use generic readiness;
        - ``bool``: ready/not-ready with module/default timing;
        - ``dict``: ``{"ready": bool|None, "settle_ms": int, "poll_ms": int}``.
        """
        hook = self._hook("browser_readiness")
        if hook is not None:
            raw = hook(
                page,
                page_url=page_url,
                html_text=html_text,
                wait_css=list(wait_css or []),
            )
            if isinstance(raw, BrowserReadiness):
                decision = raw
            elif isinstance(raw, dict):
                ready_raw = raw.get("ready")
                decision = BrowserReadiness(
                    ready=None if ready_raw is None else bool(ready_raw),
                    settle_ms=max(0, int(raw.get("settle_ms", 600) or 0)),
                    poll_ms=max(10, int(raw.get("poll_ms", 350) or 350)),
                )
            elif raw is None:
                decision = BrowserReadiness(ready=None)
            else:
                decision = BrowserReadiness(
                    ready=bool(raw),
                    settle_ms=max(0, int(getattr(self.module, "BROWSER_READY_SETTLE_MS", 600) or 0)),
                    poll_ms=max(10, int(getattr(self.module, "BROWSER_READY_POLL_MS", 350) or 350)),
                )
            if decision.ready is not None:
                return decision

        return self._generic_browser_readiness(page, html_text=html_text, wait_css=wait_css)

    def enrich_book_metadata(
        self,
        metadata: dict[str, Any],
        *,
        html_text: str,
        page_url: str,
    ) -> dict[str, Any]:
        """Let one site adjust title/tags/count/validity without worker branches."""
        hook = self._hook("enrich_book_metadata")
        if hook is None:
            return dict(metadata)
        result = hook(dict(metadata), html_text=str(html_text or ""), page_url=str(page_url or ""))
        if result is None:
            return dict(metadata)
        if not isinstance(result, dict):
            raise TypeError(f"{self.domain}: enrich_book_metadata must return dict or None")
        merged = dict(metadata)
        merged.update(result)
        return merged

    # ------------------------------------------------------------------
    # TOC/chapter hooks
    # ------------------------------------------------------------------
    def extract_toc_entries(
        self,
        html_text: str,
        *,
        base_url: str,
        book_id: str | int,
        selectors: list[str] | None = None,
        max_items: int = 5000,
    ) -> list[dict]:
        hook = self._hook("extract_toc_entries")
        if hook is not None:
            return list(
                hook(
                    html_text,
                    base_url=base_url,
                    book_id=book_id,
                    selectors=list(selectors or []),
                    max_items=max_items,
                )
                or []
            )
        effective_selectors = list(selectors or [])
        if not effective_selectors and self.profile is not None:
            effective_selectors = list(self.profile.toc_link_css)
        return extract_profile_toc_entries(
            html_text,
            base_url=base_url,
            selectors=effective_selectors,
            max_items=max_items,
        )

    def collect_toc_entries(
        self,
        first_html: str,
        *,
        first_url: str,
        book_id: str | int,
        fetch_html: Callable[[str], str] | None = None,
        selectors: list[str] | None = None,
        max_items: int = 5000,
        log_fn=None,
    ) -> TocCollection:
        hook = self._hook("collect_toc_entries")
        if hook is not None:
            result = _call_hook_compat(
                hook,
                first_html,
                first_url=first_url,
                book_id=book_id,
                fetch_html=fetch_html,
                selectors=list(selectors or []),
                max_items=max_items,
                log_fn=log_fn,
            )
            if isinstance(result, TocCollection):
                return result
            if isinstance(result, tuple) and len(result) == 2:
                entries, pages = result
                return TocCollection(list(entries or []), [str(value) for value in (pages or [])])
            return TocCollection(list(result or []), [first_url])
        return TocCollection(
            self.extract_toc_entries(
                first_html,
                base_url=first_url,
                book_id=book_id,
                selectors=selectors,
                max_items=max_items,
            ),
            [first_url],
        )

    def collect_toc_entries_browser(
        self,
        page,
        first_html: str,
        *,
        first_url: str,
        book_id: str | int,
        selectors: list[str] | None = None,
        max_items: int = 5000,
        timeout_sec: int = 20,
        stop_cb=None,
        log_fn=None,
    ) -> TocCollection | None:
        """Run a site's browser-native TOC collector, if it defines one.

        This hook is intentionally separate from ``collect_toc_entries``.  HTTP
        and browser-context fetch transports still use the static collector,
        while real browser navigation may follow the site's own controls instead
        of issuing synthetic ``page.goto`` calls for every catalogue page.
        """
        hook = self._hook("collect_toc_entries_browser")
        if hook is None:
            return None
        result = hook(
            page,
            first_html,
            first_url=first_url,
            book_id=book_id,
            selectors=list(selectors or []),
            max_items=max_items,
            timeout_sec=max(1, int(timeout_sec or 20)),
            verification_timeout_sec=self.catalog_verification_timeout_sec(),
            verification_fn=lambda html_text, page_title="", page_url="": self.looks_like_verification(
                html_text,
                page_title=page_title,
                page_url=page_url,
            ),
            stop_cb=stop_cb,
            log_fn=log_fn,
        )
        if isinstance(result, TocCollection):
            return result
        if isinstance(result, tuple) and len(result) == 2:
            entries, pages = result
            return TocCollection(list(entries or []), [str(value) for value in (pages or [])])
        return TocCollection(list(result or []), [first_url])

    def expand_toc(
        self,
        page,
        *,
        book_id: str | int,
        expected_count: int = 0,
        timeout_sec: int = 20,
        stop_cb=None,
        click_fn=None,
        log_fn=None,
    ) -> bool:
        hook = self._hook("expand_toc")
        if hook is not None:
            hook(
                page,
                book_id=book_id,
                expected_count=expected_count,
                profile=self.profile,
                timeout_sec=timeout_sec,
                stop_cb=stop_cb,
                click_fn=click_fn,
                log_fn=log_fn,
            )
            return True
        if self.profile is not None and self.profile.toc_expand_css:
            expand_profile_toc(
                page,
                self.profile,
                stop_cb=stop_cb,
                click_fn=click_fn,
                log_fn=log_fn,
                timeout_sec=timeout_sec,
            )
            return True
        return False

    def is_chapter_url(self, url: str) -> bool:
        hook = self._hook("is_chapter_url")
        return bool(hook(url)) if hook is not None else False

    def chapter_browser_readiness(
        self,
        page,
        *,
        page_url: str,
        html_text: str,
        content_css: list[str],
    ) -> BrowserReadiness:
        """Return chapter-specific readiness without reusing book/TOC heuristics."""
        hook = self._hook("chapter_browser_readiness")
        if hook is not None:
            raw = hook(
                page,
                page_url=page_url,
                html_text=html_text,
                content_css=list(content_css or []),
            )
            if isinstance(raw, BrowserReadiness):
                return raw
            if isinstance(raw, dict):
                ready_raw = raw.get("ready")
                if ready_raw is not None:
                    return BrowserReadiness(
                        ready=bool(ready_raw),
                        settle_ms=max(0, int(raw.get("settle_ms", 250) or 0)),
                        poll_ms=max(10, int(raw.get("poll_ms", 200) or 200)),
                    )
            elif raw is not None:
                return BrowserReadiness(ready=bool(raw), settle_ms=250, poll_ms=200)

        if self.looks_like_verification(html_text, page_url=page_url):
            return BrowserReadiness(ready=False, settle_ms=0, poll_ms=500)
        if self.page_looks_missing(html_text, page_url=page_url):
            return BrowserReadiness(ready=False, settle_ms=0, poll_ms=200)
        ready = any(
            self._selector_exists(page, str(css).strip())
            for css in (content_css or [])
            if str(css).strip()
        )
        if not ready and html_text:
            try:
                from bs4 import BeautifulSoup

                soup = BeautifulSoup(str(html_text or ""), "lxml")
                ready = any(
                    soup.select_one(str(css).strip()) is not None
                    for css in (content_css or [])
                    if str(css).strip()
                )
            except Exception:
                ready = False
        return BrowserReadiness(ready=bool(ready), settle_ms=250, poll_ms=200)

    def chapter_html_usable(
        self,
        html_text: str,
        *,
        page_url: str,
        content_css: list[str],
    ) -> bool:
        """Decide whether non-navigation HTML is worth extracting.

        Sites with unusual shells can override this with ``chapter_html_usable``.
        """
        hook = self._hook("chapter_html_usable")
        if hook is not None:
            return bool(hook(html_text, page_url=page_url, content_css=list(content_css or [])))
        if self.page_looks_missing(html_text, page_url=page_url):
            return False
        if self.looks_like_verification(html_text, page_url=page_url):
            return False
        try:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(str(html_text or ""), "lxml")
            return any(soup.select_one(str(css).strip()) is not None for css in (content_css or []) if str(css).strip())
        except Exception:
            return False

    def extract_chapter_page(
        self,
        html_text: str,
        *,
        title_hint: str,
        page_url: str,
        selectors: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Optional full extraction hook. Return None to use the generic extractor."""
        hook = self._hook("extract_chapter_page")
        if hook is None:
            return None
        result = hook(
            html_text,
            title_hint=title_hint,
            page_url=page_url,
            selectors=dict(selectors or {}),
        )
        if result is None:
            return None
        if not isinstance(result, dict):
            raise TypeError(f"{self.domain}: extract_chapter_page must return dict or None")
        return dict(result)

    def clean_chapter_text(self, text: str, *, title: str, page_url: str = "") -> str:
        hook = self._hook("clean_chapter_text")
        if hook is None:
            return str(text or "").strip()
        return str(hook(text, title=title, page_url=page_url) or "").strip()

    def chapter_next_page_url(
        self,
        html_text: str,
        *,
        base_url: str,
        logical_url: str = "",
        title_hint: str = "",
    ) -> str:
        hook = self._hook("chapter_next_page_url")
        if hook is None:
            return ""
        return str(
            _call_hook_compat(
                hook,
                html_text,
                base_url=base_url,
                logical_url=logical_url,
                title_hint=title_hint,
            )
            or ""
        ).strip()

    def validate_chapter_text(
        self,
        text: str,
        *,
        title: str,
        page_url: str,
        selectors: Any,
    ) -> tuple[bool, str]:
        """Validate chapter body and return ``(valid, warning)``.

        ``min_text_len`` remains a warning threshold. A site may override the
        decision with ``validate_chapter_text`` in its own module.
        """
        hook = self._hook("validate_chapter_text")
        if hook is not None:
            raw = hook(text, title=title, page_url=page_url, selectors=selectors)
            if isinstance(raw, tuple) and len(raw) == 2:
                return bool(raw[0]), str(raw[1] or "")
            if isinstance(raw, dict):
                return bool(raw.get("valid")), str(raw.get("warning") or "")
            if raw is not None:
                return bool(raw), ""

        if not chapter_text_is_present(text):
            return False, ""
        threshold = configured_short_text_warning_len(selectors, default=0)
        warning = ""
        if is_short_chapter_text(text, selectors, default=0):
            warning = f"short chapter accepted: {len(str(text).strip())} < {threshold}"
        return True, warning


def get_site_runtime(source_url_or_domain: str) -> SiteParserRuntime:
    text = str(source_url_or_domain or "").strip()
    raw_domain = urlparse(text).netloc if "://" in text else text
    domain = normalize_profile_domain(raw_domain)
    profile = get_site_parser_profile(domain)
    module = builtin_registry.get_builtin_module(domain)
    return SiteParserRuntime(domain=domain, profile=profile, module=module)
