from __future__ import annotations

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup


_BOOK_PAGE_RE = re.compile(r"^/book/(?P<id>\d+)\.htm$", re.IGNORECASE)
_TOC_PAGE_RE = re.compile(r"^/book/(?P<id>\d+)/?$", re.IGNORECASE)
_BAD_BOOK_TITLES = {"", "章节列表", "目录", "最新章节", "完整目录"}


def build_profile(profile_cls):
    """Authoritative parser profile for 69shuba.com."""
    return profile_cls(
        name="69shuba.com",
        domains=["69shuba.com"],
        enabled=True,
        book_id_regex=r"69shuba\.com/book/(?P<id>\d+)(?:\.htm|/)?(?:$|[?#])",
        book_url_template="https://www.69shuba.com/book/{id}.htm",
        toc_url_template="https://www.69shuba.com/book/{id}/",
        book_wait_css=[".bookimg2 img", ".booknav2 h1 a", ".addbtn a.btn[href*='/book/']", "#tagul a"],
        toc_wait_css=[],
        toc_link_css=["li[data-num] a", "div.qustime ul li a", ".tabsnav .qustime ul li a"],
        toc_expand_css=[],
        chapter_title_css=["h1.hide720", "h1", ".chapter-title", ".title"],
        chapter_content_css=[".txtnav", "#txtcontent", ".content", ".page-content", ".con"],
        chapter_next_css=["a#next", "a.next", ".page_chapter a.next"],
        chapter_remove_css=[
            "script", "style", "noscript", ".ads", ".ad", ".advert", "#ad", ".banner",
            "ins.adsbygoogle", ".adsbygoogle", "[id*='ads']", "[class*='ads']",
            "[id*='google_ads']", "[class*='google_ads']", "[id*='ad_']", "[class*='ad_']",
        ],
        min_text_len=200,
        max_pages=2,
    )


def _path(page_url: str) -> str:
    try:
        return urlparse(str(page_url or "")).path or ""
    except Exception:
        return ""


def _is_book_page(page_url: str) -> bool:
    return bool(_BOOK_PAGE_RE.match(_path(page_url)))


def _is_toc_page(page_url: str) -> bool:
    return bool(_TOC_PAGE_RE.match(_path(page_url)))


def _has_real_book_card(html_text: str) -> bool:
    value = str(html_text or "").lower()
    if not value.strip():
        return False
    has_booknav = 'class="booknav2"' in value
    has_title_link = "<h1" in value and "/book/" in value
    has_actions = (
        'class="addbtn"' in value
        or "开始阅读" in value
        or "加入书架" in value
    )
    return bool(has_booknav and has_title_link and has_actions)


def page_looks_missing(html_text: str, *, page_url: str = "") -> bool:
    """69shuba's recommendation-only shell is a missing book, not a valid book page."""
    if not _is_book_page(page_url):
        return False
    value = str(html_text or "")
    if not value.strip():
        return False
    return ("推荐小说" in value) and not _has_real_book_card(value)


def browser_readiness(page, *, page_url: str, html_text: str, wait_css: list[str]) -> dict | None:
    """Keep 69shuba's proven book/TOC readiness rules inside this module."""
    if _is_toc_page(page_url):
        # The TOC shell is already the final document; a short settle prevents
        # returning while its inline script is still finishing the list.
        try:
            page.wait_for_timeout(700)
        except Exception:
            pass
        return {"ready": True, "settle_ms": 0, "poll_ms": 250}

    if not _is_book_page(page_url):
        return None

    def count(selector: str) -> int:
        try:
            return int(page.locator(selector).count())
        except Exception:
            return 0

    has_book_img = count(".bookimg2 img") > 0
    has_title_link = count(".booknav2 h1 a") > 0
    has_action_btn = count(".addbtn a.btn[href*='/book/']") > 0
    has_tags = count("#tagul a") > 0
    structural_ready = (has_book_img and has_title_link and has_action_btn) or (
        has_title_link and has_action_btn and has_tags
    )

    selector_ready = False
    for css in wait_css or []:
        try:
            loc = page.locator(str(css)).first
            if loc.count() > 0 and loc.is_visible():
                selector_ready = True
                break
        except Exception:
            continue

    return {
        "ready": bool(structural_ready or selector_ready),
        "settle_ms": 400,
        "poll_ms": 250,
    }


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Validate 69shuba metadata and extract its tags in one site-owned place."""
    result = dict(metadata)
    if _is_book_page(page_url) and not _has_real_book_card(html_text):
        result.update({"exists": False, "title": "", "status_text": "catalog_only", "tags": []})
        return result

    title = str(result.get("title") or "").strip()
    if _is_book_page(page_url) and title.lower() in _BAD_BOOK_TITLES:
        result.update({"exists": False, "title": "", "status_text": "catalog_only", "tags": []})
        return result

    soup = BeautifulSoup(str(html_text or ""), "lxml")
    tags: list[str] = []
    seen: set[str] = set()
    for anchor in soup.select("#tagul a[href], #tagul a"):
        value = " ".join(anchor.stripped_strings).strip()
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            tags.append(value)
    if tags:
        result["tags"] = tags
    return result
