from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString


# Nana00 is server-rendered. Direct HTTP is the efficient default, while the
# existing browser transports remain bounded fallbacks for local/network quirks.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 45
CHAPTER_PAGE_DELAY_RANGE = (0.25, 0.55)
CATALOG_VERIFICATION_TIMEOUT_SEC = 30
HTTP_REQUEST_DELAY_RANGE = (0.20, 0.45)

# The book page itself contains the complete catalogue and metadata.
TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

_BOOK_TOKEN_RE = re.compile(r"^xs\d+$", re.IGNORECASE)
_BOOK_PATH_RE = re.compile(r"^/(?P<book>xs\d+)/?$", re.IGNORECASE)
_CHAPTER_PATH_RE = re.compile(
    r"^/(?P<book>xs\d+)/(?P<chapter>\d+)(?:_(?P<page>\d+))?\.html/?$",
    re.IGNORECASE,
)
_PAGE_MARKER_RE = re.compile(r"\s*[（(]\s*\d+\s*/\s*\d+\s*[）)]\s*$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# These are compatibility candidates only. Correctness does not depend on one
# wrapper class because chapter extraction has a semantic H1 fallback.
_CONTENT_SELECTORS = (
    "#content",
    ".content",
    "#chaptercontent",
    ".chapter-content",
    "#articlebody",
    ".articlebody",
    ".read-content",
    ".readcontent",
    ".yd_text2",
)

_NAV_LABELS = {
    "上一页",
    "上一頁",
    "下一页",
    "下一頁",
    "上页",
    "上頁",
    "下页",
    "下頁",
    "上一章",
    "下一章",
    "没有了",
    "沒有了",
    "书页/目录",
    "書頁/目錄",
    "书页",
    "書頁",
    "目录",
    "目錄",
}
_NAV_LABELS_COMPACT = {re.sub(r"\s+", "", item) for item in _NAV_LABELS}
_STOP_PREFIXES = (
    "热门推荐",
    "熱門推薦",
    "本站所有小说为转载作品",
    "本站所有小說為轉載作品",
    "@2023-2025 娜娜阅读网",
    "@2023-2025 娜娜閱讀網",
)
_LEADING_CHROME_PREFIXES = (
    "将本站设为首页",
    "將本站設為首頁",
    "收藏娜娜阅读网",
    "收藏娜娜閱讀網",
    "字:",
    "字：",
    "背景色:",
    "背景色：",
)


def _clean_host(value: str) -> str:
    text = str(value or "").strip().lower()
    if "://" in text:
        text = urlparse(text).netloc.lower()
    return text.split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    return _clean_host(value) == "nana00.com"


def _book_token(value: str | int, *, fallback_url: str = "") -> str:
    token = str(value or "").strip().strip("/")
    if _BOOK_TOKEN_RE.fullmatch(token):
        return token.lower()
    path = urlparse(str(fallback_url or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book") or "").lower() if match else ""


def _chapter_identity(url: str) -> tuple[str, str, int] | None:
    text = str(url or "").strip()
    parsed = urlparse(text)
    if not _is_site_host(parsed.netloc):
        return None
    match = _CHAPTER_PATH_RE.match(parsed.path)
    if match is None:
        return None
    return (
        str(match.group("book") or "").lower(),
        str(match.group("chapter") or ""),
        max(1, int(match.group("page") or 1)),
    )


def _normalize_chapter_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if not parsed.netloc:
        return ""
    return f"{parsed.scheme or 'https'}://{parsed.netloc}{parsed.path}"


def _clean_page_title(raw: str) -> str:
    value = " ".join(str(raw or "").split()).strip()
    value = _PAGE_MARKER_RE.sub("", value).strip()
    return value


def build_profile(profile_cls):
    """Authoritative parser profile for nana00.com /xsNNNNN/ books.

    Verified public URL contract:
      /xs54246/                  one book + complete catalogue
      /xs54246/30363213.html     logical chapter, physical page 1
      /xs54246/30363213_2.html   physical page 2 of the same chapter

    ``下一页`` is therefore real intra-chapter pagination, while ``下一章`` must
    never be followed by the continuation parser.
    """
    return profile_cls(
        name="Nana00",
        domains=["nana00.com"],
        enabled=True,
        # Store the whole path token (xs54956), not only its digits. This keeps
        # canonical URL generation lossless and avoids imposing numeric IDs.
        book_id_regex=r"nana00\.com/(?P<id>xs\d+)(?:/|$)",
        book_url_template="https://www.nana00.com/{id}/",
        toc_url_template="https://www.nana00.com/{id}/",
        book_wait_css=["h1"],
        toc_wait_css=["h2", "h3", "dt", "a[href$='.html']"],
        toc_link_css=["a[href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        chapter_content_css=list(_CONTENT_SELECTORS),
        # A custom chapter_next_page_url hook below is authoritative. Keeping a
        # broad selector here simply declares that logical chapters may be split.
        chapter_next_css=["a[href]"],
        chapter_remove_css=[
            "script",
            "style",
            "noscript",
            "template",
            ".ads",
            ".ad",
            ".advert",
            ".banner",
        ],
        min_text_len=0,
        max_pages=20,
    )


def is_chapter_url(url: str) -> bool:
    return _chapter_identity(url) is not None


def _anchor_rows(
    anchors,
    *,
    base_url: str,
    book_token: str,
    max_items: int,
) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    limit = max(1, int(max_items or 5000))
    for anchor in anchors:
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if not href or not title:
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not _is_site_host(parsed.netloc):
            continue
        match = _CHAPTER_PATH_RE.match(parsed.path)
        if match is None or str(match.group("book") or "").lower() != book_token:
            continue
        # TOC must point to the first physical page only. _2/_3 are parts of the
        # same logical chapter and must not become separate TOC rows.
        if match.group("page"):
            continue
        normalized = _normalize_chapter_url(full_url)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        rows.append(
            {
                "title": title,
                "url": normalized,
                "chapter_id": int(match.group("chapter")),
            }
        )
        if len(rows) >= limit:
            break
    return rows


def _find_main_text_marker(soup: BeautifulSoup):
    # The book page has a small "最新章节" block before the full "正文" list.
    # Starting after the semantic 正文 marker prevents those latest rows from
    # moving to the front of the saved TOC. Prefer small heading-like nodes: a
    # large catalogue DIV can contain thousands of descendants, and flattening
    # it repeatedly would turn this tiny lookup into expensive duplicate work.
    for node in soup.find_all(["h2", "h3", "h4", "dt", "strong", "b"]):
        text = " ".join(node.stripped_strings).strip()
        if text and len(text) <= 100 and "正文" in re.sub(r"\s+", "", text):
            return node

    # Layout fallback: inspect only direct text children of DIVs, never the
    # entire descendant catalogue.
    for node in soup.find_all("div"):
        direct = " ".join(
            str(item).strip()
            for item in node.find_all(string=True, recursive=False)
            if str(item).strip()
        ).strip()
        if direct and len(direct) <= 100 and "正文" in re.sub(r"\s+", "", direct):
            return node
    return None


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract the full body catalogue, de-duplicating the latest-chapter block."""
    token = _book_token(book_id, fallback_url=base_url)
    if not token:
        return []
    soup = BeautifulSoup(str(html_text or ""), "lxml")

    marker = _find_main_text_marker(soup)
    if marker is not None:
        rows = _anchor_rows(
            marker.find_all_next("a", href=True),
            base_url=base_url,
            book_token=token,
            max_items=max_items,
        )
        if rows:
            for row in rows:
                row.pop("chapter_id", None)
            return rows

    # Fail-safe for layout revisions: exact URL-shape filtering still excludes
    # recommendations and continuation pages. Numeric chapter-file IDs on Nana00
    # are monotonic within a book, so sorting repairs the "latest block first"
    # layout when the semantic marker is unavailable.
    rows = _anchor_rows(
        soup.find_all("a", href=True),
        base_url=base_url,
        book_token=token,
        max_items=max_items,
    )
    rows.sort(key=lambda row: (int(row.get("chapter_id") or 0), str(row.get("url") or "")))
    for row in rows:
        row.pop("chapter_id", None)
    return rows


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    result = dict(metadata)
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title = ""
    for selector in ("h1", "meta[property='og:novel:book_name']", "meta[property='og:title']", "title"):
        node = soup.select_one(selector)
        if node is None:
            continue
        raw = str(node.get("content") or "") if node.name == "meta" else " ".join(node.stripped_strings)
        raw = re.sub(r"\s*[-|_]\s*.*$", "", raw).strip()
        if raw:
            title = raw
            break

    token = _book_token("", fallback_url=page_url)
    toc = extract_toc_entries(
        str(html_text or ""),
        base_url=page_url,
        book_id=token,
        max_items=5000,
    ) if token else []
    if title:
        result.update(
            {
                "exists": True,
                "title": title,
                "chapter_count": max(int(result.get("chapter_count") or 0), len(toc)),
                "status_text": "ok",
            }
        )
    return result


def _find_content_node(soup: BeautifulSoup):
    for selector in _CONTENT_SELECTORS:
        try:
            node = soup.select_one(selector)
        except Exception:
            node = None
        if node is None:
            continue
        text = " ".join(node.stripped_strings).strip()
        if len(text) >= 30:
            return node
    return None


def _text_after_h1(soup: BeautifulSoup) -> str:
    heading = soup.find("h1")
    if heading is None:
        return ""
    out: list[str] = []
    for element in heading.next_elements:
        if not isinstance(element, NavigableString):
            continue
        parent = getattr(element, "parent", None)
        if getattr(parent, "name", "") in {"script", "style", "noscript", "template"}:
            continue
        text = str(element or "").strip()
        if not text:
            continue
        if any(text.startswith(prefix) for prefix in _STOP_PREFIXES):
            break
        out.append(text)
    return "\n".join(out).strip()


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = _CONTROL_RE.sub("", value)
    clean_title = _clean_page_title(title)
    out: list[str] = []
    for raw_line in value.split("\n"):
        line = " ".join(str(raw_line or "").split()).strip()
        if not line:
            continue
        if any(line.startswith(prefix) for prefix in _STOP_PREFIXES):
            break
        compact = re.sub(r"\s+", "", line)
        if compact in _NAV_LABELS_COMPACT:
            continue
        if any(line.startswith(prefix) for prefix in _LEADING_CHROME_PREFIXES):
            continue
        if line.startswith("本章未完") and ("下一页" in line or "下一頁" in line):
            continue
        if "娜娜阅读网" in line and ">" in line:
            continue
        if "娜娜閱讀網" in line and ">" in line:
            continue
        if clean_title and _clean_page_title(line) == clean_title:
            continue
        # Remove the rendered (N / M) page marker if a wrapper glued it to the
        # first content line, but never touch ordinary parenthetical prose.
        line = _PAGE_MARKER_RE.sub("", line).strip()
        if line:
            out.append(line)
    return "\n".join(out).strip()


def extract_chapter_page(
    html_text: str,
    *,
    title_hint: str,
    page_url: str,
    selectors: dict,
) -> dict:
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    heading = soup.find("h1")
    page_title = _clean_page_title(" ".join(heading.stripped_strings) if heading is not None else title_hint)

    node = _find_content_node(soup)
    if node is not None:
        for bad in node.select("script, style, noscript, template"):
            bad.decompose()
        for br in node.find_all("br"):
            br.replace_with("\n")
        raw_text = str(node.get_text("\n", strip=True) or "")
    else:
        raw_text = _text_after_h1(soup)

    logical_title = str(title_hint or page_title or "").strip()
    text = clean_chapter_text(raw_text, title=logical_title or page_title, page_url=page_url)
    return {"title": page_title, "text": text}


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    if not is_chapter_url(page_url):
        return False
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    if soup.find("h1") is None:
        return False
    node = _find_content_node(soup)
    if node is not None:
        text = clean_chapter_text("\n".join(node.stripped_strings), title="", page_url=page_url)
        return len(text) >= 2
    text = clean_chapter_text(_text_after_h1(soup), title="", page_url=page_url)
    return len(text) >= 2


def chapter_browser_readiness(page, *, page_url: str, html_text: str, content_css: list[str]):
    return {
        "ready": chapter_html_usable(html_text, page_url=page_url, content_css=content_css),
        "settle_ms": 150,
        "poll_ms": 200,
    }


def chapter_next_page_url(
    html_text: str,
    *,
    base_url: str,
    logical_url: str = "",
    title_hint: str = "",
) -> str:
    """Return only the next physical page of this chapter, never 下一章.

    Nana00 uses ``<chapter>.html`` -> ``<chapter>_2.html`` -> ``_3.html``.
    The visible reader also contains a 下一章 control, so the shared generic
    pagination heuristic is intentionally not used for this domain.
    """
    current = _chapter_identity(base_url)
    if current is None:
        return ""
    current_book, current_chapter, current_page = current
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    candidates: list[tuple[int, str]] = []

    for anchor in soup.find_all("a", href=True):
        label = re.sub(r"\s+", "", " ".join(anchor.stripped_strings)).strip()
        if not label:
            continue
        is_forward_page = (
            label in {"下一页", "下一頁", "下页", "下頁"}
            or ("本章未完" in label and ("下一页" in label or "下一頁" in label))
        )
        if not is_forward_page:
            continue
        full_url = urljoin(base_url, str(anchor.get("href") or "").strip())
        identity = _chapter_identity(full_url)
        if identity is None:
            continue
        book, chapter, page_no = identity
        if book != current_book or chapter != current_chapter or page_no <= current_page:
            continue
        candidates.append((page_no, _normalize_chapter_url(full_url)))

    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]
