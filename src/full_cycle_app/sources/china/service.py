from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import urlparse

try:
    from selectolax.parser import HTMLParser
except Exception:
    HTMLParser = None

from .continuous import parse_china_text_continuous
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime



@dataclass(slots=True)
class ParsedBook:
    exists: bool
    cn_title: str
    chapter_count: int
    domain: str
    book_url: str
    external_book_id: str
    status_text: str = ""
    tags: list[str] = field(default_factory=list)


def normalize_cn_title(raw: str) -> str:
    s = unescape(str(raw or "")).strip().lower()
    if not s:
        return ""

    s = s.replace("\u3000", " ")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`]", "", s)
    s = re.sub(r"(最新章节|全文阅读|无弹窗|txt下载|笔趣阁|顶点小说|免费阅读)$", "", s)
    return s.strip()


def extract_domain(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").strip().lower()
    except Exception:
        return ""


def extract_external_book_id(url: str) -> str:
    s = str(url or "").strip()

    # /book/90328.html
    m = re.search(r"/book/(\d+)\.html?", s, flags=re.IGNORECASE)
    if m:
        return m.group(1)

    # /book/90328/
    m = re.search(r"/book/(\d+)(?:/)?$", s, flags=re.IGNORECASE)
    if m:
        return m.group(1)

    # ?id=90328
    m = re.search(r"[?&]id=(\d+)", s, flags=re.IGNORECASE)
    if m:
        return m.group(1)

    # запасной вариант: последний числовой сегмент
    m = re.search(r"/(\d+)(?:/)?$", s)
    if m:
        return m.group(1)

    return ""


def page_looks_missing(html_text: str, url: str = "") -> bool:
    """Generic compatibility entry point backed by the site runtime policy."""
    return get_site_runtime(url).page_looks_missing(str(html_text or ""), page_url=str(url or ""))


def _extract_title_with_selectolax(html_text: str) -> str:
    if HTMLParser is None:
        return ""

    try:
        tree = HTMLParser(html_text)
    except Exception:
        return ""

    selectors = [
        "h1",
        ".book-title",
        ".info h1",
        ".title h1",
        "meta[property='og:novel:book_name']",
        "meta[property='og:title']",
        "title",
    ]

    for css in selectors:
        try:
            node = tree.css_first(css)
        except Exception:
            node = None
        if not node:
            continue

        if css.startswith("meta"):
            val = (node.attributes.get("content") or "").strip()
        else:
            val = (node.text() or "").strip()

        val = cleanup_title(val)
        if val:
            return val

    return ""


def _extract_title_with_regex(html_text: str) -> str:
    patterns = [
        r'<meta[^>]+property=["\']og:novel:book_name["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r"<h1[^>]*>(.*?)</h1>",
        r"<title[^>]*>(.*?)</title>",
    ]
    for pat in patterns:
        m = re.search(pat, html_text or "", flags=re.IGNORECASE | re.DOTALL)
        if m:
            return cleanup_title(m.group(1))
    return ""


def cleanup_title(raw: str) -> str:
    s = unescape(re.sub(r"<[^>]+>", "", str(raw or ""))).strip()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s*[-|_]\s*.*$", "", s)
    return s.strip()

def normalize_tag_text(raw: str) -> str:
    s = unescape(str(raw or "")).strip().lower()
    if not s:
        return ""
    s = s.replace("\u3000", " ")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`|/\\]+", "", s)
    return s.strip()


def extract_book_tags(html_text: str) -> list[str]:
    """Generic semantic-keyword fallback. Site-specific tag layouts use hooks."""
    if not html_text or HTMLParser is None:
        return []
    try:
        tree = HTMLParser(html_text)
    except Exception:
        return []
    node = tree.css_first("meta[name='keywords']")
    if not node:
        return []
    raw = str(node.attributes.get("content") or "").strip()
    if not raw:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for piece in re.split(r"[,，;；|]", raw):
        value = piece.strip()
        norm = normalize_tag_text(value)
        if value and norm and norm not in seen:
            seen.add(norm)
            found.append(value)
    return found


def extract_chapter_count(html_text: str) -> int:
    text = unescape(re.sub(r"<[^>]+>", " ", html_text or ""))
    text = re.sub(r"\s+", " ", text).strip()

    patterns = [
        r"共\s*(\d+)\s*章",
        r"最新章节.*?第\s*(\d+)\s*章",
        r"章节数[:：]?\s*(\d+)",
        r"(\d+)\s*章节数",
        r"chapter[s]?\s*[:：]?\s*(\d+)",
    ]
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                pass

    if HTMLParser is not None:
        try:
            tree = HTMLParser(html_text)
            nums: list[int] = []
            for node in tree.css("a"):
                tx = (node.text() or "").strip()
                m = re.search(r"第\s*(\d+)\s*章", tx)
                if m:
                    nums.append(int(m.group(1)))
            if nums:
                return max(nums)
        except Exception:
            pass

    return 0


def parse_book_page(*, url: str, html_text: str, final_url: str = "") -> ParsedBook:
    effective_url = (final_url or url or "").strip()
    domain = extract_domain(effective_url or url)
    site = get_site_runtime(effective_url or url)

    external_book_id = ""
    if site.profile is not None:
        external_book_id = site.profile.extract_book_id(effective_url or url)
    if not external_book_id:
        external_book_id = extract_external_book_id(effective_url or url)

    html_text = html_text or ""
    if not html_text.strip():
        return ParsedBook(
            exists=False,
            cn_title="",
            chapter_count=0,
            domain=domain,
            book_url=effective_url or url,
            external_book_id=external_book_id,
            status_text="empty",
            tags=[],
        )

    if site.looks_like_verification(html_text, page_url=effective_url or url):
        return ParsedBook(
            exists=False,
            cn_title="",
            chapter_count=0,
            domain=domain,
            book_url=effective_url or url,
            external_book_id=external_book_id,
            status_text="verification",
            tags=[],
        )

    if site.page_looks_missing(html_text, page_url=effective_url or url):
        return ParsedBook(
            exists=False,
            cn_title="",
            chapter_count=0,
            domain=domain,
            book_url=effective_url or url,
            external_book_id=external_book_id,
            status_text="missing",
            tags=[],
        )

    title = _extract_title_with_selectolax(html_text)
    if not title:
        title = _extract_title_with_regex(html_text)

    metadata = site.enrich_book_metadata(
        {
            "exists": bool(title),
            "title": title,
            "chapter_count": extract_chapter_count(html_text),
            "tags": extract_book_tags(html_text),
            "status_text": "ok" if title else "unknown",
        },
        html_text=html_text,
        page_url=effective_url or url,
    )

    final_title = str(metadata.get("title") or "").strip()
    exists = bool(metadata.get("exists", bool(final_title))) and bool(final_title)
    return ParsedBook(
        exists=exists,
        cn_title=final_title if exists else "",
        chapter_count=max(0, int(metadata.get("chapter_count") or 0)),
        domain=domain,
        book_url=effective_url or url,
        external_book_id=external_book_id,
        status_text=str(metadata.get("status_text") or ("ok" if exists else "unknown")),
        tags=[str(value).strip() for value in (metadata.get("tags") or []) if str(value).strip()],
    )
