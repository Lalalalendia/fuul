from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


# Greatlyname is server-rendered. The book page already contains the complete
# catalogue, and split chapter pages are ordinary GETs. Chrome is only a fallback.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 30
CHAPTER_PAGE_DELAY_RANGE = (0.2, 0.5)
CATALOG_VERIFICATION_TIMEOUT_SEC = 20

TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

_BOOK_PATH_RE = re.compile(r"^/shu/(?P<book_id>\d+)\.html/?$", flags=re.IGNORECASE)
_CHAPTER_PATH_RE = re.compile(
    r"^/shu/(?P<book_id>\d+)/(?P<chapter_id>\d+)(?:_(?P<page_no>\d+))?\.html/?$",
    flags=re.IGNORECASE,
)

_NEXT_PAGE_LABELS = {"下一页", "下一頁", "下页", "下頁"}
_NAV_LABELS = {
    "上一章",
    "上一页",
    "上一頁",
    "上页",
    "上頁",
    "书页/目录",
    "書頁/目錄",
    "书页",
    "書頁",
    "目录",
    "目錄",
    "下一页",
    "下一頁",
    "下页",
    "下頁",
    "下一章",
}

_CONTENT_SELECTORS = (
    "#content",
    "#chaptercontent",
    "#chapter-content",
    ".chapter-content",
    ".read-content",
    ".readcontent",
    ".article-content",
    ".articlebody",
    ".content",
    "article",
    "main",
)

_SITE_TAIL_MARKERS = (
    "快眼看书",
    "快眼看書",
    "书友最值得收藏的网络小说阅读网",
    "書友最值得收藏的網絡小說閱讀網",
    "简体版 · 繁體版",
    "简体版·繁體版",
)


def _clean_host(value: str) -> str:
    return str(value or "").lower().split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    return _clean_host(value) == "greatlyname.com"


def _book_id_from_url(value: str) -> str:
    path = urlparse(str(value or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book_id") or "").strip() if match else ""


def build_profile(profile_cls):
    """Authoritative source profile for greatlyname.com (快眼看书).

    Current public URL contract:
      /shu/<book_id>.html                     book + complete catalogue
      /shu/<book_id>/<chapter_id>.html        chapter page 1
      /shu/<book_id>/<chapter_id>_<n>.html    continuation page n

    The book page repeats the newest chapters before the complete catalogue. The
    custom TOC extractor below keeps the *last* occurrence of each chapter URL so
    the repeated "latest" block cannot move new chapters to the front of the DB.
    """
    return profile_cls(
        name="greatlyname.com",
        domains=["greatlyname.com"],
        enabled=True,
        book_id_regex=r"greatlyname\.com/shu/(?P<id>\d+)(?:\.html|/)",
        book_url_template="https://www.greatlyname.com/shu/{id}.html",
        # There is no separate catalogue endpoint: the book page is the TOC.
        toc_url_template="https://www.greatlyname.com/shu/{id}.html",
        book_wait_css=["h1"],
        toc_wait_css=["a[href*='/shu/'][href$='.html']"],
        toc_link_css=["a[href*='/shu/'][href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        # Multiple conservative candidates are kept because the site has changed
        # wrappers over time. The executable hooks do not depend on one CSS name.
        chapter_content_css=list(_CONTENT_SELECTORS),
        # Presence of next_css tells the common transport that this profile owns
        # physical-page continuation. The custom hook only accepts 下一页, never 下一章.
        chapter_next_css=["a[href]"],
        chapter_remove_css=[
            "script",
            "style",
            "noscript",
            "header",
            "footer",
            "nav",
            ".ads",
            ".ad",
            ".advert",
            "#ad",
            ".banner",
            "ins",
        ],
        min_text_len=80,
        max_pages=10,
    )


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Read the site's explicit `目录（N章）` counter when present.

    Generic metadata may interpret the newest visible chapter number as the total.
    Greatlyname exposes an explicit directory count, which is safer for diagnostics.
    The saved TOC count remains authoritative after persistence.
    """
    result = dict(metadata or {})
    text = BeautifulSoup(str(html_text or ""), "lxml").get_text(" ", strip=True)
    match = re.search(r"目录\s*[（(]\s*(\d+)\s*章\s*[）)]", text)
    if match:
        result["chapter_count"] = int(match.group(1))
    return result


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract the complete catalogue in real source order.

    Greatlyname renders a reverse-ordered "latest chapters" block first and then
    the complete catalogue. Keeping the first occurrence would therefore produce
    a corrupt order. We keep the last DOM occurrence for each canonical chapter
    URL; those last occurrences belong to the full catalogue.
    """
    book_id_text = str(book_id or "").strip() or _book_id_from_url(base_url)
    if not book_id_text:
        return []

    soup = BeautifulSoup(str(html_text or ""), "lxml")
    last_by_url: dict[str, tuple[int, dict]] = {}
    position = 0

    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if not href or not title:
            continue

        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not _is_site_host(parsed.netloc):
            continue
        match = _CHAPTER_PATH_RE.match(parsed.path)
        if match is None or str(match.group("book_id") or "") != book_id_text:
            continue
        # TOC identity is one logical chapter. Continuation URLs (_2, _3, ...) are
        # physical pages and must never become separate DB chapters.
        if match.group("page_no"):
            continue

        canonical = f"https://www.greatlyname.com{parsed.path}"
        last_by_url[canonical] = (position, {"title": title, "url": canonical})
        position += 1

    ordered = [row for _pos, row in sorted(last_by_url.values(), key=lambda item: item[0])]
    return ordered[: max(1, int(max_items or 5000))]


def is_chapter_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    return _is_site_host(parsed.netloc) and _CHAPTER_PATH_RE.match(parsed.path) is not None


def _node_text(node) -> str:
    if node is None:
        return ""
    try:
        clone = BeautifulSoup(str(node), "lxml")
        root = clone.body or clone
        for bad in root.select("script, style, noscript, header, footer, nav, .ads, .ad, .advert, #ad, .banner, ins"):
            bad.decompose()
        for br in root.find_all("br"):
            br.replace_with("\n")
        return str(root.get_text("\n", strip=True) or "").strip()
    except Exception:
        return ""


def _best_content_node(soup: BeautifulSoup):
    """Pick a real reader body without depending on one historical CSS class."""
    candidates: list[tuple[int, int, object]] = []
    for rank, selector in enumerate(_CONTENT_SELECTORS):
        try:
            nodes = soup.select(selector)
        except Exception:
            continue
        for node in nodes:
            text = _node_text(node)
            if len(text) < 40:
                continue
            # Prefer specific known containers, but among equal specificity keep
            # the node with more prose. `main` is intentionally ranked last.
            candidates.append((rank, -len(text), node))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def _fallback_reader_text(soup: BeautifulSoup) -> str:
    """Last-resort extraction bounded by the chapter heading and pager.

    This is only used when the site renames its content wrapper. It deliberately
    avoids returning the entire `<body>`, which would mix menus/catalogue into a
    valid-looking chapter.
    """
    heading = soup.find("h1")
    if heading is None:
        return ""

    pieces: list[str] = []
    node = heading.find_next()
    seen_nodes = 0
    while node is not None and seen_nodes < 3000:
        seen_nodes += 1
        if getattr(node, "name", None) in {"script", "style", "noscript", "header", "footer", "nav"}:
            node = node.find_next()
            continue
        if getattr(node, "name", None) == "a":
            label = " ".join(node.stripped_strings).strip()
            if label in _NAV_LABELS:
                # Pager reached: everything after this is site chrome.
                break
        if getattr(node, "name", None) in {"p", "div"}:
            text = _node_text(node)
            if text and len(text) >= 40:
                pieces.append(text)
                # The first sizeable post-heading reader block is normally the
                # full body. Stop to avoid duplicating nested child containers.
                break
        node = node.find_next()
    return "\n".join(pieces).strip()


def _clean_extracted_text(text: str, *, page_title: str = "") -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in value.split("\n")]

    # Remove reader chrome only when it occupies a whole line. Prose mentioning
    # the same words remains untouched.
    cleaned: list[str] = []
    for line in lines:
        if not line:
            continue
        if page_title and line == page_title:
            continue
        if line in _NAV_LABELS:
            continue
        if any(line == marker or line.startswith(marker) for marker in _SITE_TAIL_MARKERS):
            continue
        cleaned.append(line)

    # A broad compatibility container may include the compact metadata line
    # directly below h1: `<book> <author> 8817 字 2023-11-03`. Remove only that
    # strongly-shaped leading line, never arbitrary short prose.
    while cleaned and (
        re.search(r"\b\d+\s*字\b", cleaned[0])
        and (re.search(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", cleaned[0]) or len(cleaned[0]) < 120)
    ):
        cleaned.pop(0)

    return "\n".join(cleaned).strip()


def extract_chapter_page(
    html_text: str,
    *,
    title_hint: str,
    page_url: str,
    selectors: dict,
) -> dict:
    """Extract one physical reader page using content-first semantics."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title_node = soup.find("h1")
    page_title = " ".join(title_node.stripped_strings).strip() if title_node is not None else ""

    node = _best_content_node(soup)
    raw_text = _node_text(node) if node is not None else _fallback_reader_text(soup)
    text = _clean_extracted_text(raw_text, page_title=page_title)
    return {
        "title": page_title,
        "text": text,
    }


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    """HTTP 200 is usable only if a real reader body can be extracted."""
    raw = str(html_text or "")
    if not raw:
        return False
    try:
        extracted = extract_chapter_page(raw, title_hint="", page_url=page_url, selectors={})
    except Exception:
        return False
    return len(str(extracted.get("text") or "").strip()) >= 40


def chapter_browser_readiness(page, *, page_url: str, html_text: str, content_css: list[str]) -> dict:
    # Do not wait on one fragile CSS selector. The same parser used for HTTP tells
    # us whether the current DOM already contains meaningful chapter prose.
    return {
        "ready": chapter_html_usable(html_text, page_url=page_url, content_css=content_css),
        "settle_ms": 150,
        "poll_ms": 200,
    }


def chapter_next_page_url(html_text: str, *, base_url: str) -> str:
    """Follow only physical continuation (`下一页`), never the next chapter."""
    current = urlparse(str(base_url or "").strip())
    current_match = _CHAPTER_PATH_RE.match(current.path)
    if current_match is None:
        return ""

    current_book = str(current_match.group("book_id") or "")
    current_chapter = str(current_match.group("chapter_id") or "")
    current_page = int(current_match.group("page_no") or 1)

    soup = BeautifulSoup(str(html_text or ""), "lxml")
    for anchor in soup.select("a[href]"):
        label = " ".join(anchor.stripped_strings).strip()
        if label not in _NEXT_PAGE_LABELS:
            continue
        href = str(anchor.get("href") or "").strip()
        if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not _is_site_host(parsed.netloc):
            continue
        match = _CHAPTER_PATH_RE.match(parsed.path)
        if match is None:
            continue
        if str(match.group("book_id") or "") != current_book:
            continue
        if str(match.group("chapter_id") or "") != current_chapter:
            continue
        candidate_page = int(match.group("page_no") or 1)
        if candidate_page != current_page + 1:
            continue
        return f"https://www.greatlyname.com{parsed.path}"
    return ""


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    return _clean_extracted_text(str(text or ""), page_title=str(title or "").strip())
