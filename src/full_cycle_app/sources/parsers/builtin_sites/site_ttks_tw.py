from __future__ import annotations

import re
import unicodedata
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from full_cycle_app.sources.parsers.content import looks_like_verification as _generic_looks_like_verification

# ttks.tw is server rendered today. Keep browser fallbacks because the site may
# intermittently put CDN/WAF pages in front of otherwise ordinary GET pages.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 45
CHAPTER_PAGE_DELAY_RANGE = (0.35, 0.75)
CATALOG_VERIFICATION_TIMEOUT_SEC = 25

TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

_BOOK_PATH_RE = re.compile(
    r"^/novel/chapters/(?P<book_id>[A-Za-z0-9_-]+)(?:/index\.html)?/?$",
    flags=re.IGNORECASE,
)
_CHAPTER_PATH_RE = re.compile(
    r"^/novel/chapters/(?P<book_id>[A-Za-z0-9_-]+)/(?P<chapter_id>\d+)\.html/?$",
    flags=re.IGNORECASE,
)

_ALL_CHAPTERS_MARKERS = ("全部章節", "全部章节")

# Browser readiness must be stricter than extraction.  TTKS' Cloudflare shell
# can itself contain a generic ``.content`` node.  Treating any .content as
# chapter prose caused a false "Content appeared after verification" and the
# parser then extracted the challenge page instead of the novel.  The current
# TTKS reader contract stores prose in paragraphs below the reader container.
_BROWSER_CONTENT_SELECTORS = (
    ".content > p",
    ".content p",
    "#content > p",
    "#content p",
    "#chaptercontent > p",
    "#chaptercontent p",
    "#chapter-content > p",
    "#chapter-content p",
    ".chapter-content > p",
    ".chapter-content p",
    ".read-content > p",
    ".read-content p",
    ".readcontent > p",
    ".readcontent p",
    ".article-content > p",
    ".article-content p",
    ".articlebody > p",
    ".articlebody p",
)

_CONTENT_SELECTORS = (
    # Historical TTKS layout used the fourth .content block. Keep that highly
    # specific selector first for extraction, but never expose this broad list
    # to Cloudflare/browser readiness.
    "div.content:nth-of-type(4)",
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

_REMOVE_SELECTORS = (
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
    ".div_feedback",
    ".social_share_frame",
    ".ADVERTISEMENT",
    "ins.adsbygoogle",
    ".adsbygoogle",
    "[id*='ads']",
    "[class*='ads']",
    "[id*='google_ads']",
    "[class*='google_ads']",
    "[id*='ad_']",
    "[class*='ad_']",
)

_NAV_LABELS = {
    "首頁",
    "首页",
    "上一章",
    "下一章",
    "上一頁",
    "上一页",
    "下一頁",
    "下一页",
    "目錄",
    "目录",
    "章節列表",
    "章节列表",
    "返回目錄",
    "返回目录",
    "加入書籤",
    "加入书签",
}

_SITE_TAIL_PREFIXES = (
    "天天看小說",
    "天天看小说",
    "請收藏本站",
    "请收藏本站",
    "請記住本站",
    "请记住本站",
)


def _clean_host(value: str) -> str:
    return str(value or "").lower().split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    return _clean_host(value) == "ttks.tw"


def _book_id_from_url(value: str) -> str:
    path = urlparse(str(value or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book_id") or "").strip() if match else ""


def build_profile(profile_cls):
    """Authoritative parser profile for 天天看小說 (ttks.tw).

    Current public contract:
      /novel/chapters/<slug>/index.html   book metadata + latest + full TOC
      /novel/chapters/<slug>/<id>.html    one logical chapter

    Important: physical ``<id>.html`` is not the semantic chapter number. TTKS
    may insert unnumbered notices/bonus entries into the full catalogue. The TOC
    DOM order is therefore authoritative and must never be re-sorted by title.
    """
    return profile_cls(
        name="ttks.tw",
        domains=["ttks.tw"],
        enabled=True,
        book_id_regex=r"ttks\.tw/novel/chapters/(?P<id>[A-Za-z0-9_-]+)(?:/index\.html)?/?",
        book_url_template="https://ttks.tw/novel/chapters/{id}/index.html",
        toc_url_template="https://ttks.tw/novel/chapters/{id}/index.html",
        book_wait_css=["h1"],
        toc_wait_css=["a[href*='/novel/chapters/'][href$='.html']"],
        toc_link_css=["a[href*='/novel/chapters/'][href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        # Deliberately paragraph-specific: Cloudflare itself may render a
        # generic .content wrapper and must never satisfy chapter readiness.
        chapter_content_css=list(_BROWSER_CONTENT_SELECTORS),
        # TTKS chapter links point to the next logical chapter. Treating #linkNext
        # as physical pagination used to risk concatenating two chapters.
        chapter_next_css=[],
        chapter_remove_css=list(_REMOVE_SELECTORS),
        min_text_len=80,
        max_pages=1,
    )


def _semantic_chapter_number(title: str) -> int | None:
    # TTKS frequently omits the space after 章 (e.g. 第1章這張...). Keep this
    # parser local because TOC identity is the DOM position, not this number.
    match = re.match(r"^\s*第\s*(\d+)\s*章", str(title or ""))
    return int(match.group(1)) if match else None


def _canonical_chapter_row(anchor, *, base_url: str, book_id: str) -> dict | None:
    href = str(anchor.get("href") or "").strip()
    title = " ".join(anchor.stripped_strings).strip()
    if not href or not title:
        return None

    full_url = urljoin(base_url, href)
    parsed = urlparse(full_url)
    if not _is_site_host(parsed.netloc):
        return None
    match = _CHAPTER_PATH_RE.match(parsed.path)
    if match is None or str(match.group("book_id") or "") != book_id:
        return None

    # Drop query/fragment from identity; they are tracking/navigation noise.
    canonical = f"https://ttks.tw{parsed.path}"
    return {
        "title": title,
        "url": canonical,
        "num": _semantic_chapter_number(title),
    }


def _full_catalogue_heading(soup: BeautifulSoup):
    # Prefer real headings. Do not match a giant wrapper merely because its
    # descendant heading contains 全部章節; that would re-include the latest block.
    for node in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        text = " ".join(node.stripped_strings).strip()
        if any(marker in text for marker in _ALL_CHAPTERS_MARKERS):
            return node
    # Historical templates occasionally used a tiny standalone div/strong label.
    for node in soup.find_all(["div", "strong"]):
        text = " ".join(node.stripped_strings).strip()
        if len(text) <= 120 and any(marker in text for marker in _ALL_CHAPTERS_MARKERS):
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
    """Extract TTKS logical chapters in *source DOM order*.

    TTKS renders a reverse/recency block before ``全部章節``. The full catalogue
    can also contain unnumbered notices between numbered chapters. We therefore:
      1) prefer anchors following the explicit ``全部章節`` heading;
      2) never sort by semantic chapter number;
      3) fall back to the *last* DOM occurrence of each URL, because latest-block
         duplicates appear before the full catalogue.
    """
    book_id_text = str(book_id or "").strip() or _book_id_from_url(base_url)
    if not book_id_text:
        return []

    limit = max(1, int(max_items or 5000))
    soup = BeautifulSoup(str(html_text or ""), "lxml")

    def _collect(anchors) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for anchor in anchors:
            row = _canonical_chapter_row(anchor, base_url=base_url, book_id=book_id_text)
            if row is None:
                continue
            url = str(row["url"])
            if url in seen:
                continue
            seen.add(url)
            out.append(row)
            if len(out) >= limit:
                break
        return out

    heading = _full_catalogue_heading(soup)
    if heading is not None:
        rows = _collect(heading.find_all_next("a", href=True))
        if rows:
            return rows

    # Fallback for historical templates without an explicit full-TOC heading.
    # Keep the last occurrence so the newest-chapters block cannot win over the
    # later full catalogue. Sorting by those final DOM positions preserves bonus
    # and notice entries exactly where the publisher put them.
    last_by_url: dict[str, tuple[int, dict]] = {}
    position = 0
    for anchor in soup.find_all("a", href=True):
        row = _canonical_chapter_row(anchor, base_url=base_url, book_id=book_id_text)
        if row is None:
            continue
        last_by_url[str(row["url"])] = (position, row)
        position += 1

    ordered = [row for _pos, row in sorted(last_by_url.values(), key=lambda item: item[0])]
    return ordered[:limit]


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Use persisted logical TOC size instead of max visible chapter number."""
    result = dict(metadata or {})
    book_id = _book_id_from_url(page_url)
    rows = extract_toc_entries(html_text, base_url=page_url, book_id=book_id) if book_id else []
    if rows:
        result["chapter_count"] = len(rows)
    return result


def is_chapter_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    return _is_site_host(parsed.netloc) and _CHAPTER_PATH_RE.match(parsed.path) is not None


def _paragraph_reader_text(node) -> str:
    """Prefer TTKS paragraph text over wrapper-wide text.

    The public TTKS source rule is effectively ``.content -> p -> textNodes``.
    Paragraph extraction also avoids navigation/challenge wrapper text and keeps
    one logical source paragraph per line for downstream provenance.
    """
    if node is None:
        return ""
    try:
        paragraphs = list(node.select("p"))
    except Exception:
        paragraphs = []
    if not paragraphs:
        return ""

    lines: list[str] = []
    for paragraph in paragraphs:
        try:
            # TTKS advertisements can be nested in spans/anchors inside a prose p.
            # Keep visible text here; _clean_extracted_text removes known site
            # promotion lines conservatively afterwards.
            text = " ".join(paragraph.stripped_strings).strip()
        except Exception:
            text = ""
        if text:
            lines.append(text)
    return "\n".join(lines).strip()


def _strict_paragraph_reader_text(soup: BeautifulSoup) -> str:
    """Return the strongest paragraph-based reader candidate.

    This is the proof used around Cloudflare.  A challenge wrapper may be named
    ``content`` too, but it does not contain the chapter's paragraph stream.
    """
    candidates: list[tuple[int, int, str]] = []
    seen_nodes: set[int] = set()
    for rank, selector in enumerate(_CONTENT_SELECTORS):
        try:
            nodes = soup.select(selector)
        except Exception:
            continue
        for node in nodes:
            marker = id(node)
            if marker in seen_nodes:
                continue
            seen_nodes.add(marker)
            text = _paragraph_reader_text(node)
            if len(text) < 40:
                continue
            try:
                paragraph_count = len(node.select("p"))
            except Exception:
                paragraph_count = 0
            # Prefer more real paragraphs, then more text, then specific selectors.
            candidates.append((paragraph_count, len(text) * 100 - rank, text))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _reader_text_from_soup(soup: BeautifulSoup) -> str:
    strict = _strict_paragraph_reader_text(soup)
    if len(strict) >= 40:
        return strict
    node = _best_content_node(soup)
    if node is None:
        return _fallback_reader_text(soup)
    return _node_text(node)


def _reader_text_from_html(html_text: str) -> str:
    try:
        soup = BeautifulSoup(str(html_text or ""), "lxml")
    except Exception:
        return ""
    return _clean_extracted_text(_reader_text_from_soup(soup))


def _looks_like_reader_prose(text: str) -> bool:
    value = str(text or "").strip()
    if len(value) < 40:
        return False
    # TTKS is a Chinese-language reader.  Requiring a small amount of CJK prose
    # cleanly separates real chapters from Cloudflare's English verification
    # paragraphs even when both use the same `.content > p` structure.
    if len(re.findall(r"[\u3400-\u9fff]", value)) < 8:
        return False
    if _generic_looks_like_verification(value):
        return False
    return True


def _node_text(node) -> str:
    if node is None:
        return ""
    try:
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
    except Exception:
        return ""


def _candidate_score(node, *, rank: int) -> tuple[float, int]:
    text = _node_text(node)
    if len(text) < 40:
        return (-10**9, len(text))

    link_text_len = 0
    try:
        link_text_len = sum(len(" ".join(a.stripped_strings)) for a in node.select("a[href]"))
    except Exception:
        link_text_len = 0
    link_ratio = min(1.0, float(link_text_len) / max(1.0, float(len(text))))

    # Specific reader containers win modestly, while a very large prose body can
    # still beat a tiny stale wrapper. Link-heavy menus/catalogues are penalized.
    priority_bonus = max(0, len(_CONTENT_SELECTORS) - rank) * 60.0
    try:
        paragraph_count = len(node.select("p"))
    except Exception:
        paragraph_count = 0
    paragraph_bonus = min(2400.0, float(paragraph_count) * 80.0)
    score = min(float(len(text)), 12000.0) + priority_bonus + paragraph_bonus - (link_ratio * 9000.0)
    if any(marker in text for marker in _ALL_CHAPTERS_MARKERS):
        score -= 10000.0
    return (score, len(text))


def _best_content_node(soup: BeautifulSoup):
    candidates: list[tuple[float, int, object]] = []
    seen_nodes: set[int] = set()
    for rank, selector in enumerate(_CONTENT_SELECTORS):
        try:
            nodes = soup.select(selector)
        except Exception:
            continue
        for node in nodes:
            marker = id(node)
            if marker in seen_nodes:
                continue
            seen_nodes.add(marker)
            score, text_len = _candidate_score(node, rank=rank)
            if text_len < 40:
                continue
            candidates.append((score, text_len, node))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _fallback_reader_text(soup: BeautifulSoup) -> str:
    """Bounded fallback for a renamed reader wrapper.

    Start after h1 and accept the first substantial prose block. Never return the
    whole body, because the book index itself contains hundreds of chapter links
    and could otherwise look like a very convincing 'chapter'.
    """
    heading = soup.find("h1")
    if heading is None:
        return ""

    node = heading.find_next()
    seen = 0
    while node is not None and seen < 2500:
        seen += 1
        name = str(getattr(node, "name", "") or "").lower()
        if name in {"script", "style", "noscript", "header", "footer", "nav"}:
            node = node.find_next()
            continue
        if name in {"div", "section", "article", "main"}:
            text = _node_text(node)
            if len(text) >= 80 and not any(marker in text for marker in _ALL_CHAPTERS_MARKERS):
                return text
        node = node.find_next()
    return ""


def _strip_ttks_promotion(line: str) -> str:
    """Remove TTKS-injected ad text without deleting surrounding novel prose.

    TTKS can inject the promo as a standalone paragraph *or* append it to the
    end of a genuine prose paragraph.  Line-level dropping therefore loses
    source text.  Detect the site/domain + promotional wording, then cut only
    the promotional suffix.  NFKC normalization makes mathematical/fancy
    Unicode domains such as ``𝓽𝓽𝓴.𝓽𝔀`` comparable to ``ttk.tw``.
    """
    value = str(line or "").strip()
    if not value:
        return ""

    normalized = unicodedata.normalize("NFKC", value)
    compact = re.sub(r"\s+", "", normalized).lower()
    has_site_signal = (
        "天天看小說" in normalized
        or "天天看小说" in normalized
        or "ttks.tw" in compact
        or "ttk.tw" in compact
    )
    has_promo_wording = any(
        word in normalized
        for word in (
            "域名", "書庫", "书库", "本站", "收藏", "記住", "记住",
            "超順暢", "超顺畅", "任你讀", "任你读", "超靠譜", "超靠谱",
            "體驗棒", "体验棒", "超讚", "超赞", "本書首發", "本书首发",
            "無錯章節", "无错章节", "無亂序", "无乱序", "提供給你", "提供给你",
        )
    )
    if not (has_site_signal and has_promo_wording):
        return value

    # Prefer the earliest explicit promo-intro.  This preserves a real prose
    # prefix when TTKS appends the advertisement to the same <p>.
    intro_markers = (
        "〖寫到這裡", "〖写到这里", "寫到這裡", "写到这里",
        "〖記住本站域名", "〖记住本站域名", "記住本站域名", "记住本站域名",
        "本書首發", "本书首发", "天天看小說", "天天看小说",
    )
    starts = [value.find(marker) for marker in intro_markers if value.find(marker) >= 0]
    if not starts:
        # Domain-only variants are safest to drop only when the whole line is
        # evidently promotional; otherwise leave them untouched.
        return "" if len(value) <= 160 else value

    cut = min(starts)
    prefix = value[:cut].rstrip(" \t，,、；;：:")
    return prefix.strip()


def _clean_extracted_text(text: str, *, page_title: str = "") -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in value.split("\n")]
    cleaned: list[str] = []

    for line in lines:
        if not line:
            continue
        if page_title and line == page_title:
            continue
        if line in _NAV_LABELS:
            continue
        if any(line.startswith(prefix) for prefix in _SITE_TAIL_PREFIXES):
            continue
        line = _strip_ttks_promotion(line)
        if not line:
            continue
        if re.fullmatch(r"(?:上一章|上一頁|上一页|目錄|目录|下一頁|下一页|下一章)(?:\s+|[|·»›→-])*(?:上一章|上一頁|上一页|目錄|目录|下一頁|下一页|下一章)*", line):
            continue
        # Common reader footer, only when it clearly talks about the web site.
        if re.match(r"^溫馨提示[:：]", line) and any(word in line for word in ("本站", "網站", "网站", "閱讀", "阅读")):
            continue
        cleaned.append(line)

    return "\n".join(cleaned).strip()



def _looks_missing_page(html_text: str) -> bool:
    lowered = str(html_text or "").lower()
    if any(marker in lowered for marker in ("章节不存在", "章節不存在", "页面不存在", "頁面不存在", "not found")):
        return True
    return bool(re.search(r"<(?:title|h1|h2|div|p)[^>]*>\s*404\s*</(?:title|h1|h2|div|p)>", lowered))


def looks_like_verification(html_text: str, *, page_title: str = "", page_url: str = "") -> bool | None:
    """Do not let a Cloudflare `.content` wrapper masquerade as chapter prose."""
    raw = str(html_text or "")
    if is_chapter_url(page_url):
        try:
            soup = BeautifulSoup(raw, "lxml")
            strict = _clean_extracted_text(_strict_paragraph_reader_text(soup))
        except Exception:
            strict = ""
        # Real paragraph prose is stronger evidence than a benign residual CDN
        # marker somewhere in scripts.  A challenge-only .content has no such
        # paragraph stream and therefore cannot take this branch.
        if _looks_like_reader_prose(strict):
            return False
    if _generic_looks_like_verification(raw):
        return True
    title = str(page_title or "").lower()
    if "just a moment" in title or "cloudflare" in title:
        return True
    return None


def chapter_browser_readiness(page, *, page_url: str, html_text: str, content_css: list[str]) -> dict:
    """Require actual TTKS reader prose, not just existence of `.content`."""
    if not is_chapter_url(page_url):
        return {"ready": False, "settle_ms": 0, "poll_ms": 300}
    raw = str(html_text or "")
    if _looks_missing_page(raw):
        return {"ready": False, "settle_ms": 0, "poll_ms": 250}
    if looks_like_verification(raw, page_url=page_url) is True:
        return {"ready": False, "settle_ms": 0, "poll_ms": 500}
    ready = _looks_like_reader_prose(_reader_text_from_html(raw))
    return {"ready": ready, "settle_ms": 350 if ready else 0, "poll_ms": 250}


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    if not is_chapter_url(page_url):
        return False
    raw = str(html_text or "")
    if not raw or _looks_missing_page(raw):
        return False
    if looks_like_verification(raw, page_url=page_url) is True:
        return False
    try:
        soup = BeautifulSoup(raw, "lxml")
    except Exception:
        return False
    return _looks_like_reader_prose(_clean_extracted_text(_reader_text_from_soup(soup)))


def extract_chapter_page(
    html_text: str,
    *,
    title_hint: str,
    page_url: str,
    selectors: dict,
) -> dict | None:
    """Extract a TTKS reader page without relying on one historical CSS class."""
    if not is_chapter_url(page_url):
        return None

    soup = BeautifulSoup(str(html_text or ""), "lxml")
    page_title = ""
    heading = soup.find("h1")
    if heading is not None:
        page_title = " ".join(heading.stripped_strings).strip()

    text = _reader_text_from_soup(soup)
    text = _clean_extracted_text(text, page_title=page_title or str(title_hint or "").strip())
    return {
        "title": page_title,
        "text": text,
    }


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    return _clean_extracted_text(text, page_title=str(title or "").strip())
