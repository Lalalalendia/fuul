from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable

from bs4 import BeautifulSoup
from urllib.parse import urljoin

from full_cycle_app.common.utils import normalize_text, strip_line_leading_whitespace
from full_cycle_app.sources.cleanup import (
    clean_common_source_reader_text,
    clean_source_text_for_source,
    merge_chapter_remove_css,
)

from .config import SiteSelectors
from .content import dedupe_obvious_double_text, strip_leading_title_and_meta
from .site_runtime import SiteParserRuntime, get_site_runtime


@dataclass(slots=True, frozen=True)
class ChapterExecutionPlan:
    site: SiteParserRuntime
    selectors: SiteSelectors
    transport_order: tuple[str, ...]
    http_timeout_sec: int
    browser_timeout_sec: int
    page_delay_range: tuple[float, float]


@dataclass(slots=True)
class ChapterPage:
    page_url: str
    page_title: str
    logical_title: str
    text: str
    warning: str = ""


def _selectors_from_dict(raw: dict[str, Any]) -> SiteSelectors:
    return SiteSelectors(
        title_css=list(raw.get("title_css") or ["h1"]),
        content_css=list(raw.get("content_css") or ["body"]),
        next_css=list(raw.get("next_css") or []),
        remove_css=merge_chapter_remove_css(raw.get("remove_css") or []),
        min_text_len=max(0, int(raw.get("min_text_len") or 0)),
        max_pages=max(1, int(raw.get("max_pages") or 1)),
    )


def build_chapter_execution_plan(
    url: str,
    fallback_selectors: Any = None,
    *,
    requested_mode: str = "auto",
) -> ChapterExecutionPlan:
    site = get_site_runtime(url)
    selector_dict = site.chapter_selector_dict(fallback_selectors)
    return ChapterExecutionPlan(
        site=site,
        selectors=_selectors_from_dict(selector_dict),
        transport_order=site.chapter_transport_order(requested_mode=requested_mode),
        http_timeout_sec=site.chapter_http_timeout_sec(),
        browser_timeout_sec=site.chapter_browser_timeout_sec(),
        page_delay_range=site.chapter_page_delay_range(),
    )


def chapter_html_is_usable(
    html_text: str,
    *,
    page_url: str,
    plan: ChapterExecutionPlan,
) -> bool:
    return plan.site.chapter_html_usable(
        html_text,
        page_url=page_url,
        content_css=list(plan.selectors.content_css or []),
    )


def extract_chapter_page(
    html_text: str,
    *,
    page_url: str,
    plan: ChapterExecutionPlan,
    title_hint: str = "",
) -> ChapterPage:
    title_hint = normalize_text(str(title_hint or "")).strip()
    custom = plan.site.extract_chapter_page(
        html_text,
        title_hint=title_hint,
        page_url=page_url,
        selectors=plan.site.chapter_selector_dict(plan.selectors),
    )
    if custom is not None:
        page_title = normalize_text(str(custom.get("title") or "")).strip()
        logical_title = title_hint or page_title
        text = str(custom.get("text") or "").strip()
    else:
        soup = BeautifulSoup(str(html_text or ""), "lxml")
        for selector in plan.selectors.remove_css or []:
            try:
                for node in soup.select(str(selector)):
                    node.decompose()
            except Exception:
                continue

        page_title = ""
        for selector in plan.selectors.title_css or []:
            try:
                node = soup.select_one(str(selector))
            except Exception:
                node = None
            if node is not None:
                page_title = normalize_text(" ".join(node.stripped_strings))
                if page_title:
                    break
        logical_title = title_hint or page_title

        container = None
        for selector in plan.selectors.content_css or []:
            try:
                container = soup.select_one(str(selector))
            except Exception:
                container = None
            if container is not None:
                break
        if container is None:
            raise ValueError(f"Контейнер текста не найден: {plan.selectors.content_css}")
        for br in container.find_all("br"):
            br.replace_with("\n")
        text = normalize_text(str(container.get_text("\n", strip=True) or ""))
        if page_title and text.startswith(page_title):
            text = normalize_text(text[len(page_title):])

        text = strip_line_leading_whitespace(text)
        text = strip_leading_title_and_meta(text, logical_title or page_title)
        text = dedupe_obvious_double_text(text)
        text = plan.site.clean_chapter_text(text, title=logical_title or page_title, page_url=page_url)

    # Final common reader-chrome layer runs for BOTH generic and custom site extractors.
    # It is deliberately conservative: exact navigation, URL-only lines and strong
    # site/bookmark/domain signatures only. Site-specific cleaners still own broader rules.
    text = clean_source_text_for_source(page_url, str(text or ""))
    text = clean_common_source_reader_text(text)
    text = strip_line_leading_whitespace(str(text or "")).strip()
    valid, warning = plan.site.validate_chapter_text(
        text,
        title=logical_title or page_title,
        page_url=page_url,
        selectors=plan.selectors,
    )
    if not valid:
        raise ValueError("Пустой или невалидный текст главы")

    return ChapterPage(
        page_url=str(page_url or "").strip(),
        page_title=page_title,
        logical_title=logical_title,
        text=text,
        warning=warning,
    )


def next_chapter_page_url(
    html_text: str,
    *,
    page_url: str,
    plan: ChapterExecutionPlan,
    logical_url: str = "",
    title_hint: str = "",
    ui_log_fn=None,
) -> str:
    # The site hook is authoritative when present. It can distinguish "next page"
    # from "next chapter" on sites where both buttons share one container.
    if plan.site.has_custom_chapter_pagination:
        # Presence of a site hook is authoritative even when it returns an empty
        # string: empty explicitly means "this physical page has no continuation".
        # Falling back to generic next-link heuristics here could join the next
        # logical chapter by mistake.
        return plan.site.chapter_next_page_url(
            html_text,
            base_url=page_url,
            logical_url=logical_url,
            title_hint=title_hint,
        )

    if int(plan.selectors.max_pages or 1) <= 1 or not plan.selectors.next_css:
        return ""

    soup = BeautifulSoup(str(html_text or ""), "lxml")

    def _absolute(href: str) -> str:
        value = str(href or "").strip()
        if not value or value.lower().startswith(("javascript:", "mailto:", "tel:")) or value.endswith("#"):
            return ""
        return urljoin(page_url, value)

    rel_next = soup.select_one("link[rel~='next'][href]")
    if rel_next is not None:
        value = _absolute(rel_next.get("href") or "")
        if value:
            return value

    candidates: list[tuple[str, str]] = []
    for selector in plan.selectors.next_css or []:
        try:
            nodes = soup.select(str(selector))
        except Exception:
            continue
        for node in nodes:
            anchors = [node] if getattr(node, "name", "") == "a" else list(node.select("a[href]"))
            for anchor in anchors:
                value = _absolute(anchor.get("href") or "")
                if not value:
                    continue
                label = " ".join(anchor.stripped_strings).strip().lower()
                candidates.append((label, value))

    if not candidates:
        return ""

    forward = ("下一页", "下一頁", "下页", "下頁", "next page", "next", "далее", "след", "»", "›", "→")
    backward = ("上一页", "上一頁", "prev", "previous", "назад", "пред", "«", "‹", "←")
    bad = ("章节列表", "章節列表", "目录", "目錄", "chapter list")
    for label, value in candidates:
        if any(marker in label for marker in bad):
            continue
        if any(marker in label for marker in backward):
            continue
        if any(marker in label for marker in forward):
            return value
    if len(candidates) == 1:
        return candidates[0][1]
    return ""


def wait_for_chapter_browser_readiness(
    page,
    *,
    page_url: str,
    plan: ChapterExecutionPlan,
    timeout_sec: int | None = None,
    stop_cb: Callable[[], bool] | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> bool:
    timeout = max(1, int(timeout_sec or plan.browser_timeout_sec))
    deadline = time.time() + timeout
    log_fn = log_fn or (lambda _message: None)

    while time.time() < deadline:
        if callable(stop_cb) and stop_cb():
            raise RuntimeError("STOP")
        try:
            html_text = str(page.content() or "")
        except Exception:
            html_text = ""
        decision = plan.site.chapter_browser_readiness(
            page,
            page_url=page_url,
            html_text=html_text,
            content_css=list(plan.selectors.content_css or []),
        )
        if decision.ready:
            if decision.settle_ms > 0:
                try:
                    page.wait_for_timeout(int(decision.settle_ms))
                except Exception:
                    time.sleep(decision.settle_ms / 1000.0)
            return True
        time.sleep(max(0.01, decision.poll_ms / 1000.0))

    log_fn(
        f"[CHAPTER_READY] timeout={timeout}s domain={plan.site.domain or '-'} "
        f"url={page_url} selectors={plan.selectors.content_css}"
    )
    return False


def final_chapter_validation(
    text: str,
    *,
    title: str,
    page_url: str,
    plan: ChapterExecutionPlan,
) -> tuple[bool, str]:
    return plan.site.validate_chapter_text(
        text,
        title=title,
        page_url=page_url,
        selectors=plan.selectors,
    )
