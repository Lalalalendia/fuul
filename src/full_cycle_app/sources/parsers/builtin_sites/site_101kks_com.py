from __future__ import annotations

CHINA_MANAGER_EXACT_TEXT_FLOW = True

# Catalogue execution policy for this domain. Change these here, not in common workers.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")

CHAPTER_TRANSPORT_ORDER = ("BROWSER_NAV",)
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 45
# ChinaManager-style semantics for this family: a confirmed challenge belongs
# to the current chapter only. Defer that chapter and keep walking the TOC.
CHAPTER_VERIFICATION_POLICY = "skip"
CHAPTER_VERIFICATION_TIMEOUT_SEC = 45
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)
CATALOG_VERIFICATION_TIMEOUT_SEC = 45

TOC_FIRST = True
TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

import re

from bs4 import BeautifulSoup



_ACCESS_ERROR_MARKERS = (
    "錯誤原因：對不起，依照其他人",
    "错误原因：对不起，依照其他人",
    "錯誤原因:對不起，依照其他人",
    "错误原因:对不起，依照其他人",
    "對不起，依照其他人",
    "对不起，依照其他人",
)


_STRONG_VERIFICATION_MARKERS = (
    "cf-browser-verification",
    "cf-challenge",
    "cf-turnstile",
    "/cdn-cgi/challenge-platform",
    "challenges.cloudflare.com",
    "verify you are human",
    "checking your browser",
    "attention required",
    "安全验证",
    "安全驗證",
    "正在进行安全验证",
    "正在進行安全驗證",
)


def looks_like_verification(
    html_text: str,
    *,
    page_title: str = "",
    page_url: str = "",
) -> bool:
    """101kks verification detection with real chapter content taking priority.

    Normal 101kks pages can contain CDN/Cloudflare-related strings in scripts or
    page chrome.  Those are not sufficient evidence of a challenge when the
    chapter body is already present.
    """
    raw = str(html_text or "")
    soup = BeautifulSoup(raw, "lxml")
    content = soup.select_one("#txtcontent")
    if content is not None:
        body = " ".join(content.stripped_strings).strip()
        if len(body) >= 50:
            return False

    title = str(page_title or "").strip().lower()
    if "just a moment" in title or "verify you are human" in title:
        return True

    lowered = raw.lower()
    return any(marker.lower() in lowered for marker in _STRONG_VERIFICATION_MARKERS)


def build_profile(profile_cls):
    """Authoritative parser profile for 101kks.com.

    The current full catalogue is a static AJAX fragment; there is no reason to
    open/click the old /index.html shell just to enumerate chapters.
    """
    return profile_cls(
        name="101kks.com",
        domains=["101kks.com"],
        enabled=True,
        book_id_regex=r"101kks\.com/book/(?P<id>\d+)(?:\.html|/index\.html|/)?(?:$|[?#])",
        book_url_template="https://101kks.com/book/{id}.html",
        toc_url_template="https://101kks.com/ajax_novels/chapterlist/{id}.html",
        book_wait_css=[".booknav2", ".booknav2 h1", ".bookbox", ".bookbox h1"],
        toc_wait_css=["a[href]"],
        toc_link_css=["a[href]"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        chapter_content_css=["#txtcontent"],
        chapter_next_css=["a#next", "a.next", ".page_chapter a.next"],
        chapter_remove_css=[
            "script", "style", "noscript", ".ads", ".ad", ".advert", "#ad", ".banner",
            ".hide720.txtinfo", ".chase-book-btn",
        ],
        min_text_len=600,
        max_pages=1,
    )


def page_looks_missing(html_text: str, *, page_url: str = "") -> bool:
    lowered = str(html_text or "").lower()
    return any(marker.lower() in lowered for marker in _ACCESS_ERROR_MARKERS)


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Extract the 101kks-only info-list chapter count and taxonomy tags."""
    result = dict(metadata)
    soup = BeautifulSoup(str(html_text or ""), "lxml")

    # 101kks often renders "1234章节数" in its info list. Keep this rule here
    # rather than teaching the generic metadata parser about one site's layout.
    chapter_count = int(result.get("chapter_count") or 0)
    if chapter_count <= 0:
        for node in soup.select("#tab_info .infolist li, .infolist li, #tab_info li"):
            text = " ".join(node.stripped_strings).strip()
            match = re.search(r"(\d+)\s*章节数", text) or re.search(r"章节数\s*(\d+)", text)
            if match:
                chapter_count = int(match.group(1))
                break
    if chapter_count > 0:
        result["chapter_count"] = chapter_count

    tags: list[str] = []
    seen: set[str] = set()
    for selector in ("#tagul a", "ul.tagul a", ".tagul a", "#infotag a"):
        for anchor in soup.select(selector):
            value = " ".join(anchor.stripped_strings).strip()
            key = value.casefold()
            if value and key not in seen:
                seen.add(key)
                tags.append(value)
        if tags:
            break
    if tags:
        result["tags"] = tags
    return result
