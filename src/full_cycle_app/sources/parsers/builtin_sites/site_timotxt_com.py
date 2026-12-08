from __future__ import annotations

CATALOG_VERIFICATION_TIMEOUT_SEC = 45

# Timotxt is fully server-rendered for both /<id>/dir and chapter pages.
# Keep both catalogue and chapter collection HTTP-only. Production evidence shows
# a short burst limiter: roughly nine rapid requests can trigger HTTP 429, then
# the same client is accepted again after a cooldown. The shared HTTP transport
# therefore paces this domain and retries 429 only after bounded domain cooldowns.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT",)
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT",)
ALLOW_EXPLICIT_BROWSER_OVERRIDE = False
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60  # retained for the common execution contract; unused here
CHAPTER_PAGE_DELAY_RANGE = (0.0, 0.0)

# Applies to every direct HTTP request for this domain (catalogue + chapters).
# 1.15-1.65s keeps the observed burst well below the ~9-requests-in-a-few-seconds
# production threshold while retaining useful throughput.
HTTP_REQUEST_DELAY_RANGE = (1.15, 1.65)
HTTP_429_COOLDOWN_SCHEDULE_SEC = (15.0, 30.0, 60.0)
# If Timotxt actually throttles a batch, do not resume at the exact rate that
# triggered the limiter. Each 429 increases subsequent inter-request pacing;
# after a long clean window it gradually returns to the base range.
HTTP_429_PACING_MULTIPLIER = 1.6
HTTP_429_PACING_MAX_MULTIPLIER = 4.0
HTTP_PACING_RECOVERY_SUCCESSES = 24

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


# Timotxt's /dir endpoint is more reliable than the root book page and can
# contain enough metadata to identify the book.  These workflow flags are read
# by SiteParserRuntime; no Timotxt branch is needed in the worker.
TOC_FIRST = True
TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True


_STRONG_VERIFICATION_MARKERS = (
    "just a moment",
    "checking your browser",
    "verify you are human",
    "attention required",
    "cf-browser-verification",
    "cf-challenge",
    "cf-turnstile",
    "/cdn-cgi/challenge-platform",
    "challenges.cloudflare.com",
    "security verification",
    "安全验证",
    "安全驗證",
    "正在进行安全验证",
    "正在進行安全驗證",
)


def _has_real_toc(html_text: str, *, page_url: str) -> bool:
    book_id = ""
    match = re.search(r"/(\d+)/dir(?:/)?(?:[?#].*)?$", str(page_url or ""), flags=re.IGNORECASE)
    if match:
        book_id = str(match.group(1) or "")
    if not book_id:
        return False
    try:
        return bool(
            extract_toc_entries(
                html_text,
                base_url=page_url,
                book_id=book_id,
                max_items=1,
            )
        )
    except Exception:
        return False


def _has_real_chapter(html_text: str) -> bool:
    try:
        soup = BeautifulSoup(str(html_text or ""), "lxml")
        node = soup.select_one(".chapter-content")
        if node is None:
            return False
        return bool(" ".join(node.stripped_strings).strip())
    except Exception:
        return False



def _clean_book_title(raw: str) -> str:
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return ""
    # /dir pages append a catalogue label to the actual book title.
    text = re.sub(r"\s*(?:章節列表|章节列表|目錄|目录)\s*$", "", text).strip()
    text = re.sub(r"\s*[-|_]\s*(?:提莫書屋|提莫书屋).*$", "", text).strip()
    return text


def _has_real_book_page(html_text: str, *, page_url: str) -> bool:
    """Recognize a normal Timotxt book page before anti-bot heuristics.

    The site may include CDN/Cloudflare strings in ordinary HTML.  A populated
    book heading plus its own catalogue/chapter links is stronger evidence than
    those passive script references.
    """
    try:
        soup = BeautifulSoup(str(html_text or ""), "lxml")
        title_node = soup.select_one("h1")
        title = _clean_book_title(" ".join(title_node.stripped_strings) if title_node else "")
        if not title:
            return False
        book_id = ""
        match = re.search(r"/(\d+)(?:/)?(?:[?#].*)?$", str(page_url or ""), flags=re.IGNORECASE)
        if match:
            book_id = str(match.group(1) or "")
        if not book_id:
            return False
        own_dir = re.compile(rf"/{re.escape(book_id)}/dir/?$")
        own_chapter = re.compile(rf"/{re.escape(book_id)}/\d+\.html/?$")
        chapter_links = 0
        for anchor in soup.select("a[href]"):
            path = urlparse(urljoin(page_url, str(anchor.get("href") or ""))).path
            if own_dir.search(path):
                return True
            if own_chapter.search(path):
                chapter_links += 1
                if chapter_links >= 2:
                    return True
        return False
    except Exception:
        return False


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Extract authoritative Timotxt metadata from either root or /dir HTML."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title = ""
    for selector in ("h1", "meta[property='og:title']", "title"):
        node = soup.select_one(selector)
        if node is None:
            continue
        raw = str(node.get("content") or "") if selector.startswith("meta") else " ".join(node.stripped_strings)
        title = _clean_book_title(raw)
        if title:
            break

    text = " ".join(soup.stripped_strings)
    count = max(0, int(metadata.get("chapter_count") or 0))
    for pattern in (r"章節\s*[:：]\s*(\d+)", r"章节\s*[:：]\s*(\d+)"):
        match = re.search(pattern, text)
        if match:
            count = max(count, int(match.group(1)))
            break

    # If the explicit count is absent, the URL-shaped TOC is still authoritative
    # enough to provide a lower-bound count without consulting the flaky root.
    match = re.search(r"/(\d+)/dir(?:/)?(?:[?#].*)?$", str(page_url or ""), flags=re.IGNORECASE)
    if match:
        try:
            entries = extract_toc_entries(
                str(html_text or ""),
                base_url=page_url,
                book_id=match.group(1),
                max_items=5000,
            )
            count = max(count, len(entries))
        except Exception:
            pass

    if not title:
        return dict(metadata)
    return {
        **dict(metadata),
        "exists": True,
        "title": title,
        "chapter_count": count,
        "status_text": "ok",
    }

def looks_like_verification(
    html_text: str,
    *,
    page_title: str = "",
    page_url: str = "",
) -> bool:
    """Timotxt-specific anti-bot decision.

    Timotxt's normal server-rendered HTML may contain benign Cloudflare/CDN
    references.  A real TOC or a populated ``.chapter-content`` wins over
    those broad strings.  Only strong challenge markers are treated as an
    anti-bot page when useful content is absent.
    """
    raw = str(html_text or "")
    url = str(page_url or "")

    if _has_real_toc(raw, page_url=url):
        return False
    if _has_real_chapter(raw):
        return False
    if _has_real_book_page(raw, page_url=url):
        return False

    lowered = raw.lower()
    title = str(page_title or "").lower()
    if "just a moment" in title or "attention required" in title:
        return True
    return any(marker in lowered for marker in _STRONG_VERIFICATION_MARKERS)


def build_profile(profile_cls):
    """Authoritative parser profile for timotxt.com."""
    return profile_cls(
        name="Timotxt",
        domains=["timotxt.com"],
        enabled=True,
        book_id_regex=r"timotxt\.com/(?P<id>\d+)(?:/|$)",
        book_url_template="https://www.timotxt.com/{id}/",
        toc_url_template="https://www.timotxt.com/{id}/dir",
        book_wait_css=["#detail", "#detail h1", "h1"],
        toc_wait_css=[".all.flex a[href]", ".all a[href]", ".chaplist a[href]", "a[href$='.html']"],
        toc_link_css=[".all.flex a[href]", ".all a[href]", ".chaplist a[href]", "a[href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        chapter_content_css=[".chapter-content"],
        chapter_next_css=[],
        chapter_remove_css=["script", "style", "noscript"],
        min_text_len=0,
        max_pages=1,
    )



def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract Timotxt chapters by URL shape, independent of wrapper CSS."""
    book_id_text = str(book_id or "").strip()
    if not book_id_text.isdigit():
        match = re.search(r"/(\d+)/dir(?:/)?(?:[?#].*)?$", str(base_url or ""))
        book_id_text = match.group(1) if match else ""
    if not book_id_text:
        return []

    limit = max(1, int(max_items or 5000))
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    found: list[dict] = []
    seen_urls: set[str] = set()
    chapter_path = re.compile(rf"/{re.escape(book_id_text)}/(?P<num>\d+)\.html/?$")

    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if not href or not title:
            continue
        full_url = urljoin(base_url, href)
        match = chapter_path.search(urlparse(full_url).path)
        if match is None or full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        found.append({"title": title, "url": full_url, "num": int(match.group("num"))})

    found.sort(key=lambda item: (int(item.get("num") or 0), str(item.get("url") or "")))
    return found[:limit]
