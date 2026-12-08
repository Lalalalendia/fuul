from __future__ import annotations

import re
from collections import deque
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

# Public mobile xqishuta source rules (2024-10-16) describe an ordinary
# server-rendered reader. Keep browser fallbacks because availability and
# anti-bot behaviour can vary by route/network.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_PAGE_DELAY_RANGE = (0.45, 0.9)

_BOOK_PATH_RE = re.compile(r"^/Shtml(?P<book_id>\d+)(?:\.html)?/?$", re.IGNORECASE)
_HTML_PATH_RE = re.compile(r"\.html?/?$", re.IGNORECASE)
_PAGE_COUNTER_RE = re.compile(r"^[（(]\s*第\s*\d+\s*/\s*\d+\s*页\s*[）)]$")
_CHAPTER_HEADING_RE = re.compile(r"^第\s*[^\n]{0,80}?章(?:\s+.*)?$")
_NAV_LABELS = {
    "上一页", "上一頁", "下一页", "下一頁",
    "上一章", "下一章", "返回目录", "返回目錄",
    "目录", "目錄", "加入书签", "加入書籤",
    "首页", "首頁", "末页", "末頁",
}
_REMOVE_SELECTORS = (
    "script", "style", "noscript", "iframe", "nav", "header", "footer",
    ".ads", ".ad", ".advert", "#ad", ".banner", "ins.adsbygoogle",
    ".adsbygoogle", "[id*='ads']", "[class*='ads']",
    "[id*='google_ads']", "[class*='google_ads']",
)


def _clean_host(value: str) -> str:
    return str(value or "").strip().lower().split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    return _clean_host(value) in {"xqishuta.net", "m.xqishuta.net"}


def _canonical_url(base_url: str, href: str) -> str:
    raw = str(href or "").strip()
    if not raw or raw.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
        return ""
    full = urljoin(base_url, raw)
    parsed = urlparse(full)
    if not _is_site_host(parsed.netloc):
        return ""
    if parsed.scheme.lower() not in {"http", "https"}:
        return ""
    # Query strings occasionally carry reader/pager state and therefore must be
    # preserved. Fragments are never part of source identity.
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", parsed.query, ""))


def _book_id_from_url(value: str) -> str:
    parsed = urlparse(str(value or "").strip())
    match = _BOOK_PATH_RE.match(parsed.path)
    return str(match.group("book_id") or "") if match else ""


def build_profile(profile_cls):
    """Authoritative mobile 奇书网 parser profile.

    Observed/public source contract for ``m.xqishuta.net``:
      * book page: ``/Shtml<ID>.html``;
      * TOC rows: ``.list_xm li a``;
      * TOC pagination: ``option[value]`` or explicit ``下一页``;
      * chapter body: ``#novelcontent``;
      * physical chapter continuation: explicit ``下一页``.

    Chapter hrefs are deliberately never synthesized. The TOC href is the
    physical source identity because this template does not publish a stable
    numeric URL formula in its source rules.
    """
    return profile_cls(
        name="xqishuta.net",
        domains=["xqishuta.net"],
        enabled=True,
        book_id_regex=r"(?:m\.)?xqishuta\.net/Shtml(?P<id>\d+)\.html(?:[?#]|$)",
        book_url_template="http://m.xqishuta.net/Shtml{id}.html",
        toc_url_template="http://m.xqishuta.net/Shtml{id}.html",
        book_wait_css=["h3", ".intro", ".infotype", ".list_xm"],
        toc_wait_css=[".list_xm li a", ".list_xm a"],
        toc_link_css=[".list_xm li a", ".list_xm a"],
        toc_expand_css=[],
        chapter_title_css=["h1", "h3", ".nr_title", ".title"],
        chapter_content_css=["#novelcontent"],
        # Pagination is site-owned; generic CSS must not confuse 下一页 and 下一章.
        chapter_next_css=[],
        chapter_remove_css=list(_REMOVE_SELECTORS),
        min_text_len=80,
        max_pages=20,
    )


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Use the mobile book-card title (h3) instead of a generic site <title>."""
    result = dict(metadata or {})
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    node = soup.select_one("h3")
    title = " ".join(node.stripped_strings).strip() if node is not None else ""
    if title:
        result["title"] = title
        result["exists"] = True
        result["status_text"] = str(result.get("status_text") or "ok")
    return result


def _toc_row(anchor, *, base_url: str) -> dict | None:
    href = str(anchor.get("href") or "").strip()
    title = " ".join(anchor.stripped_strings).strip()
    if not href or not title or title in _NAV_LABELS:
        return None
    url = _canonical_url(base_url, href)
    if not url:
        return None
    parsed = urlparse(url)
    # A row inside .list_xm is chapter-authoritative, but reject obvious book,
    # search and category links if a template mixes utility anchors into the list.
    if _BOOK_PATH_RE.match(parsed.path):
        return None
    lower_path = parsed.path.lower()
    if not _HTML_PATH_RE.search(lower_path):
        return None
    if any(piece in lower_path for piece in ("/search", "/soft/", "/sort", "/index")):
        return None
    return {"title": title, "url": url}


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract only chapter anchors from the mobile ``.list_xm`` catalogue.

    DOM order is authoritative. We never sort by a chapter number parsed from the
    title because bonus/notices can legitimately interrupt numbering.
    """
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    limit = max(1, int(max_items or 5000))
    rows: list[dict] = []
    seen: set[str] = set()

    anchors = soup.select(".list_xm li a[href]")
    if not anchors:
        anchors = soup.select(".list_xm a[href]")
    for anchor in anchors:
        row = _toc_row(anchor, base_url=base_url)
        if row is None:
            continue
        url = str(row["url"])
        if url in seen:
            continue
        seen.add(url)
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _pager_candidates(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    chapter_urls: set[str],
) -> list[str]:
    """Return catalog-page URLs advertised by the current TOC page.

    Legado's current rule is ``option@value || text.下一页@href``. Prefer the
    explicit option list because it exposes every catalogue page at once; fall
    back to an exact 下一页 link for templates with a simple next-page pager.
    """
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    found: list[str] = []
    seen: set[str] = set()
    book_token = str(book_id or "").strip()

    def add(raw: str) -> None:
        url = _canonical_url(base_url, raw)
        if not url or url in seen or url in chapter_urls:
            return
        parsed = urlparse(url)
        if not _HTML_PATH_RE.search(parsed.path.lower()):
            return
        # TOC page identities for this template carry the source book ID in
        # path or query. This prevents unrelated select boxes from becoming
        # accidental catalogue pagination.
        if book_token and book_token not in f"{parsed.path}?{parsed.query}":
            return
        seen.add(url)
        found.append(url)

    for option in soup.select("select option[value]"):
        add(str(option.get("value") or ""))

    # Some mirrors/template revisions expose only 下一页. Keep it exact and do
    # not accept 下一章, which belongs to reader navigation rather than TOC paging.
    for anchor in soup.select("a[href]"):
        label = " ".join(anchor.stripped_strings).strip()
        if label in {"下一页", "下一頁"}:
            add(str(anchor.get("href") or ""))

    return found


def collect_toc_entries(
    first_html: str,
    *,
    first_url: str,
    book_id: str | int,
    fetch_html,
    selectors: list[str] | None = None,
    max_items: int = 5000,
    log_fn=None,
) -> tuple[list[dict], list[str]]:
    """Walk all advertised xqishuta TOC pages in source order."""
    limit = max(1, int(max_items or 5000))
    first = _canonical_url(first_url, first_url) or str(first_url or "").strip()
    queue: deque[tuple[str, str | None]] = deque([(first, str(first_html or ""))])
    queued: set[str] = {first}
    visited: set[str] = set()
    pages: list[str] = []
    entries: list[dict] = []
    seen_chapters: set[str] = set()

    while queue and len(pages) < 200 and len(entries) < limit:
        page_url, supplied_html = queue.popleft()
        if page_url in visited:
            continue
        visited.add(page_url)
        if supplied_html is None:
            if fetch_html is None:
                raise RuntimeError("xqishuta catalogue requires fetch_html for additional pages")
            html_text = str(fetch_html(page_url) or "")
        else:
            html_text = supplied_html
        pages.append(page_url)

        page_rows = extract_toc_entries(
            html_text,
            base_url=page_url,
            book_id=book_id,
            selectors=selectors,
            max_items=limit,
        )
        new_rows = 0
        for row in page_rows:
            url = str(row.get("url") or "")
            if not url or url in seen_chapters:
                continue
            seen_chapters.add(url)
            entries.append(dict(row))
            new_rows += 1
            if len(entries) >= limit:
                break

        if callable(log_fn):
            log_fn(
                f"[SOURCE_TOC_BATCH][XQISHUTA.NET] page={len(pages)} | "
                f"new={new_rows} | chapters={len(entries)} | url={page_url}"
            )

        if len(entries) >= limit:
            break

        for candidate in _pager_candidates(
            html_text,
            base_url=page_url,
            book_id=book_id,
            chapter_urls=seen_chapters,
        ):
            if candidate in queued or candidate in visited:
                continue
            queued.add(candidate)
            queue.append((candidate, None))

    if queue and len(pages) >= 200:
        raise RuntimeError("xqishuta catalogue pagination exceeded 200 pages")
    return entries, pages or [first]


def _node_text(node) -> str:
    if node is None:
        return ""
    clone = BeautifulSoup(str(node), "lxml")
    root = clone.body or clone
    for selector in _REMOVE_SELECTORS:
        try:
            for bad in root.select(selector):
                bad.decompose()
        except Exception:
            continue
    for br in root.find_all("br"):
        br.replace_with("\n")
    return str(root.get_text("\n", strip=True) or "").strip()


def _normalized_line(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip()


def _is_site_boilerplate(line: str) -> bool:
    value = str(line or "").strip()
    if not value:
        return True
    compact = _normalized_line(value)
    if value in _NAV_LABELS:
        return True
    if _PAGE_COUNTER_RE.fullmatch(value):
        return True
    if re.fullmatch(r"[（(]本章.{0,40}阅读[）)]", value):
        return True
    if compact.startswith(("加入书签", "加入書籤", "返回目录", "返回目錄")) and len(value) <= 80:
        return True
    # Public source rule used a broad "最新.*" deletion. Keep our version
    # narrower so ordinary narrative sentences beginning with 最新 are preserved.
    if value.startswith("最新") and len(value) <= 160 and any(
        marker in value for marker in ("网址", "網址", "域名", "小说", "小說", "章节", "章節", "阅读", "閱讀")
    ):
        return True
    return False


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    """Remove xqishuta reader chrome without deleting real novel prose."""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = [line.strip() for line in value.splitlines()]
    clean_title = _normalized_line(title)
    out: list[str] = []

    for position, line in enumerate(raw_lines):
        if not line or _is_site_boilerplate(line):
            continue
        compact = _normalized_line(line)
        if clean_title and compact == clean_title:
            continue
        # Some pages repeat the chapter heading as the first #novelcontent line.
        # Only drop this heading-shaped line near the beginning, never a later
        # narrative sentence that happens to mention 第...章.
        if position <= 2 and len(line) <= 160 and _CHAPTER_HEADING_RE.fullmatch(line):
            continue
        out.append(line)
    return "\n".join(out).strip()


def extract_chapter_page(
    html_text: str,
    *,
    title_hint: str,
    page_url: str,
    selectors: dict,
) -> dict:
    """Extract one physical page from current ``#novelcontent`` template."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title = ""
    for css in ("h1", "h3", ".nr_title", ".title"):
        try:
            node = soup.select_one(css)
        except Exception:
            node = None
        if node is not None:
            title = " ".join(node.stripped_strings).strip()
            if title:
                break

    container = soup.select_one("#novelcontent")
    raw = _node_text(container)
    logical_title = str(title_hint or title or "").strip()
    return {
        "title": title,
        "text": clean_chapter_text(raw, title=logical_title, page_url=page_url),
    }


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    raw = str(html_text or "")
    if not raw:
        return False
    soup = BeautifulSoup(raw, "lxml")
    node = soup.select_one("#novelcontent")
    if node is None:
        return False
    text = clean_chapter_text(_node_text(node), title="", page_url=page_url)
    return len(text) >= 40


def chapter_next_page_url(
    html_text: str,
    *,
    base_url: str,
    logical_url: str = "",
    title_hint: str = "",
) -> str:
    """Follow exact physical ``下一页`` only; never ``下一章``."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    for anchor in soup.select("a[href]"):
        label = " ".join(anchor.stripped_strings).strip()
        if label not in {"下一页", "下一頁"}:
            continue
        candidate = _canonical_url(base_url, str(anchor.get("href") or ""))
        if not candidate or candidate == base_url:
            continue
        # A physical continuation must remain an HTML reader page on this host.
        parsed = urlparse(candidate)
        if not _HTML_PATH_RE.search(parsed.path.lower()):
            continue
        return candidate
    return ""
