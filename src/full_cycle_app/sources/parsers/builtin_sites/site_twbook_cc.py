from __future__ import annotations

CHINA_MANAGER_EXACT_TEXT_FLOW = True

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("BROWSER_NAV",)
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_VERIFICATION_POLICY = "skip"
CHAPTER_VERIFICATION_TIMEOUT_SEC = 45
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)
CATALOG_VERIFICATION_TIMEOUT_SEC = 45

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


_BOOK_PATH_RE = re.compile(r"^/(?P<book_id>\d+)/?$")
_TOC_PATH_RE = re.compile(r"^/(?P<book_id>\d+)/dir/?$")
_CHAPTER_PATH_RE = re.compile(r"^/(?P<book_id>\d+)/(?P<chapter_id>\d+)\.html/?$")

# Twbook sometimes serves a real HTTP 200 chapter shell while the chapter body is
# unavailable and waiting for repair.  Such a page must never enter translation as
# a short but valid chapter.
_REPAIR_MARKERS = (
    "努力更新中",
    "報錯後系統會",
    "报错后系统会",
    "小編更新越快",
    "小编更新越快",
    "請您先收藏此頁",
    "请您先收藏此页",
)

# Site UI that may be inside a broad content wrapper on some Twbook layouts.
_TRAILING_SITE_MARKERS = (
    "溫馨提示: 網站即將改版",
    "溫馨提示：網站即將改版",
    "温馨提示: 网站即将改版",
    "温馨提示：网站即将改版",
)


def build_profile(profile_cls):
    """Authoritative parser profile for twbook.cc.

    Root page = book metadata/latest chapters.
    ``/<id>/dir`` = complete catalogue.
    ``/<id>/<n>.html`` = one logical chapter (Twbook does not paginate a
    logical chapter across multiple URLs).
    """
    return profile_cls(
        name="Twbook",
        domains=["twbook.cc"],
        enabled=True,
        book_id_regex=r"twbook\.cc/(?P<id>\d+)(?:/|$)",
        book_url_template="https://www.twbook.cc/{id}/",
        toc_url_template="https://www.twbook.cc/{id}/dir",
        book_wait_css=["h1"],
        # The runtime hook below is authoritative on /dir.  These selectors are
        # still kept specific enough for non-browser/generic callers.
        toc_wait_css=["a[href$='.html']"],
        toc_link_css=["a[href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        chapter_content_css=[".content"],
        # Important: Twbook's footer contains 上一章 / 目錄 / 下一章.  That is
        # navigation between logical chapters, not continuation of this chapter.
        chapter_next_css=[],
        chapter_remove_css=[
            "script",
            "style",
            "noscript",
            ".ads",
            ".ad",
            ".advert",
            "#ad",
            ".banner",
        ],
        min_text_len=600,
        max_pages=1,
    )


def _book_id_from_page_url(page_url: str) -> str:
    path = urlparse(str(page_url or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _TOC_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book_id") or "") if match else ""


def _is_twbook_host(netloc: str) -> bool:
    host = str(netloc or "").lower().split(":", 1)[0].removeprefix("www.")
    return host == "twbook.cc"


def browser_readiness(page, *, page_url: str, html_text: str, wait_css: list[str]) -> dict | None:
    """On /dir wait for a *real chapter link*, not merely any page anchor.

    The root page already contains navigation and a latest-chapters block, so
    ``a[href]`` is not a meaningful readiness condition for the complete TOC.
    """
    parsed = urlparse(str(page_url or "").strip())
    match = _TOC_PATH_RE.match(parsed.path)
    if match is None:
        return None

    book_id = str(match.group("book_id") or "")
    try:
        count = int(page.locator(f"a[href*='/{book_id}/'][href$='.html']").count())
    except Exception:
        count = 0

    if count <= 0 and html_text:
        try:
            soup = BeautifulSoup(str(html_text or ""), "lxml")
            chapter_path = re.compile(rf"^/{re.escape(book_id)}/\d+\.html/?$")
            count = sum(
                1
                for anchor in soup.select("a[href]")
                if chapter_path.match(urlparse(urljoin(page_url, str(anchor.get("href") or ""))).path)
            )
        except Exception:
            count = 0

    return {"ready": count > 0, "settle_ms": 200, "poll_ms": 200}


def is_chapter_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    return _is_twbook_host(parsed.netloc) and _CHAPTER_PATH_RE.match(parsed.path) is not None


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract the complete Twbook catalogue from ``/<id>/dir``.

    Twbook repeats recent chapters above the full catalogue.  We therefore use
    the chapter URL as identity and ignore wrapper CSS.  Ordering follows the
    numeric chapter URL id, which is the stable source order on Twbook; visible
    titles are not safe sort keys because novels can contain prologues, extras,
    or repeated human chapter numbers.
    """
    book_id_text = str(book_id or "").strip()
    if not book_id_text.isdigit():
        book_id_text = _book_id_from_page_url(base_url)
    if not book_id_text:
        return []

    chapter_path = re.compile(rf"^/{re.escape(book_id_text)}/(?P<num>\d+)\.html/?$", flags=re.IGNORECASE)
    limit = max(1, int(max_items or 5000))
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    found: list[dict] = []
    seen_urls: set[str] = set()

    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if not href or not title:
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not _is_twbook_host(parsed.netloc):
            continue
        match = chapter_path.match(parsed.path)
        if match is None:
            continue

        # Fragment/query parameters are irrelevant for chapter identity.
        normalized_url = f"{parsed.scheme or 'https'}://{parsed.netloc}{parsed.path}"
        if normalized_url in seen_urls:
            continue
        seen_urls.add(normalized_url)
        found.append(
            {
                "title": title,
                "url": normalized_url,
                "num": int(match.group("num")),
            }
        )

    found.sort(key=lambda item: (int(item.get("num") or 0), str(item.get("url") or "")))
    return found[:limit]


def _contains_repair_marker(text: str) -> bool:
    value = str(text or "")
    return any(marker in value for marker in _REPAIR_MARKERS)


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    """Reject Twbook's HTTP-200 repair placeholder before extraction/fallback."""
    raw = str(html_text or "")
    if not raw or _contains_repair_marker(raw):
        return False
    try:
        soup = BeautifulSoup(raw, "lxml")
    except Exception:
        return False

    for selector in content_css or [".content"]:
        try:
            node = soup.select_one(str(selector))
        except Exception:
            node = None
        if node is None:
            continue
        text = " ".join(node.stripped_strings).strip()
        if text and not _contains_repair_marker(text):
            return True
    return False


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    """Remove Twbook UI tail and never return a repair placeholder as prose."""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value or _contains_repair_marker(value):
        return ""

    lines = [line.strip() for line in value.splitlines()]
    cut_at = len(lines)
    for index, line in enumerate(lines):
        if any(marker in line for marker in _TRAILING_SITE_MARKERS):
            cut_at = index
            break
    lines = lines[:cut_at]
    return "\n".join(line for line in lines if line).strip()
