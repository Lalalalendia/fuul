from __future__ import annotations

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 30
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)
CATALOG_VERIFICATION_TIMEOUT_SEC = 45

import re
from collections.abc import Callable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


_BOOK_PAGE_RE = re.compile(r"/book/(?P<book_id>\d+)(?:_(?P<page>\d+))?/?(?:$|[?#])", re.IGNORECASE)
_PAGE_MARKER_RE = re.compile(r"[（(]\s*第\s*\d+\s*/\s*\d+\s*页\s*[）)]")
_CONTINUATION_MARKERS = (
    "（本章未完，请点击下一页继续阅读）",
    "(本章未完，请点击下一页继续阅读)",
)


def build_profile(profile_cls):
    """Authoritative parser profile for qidiy.com."""
    return profile_cls(
        name="Qidiy",
        domains=["qidiy.com"],
        enabled=True,
        book_id_regex=r"qidiy\.com/book/(?P<id>\d+)(?:_\d+)?/?(?:$|[?#])",
        book_url_template="https://www.qidiy.com/book/{id}/",
        toc_url_template="https://www.qidiy.com/book/{id}/",
        book_wait_css=[".detail-box .info h1", ".row-section", "h1"],
        toc_wait_css=["select[name='pageselect'] option", ".row-section .section-list a"],
        toc_link_css=[".row-section .section-box:nth-of-type(2) .section-list a"],
        toc_expand_css=[],
        chapter_title_css=["h1.title"],
        chapter_content_css=["#content"],
        chapter_next_css=[".section-opt a"],
        chapter_remove_css=["script", "style", "noscript"],
        min_text_len=0,
        max_pages=20,
    )


def _clean_book_title(raw: str) -> str:
    value = re.sub(r"\s+", " ", str(raw or "")).strip()
    value = re.sub(r"\s*[-|_]\s*.*$", "", value).strip()
    return value


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Qidiy's first <h1> can be the site logo; prefer novel metadata explicitly."""
    result = dict(metadata)
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title = ""
    for selector in (
        "meta[property='og:novel:book_name']",
        "meta[property='og:title']",
        ".detail-box .info h1",
        ".book-info h1",
    ):
        node = soup.select_one(selector)
        if node is None:
            continue
        if node.name == "meta":
            title = _clean_book_title(node.get("content") or "")
        else:
            title = _clean_book_title(" ".join(node.stripped_strings))
        if title:
            break
    if title:
        result.update({"title": title, "exists": True, "status_text": "ok"})
    return result


def _is_domain(value: str) -> bool:
    text = str(value or "").strip().lower()
    if "://" in text:
        text = urlparse(text).netloc.lower()
    return text.split(":", 1)[0].removeprefix("www.") == "qidiy.com"


def is_chapter_url(url: str) -> bool:
    text = str(url or "").strip()
    if not _is_domain(text):
        return False
    return bool(re.match(r"^/book/\d+/\d+(?:/\d+)?\.html$", urlparse(text).path, flags=re.IGNORECASE))


def catalog_page_urls(html_text: str, *, base_url: str, book_id: str | int) -> list[str]:
    book_id_text = str(book_id or "").strip()
    if not book_id_text.isdigit():
        return []
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    candidates: list[tuple[int, str]] = []
    seen: set[str] = set()
    for option in soup.select("select[name='pageselect'] option[value]"):
        href = str(option.get("value") or "").strip()
        if not href:
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        match = _BOOK_PAGE_RE.search(parsed.path)
        if not match or str(match.group("book_id") or "") != book_id_text:
            continue
        page_no = int(match.group("page") or 1)
        normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if normalized in seen:
            continue
        seen.add(normalized)
        candidates.append((page_no, normalized))

    if not candidates:
        parsed = urlparse(base_url)
        return [f"{parsed.scheme}://{parsed.netloc}/book/{book_id_text}/"] if parsed.scheme and parsed.netloc else []
    candidates.sort(key=lambda item: item[0])
    return [url for _page_no, url in candidates]


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract only the 正文 list, never the duplicated latest-chapters block."""
    book_id_text = str(book_id or "").strip()
    if not book_id_text.isdigit():
        return []
    soup = BeautifulSoup(str(html_text or ""), "lxml")

    chapter_box = None
    for heading in soup.select(".row-section h2.layout-tit"):
        if "正文" not in " ".join(heading.stripped_strings):
            continue
        sibling = heading.find_next_sibling("div", class_="section-box")
        if sibling is not None:
            chapter_box = sibling
            break
    if chapter_box is None:
        boxes = soup.select(".row-section .section-box")
        chapter_box = boxes[-1] if len(boxes) >= 2 else boxes[0] if boxes else None
    if chapter_box is None:
        return []

    found: list[dict] = []
    seen_urls: set[str] = set()
    path_re = re.compile(rf"^/book/{re.escape(book_id_text)}/\d+\.html$", re.IGNORECASE)
    limit = max(1, int(max_items or 5000))
    for anchor in chapter_box.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if not href or not title:
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not _is_domain(parsed.netloc) or not path_re.match(parsed.path):
            continue
        normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if normalized in seen_urls:
            continue
        seen_urls.add(normalized)
        found.append({"title": title, "url": normalized})
        if len(found) >= limit:
            break
    return found


def collect_toc_entries(
    first_html: str,
    *,
    first_url: str,
    book_id: str | int,
    fetch_html: Callable[[str], str] | None,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> tuple[list[dict], list[str]]:
    """Collect all static catalogue pages in source order."""
    page_urls = catalog_page_urls(first_html, base_url=first_url, book_id=book_id)[:100]
    first_parsed = urlparse(first_url)
    first_identity = (first_parsed.netloc.lower(), first_parsed.path.rstrip("/") or "/")
    rows: list[dict] = []
    seen_urls: set[str] = set()
    visited_pages: list[str] = []
    limit = max(1, int(max_items or 5000))

    for page_url in page_urls:
        parsed = urlparse(page_url)
        identity = (parsed.netloc.lower(), parsed.path.rstrip("/") or "/")
        if identity == first_identity:
            html_text = first_html
        else:
            if fetch_html is None:
                raise RuntimeError("Qidiy catalogue requires fetch_html for additional pages")
            html_text = str(fetch_html(page_url) or "")
        visited_pages.append(page_url)
        for row in extract_toc_entries(html_text, base_url=page_url, book_id=book_id, max_items=limit):
            url = str(row.get("url") or "")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            rows.append(dict(row))
            if len(rows) >= limit:
                return rows, visited_pages
    return rows, visited_pages


def chapter_next_page_url(html_text: str, *, base_url: str) -> str:
    """Return explicit 下一页 continuation only, never 下一章."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    for anchor in soup.select(".section-opt a[href]"):
        label = " ".join(anchor.stripped_strings).strip()
        if label not in {"下一页", "下一頁"}:
            continue
        href = str(anchor.get("href") or "").strip()
        if href:
            return urljoin(base_url, href)
    return ""


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    """Drop Qidiy's page marker and continuation footer from one physical page."""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        return ""
    lines = [line.strip() for line in value.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    if lines:
        first = lines[0]
        clean_title = str(title or "").strip()
        marker = _PAGE_MARKER_RE.search(first)
        marker_only = bool(marker and not (first[: marker.start()] + first[marker.end() :]).strip())
        if marker and (marker_only or not clean_title or clean_title in first or first.startswith("第")):
            lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if lines and any(marker in lines[-1] for marker in _CONTINUATION_MARKERS):
        lines.pop()
    return "\n".join(line for line in lines if line).strip()


# Compatibility names used by older callers/tests.  The implementation still
# lives only in this site module.
is_qidiy_domain = _is_domain
is_qidiy_chapter_url = is_chapter_url
qidiy_book_id_from_url = lambda url: (lambda m: str(m.group("book_id") or "") if m else "")(_BOOK_PAGE_RE.search(urlparse(str(url or "").strip()).path))
qidiy_catalog_page_urls = catalog_page_urls
extract_qidiy_toc_entries = extract_toc_entries
collect_qidiy_toc_entries = collect_toc_entries
qidiy_next_chapter_page_url = chapter_next_page_url
clean_qidiy_chapter_page_text = lambda text, *, toc_title: clean_chapter_text(text, title=toc_title)
