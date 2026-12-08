from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


# The site is server-rendered. Direct HTTP is the normal path; browser navigation
# is only a fallback for a local/network anomaly. BROWSER_FETCH adds no value here.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 30
CHAPTER_PAGE_DELAY_RANGE = (0.2, 0.5)
CATALOG_VERIFICATION_TIMEOUT_SEC = 30

# /n/<slug>/xiaoshuo.html contains both the book title and the complete catalogue,
# so there is no reason to probe the landing page first.
TOC_FIRST = True
TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

_BOOK_PATH_RE = re.compile(r"^/n/(?P<book_id>[^/?#]+)/?$", flags=re.IGNORECASE)
_TOC_PATH_RE = re.compile(r"^/n/(?P<book_id>[^/?#]+)/xiaoshuo\.html/?$", flags=re.IGNORECASE)
_CHAPTER_PATH_RE = re.compile(
    r"^/n/(?P<book_id>[^/?#]+)/(?P<chapter_file>[^/?#]+)\.html/?$",
    flags=re.IGNORECASE,
)
_RESERVED_FILES = {"xiaoshuo", "index", "list", "catalog", "catalogue"}


def _clean_host(value: str) -> str:
    return str(value or "").lower().split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    host = _clean_host(value)
    return host in {"quanben-xiaoshuo.com", "big5.quanben-xiaoshuo.com"}


def _book_id_from_url(value: str) -> str:
    path = urlparse(str(value or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _TOC_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book_id") or "").strip() if match else ""


def build_profile(profile_cls):
    """Authoritative parser profile for quanben-xiaoshuo.com.

    Current contract:
      /n/<slug>/                 book landing page
      /n/<slug>/xiaoshuo.html   complete catalogue
      /n/<slug>/<chapter>.html  one logical chapter

    A logical chapter is not paginated. The site's 下一章 link moves to another
    logical chapter and must never be followed by the continuation parser.
    """
    return profile_cls(
        name="quanben-xiaoshuo.com",
        domains=["quanben-xiaoshuo.com"],
        enabled=True,
        book_id_regex=r"quanben-xiaoshuo\.com/n/(?P<id>[^/?#]+)(?:/|$)",
        book_url_template="https://quanben-xiaoshuo.com/n/{id}/",
        toc_url_template="https://quanben-xiaoshuo.com/n/{id}/xiaoshuo.html",
        book_wait_css=["h1"],
        # The site module filters catalogue links by URL shape, so wrapper CSS is
        # deliberately not part of the correctness contract.
        toc_wait_css=["a[href$='.html']"],
        toc_link_css=["a[href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        # #articlebody is the long-lived reader container. Keep two conservative
        # compatibility fallbacks for mirrors/layout revisions.
        chapter_content_css=["#articlebody", ".articlebody", "#content", ".content"],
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
            "ins",
        ],
        min_text_len=80,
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
    """Extract only chapter URLs belonging to this exact slug.

    The catalogue page contains ordinary site/navigation links as well as chapter
    links. Relying on a broad CSS selector alone therefore causes false TOC rows.
    URL shape is the stable identity contract and also preserves prologues/extras
    whose visible title does not contain 第N章.
    """
    book_id_text = str(book_id or "").strip() or _book_id_from_url(base_url)
    if not book_id_text:
        return []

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
        if not _is_site_host(parsed.netloc):
            continue
        match = _CHAPTER_PATH_RE.match(parsed.path)
        if match is None or str(match.group("book_id") or "") != book_id_text:
            continue

        chapter_file = str(match.group("chapter_file") or "").strip().lower()
        if not chapter_file or chapter_file in _RESERVED_FILES:
            continue

        normalized_url = f"{parsed.scheme or 'https'}://{parsed.netloc}{parsed.path}"
        if normalized_url in seen_urls:
            continue
        seen_urls.add(normalized_url)
        found.append({"title": title, "url": normalized_url})
        if len(found) >= limit:
            break

    return found


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    """A 200 response is usable only when it contains an actual reader body."""
    raw = str(html_text or "")
    if not raw:
        return False
    try:
        soup = BeautifulSoup(raw, "lxml")
    except Exception:
        return False

    for selector in content_css or ["#articlebody"]:
        try:
            node = soup.select_one(str(selector))
        except Exception:
            node = None
        if node is None:
            continue
        text = " ".join(node.stripped_strings).strip()
        if len(text) >= 40:
            return True
    return False


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    """Cut reader navigation/footer if a broad compatibility container was used."""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        return ""

    lines = [line.strip() for line in value.splitlines()]
    out: list[str] = []
    trailing_markers = (
        "回目录",
        "回目錄",
        "上一章",
        "下一章",
        "© 2010-",
        "全本小说网",
        "全本小說網",
    )
    for line in lines:
        if out and any(line.startswith(marker) for marker in trailing_markers):
            break
        if line:
            out.append(line)
    return "\n".join(out).strip()
