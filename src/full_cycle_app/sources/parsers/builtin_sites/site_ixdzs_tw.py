from __future__ import annotations

import re
import time
from collections.abc import Callable
from urllib.parse import urljoin

from bs4 import BeautifulSoup

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)

# The book page exposes only a short "latest chapters" slice until the catalogue
# is expanded in the browser.  Mark the TOC as dynamic so an incomplete static
# response can never be accepted as an authoritative update snapshot.
DYNAMIC_TOC = True


def build_profile(profile_cls):
    """Return the authoritative parser profile for ixdzs.tw."""
    return profile_cls(
        name="ixdzs.tw",
        domains=["ixdzs.tw"],
        enabled=True,
        book_id_regex=r"ixdzs\.tw/read/(?P<id>\d+)/?",
        book_url_template="https://ixdzs.tw/read/{id}/",
        # The current public book page is also the browser TOC entry point.
        # A site-owned extractor below accepts only /read/<book>/pN.html links.
        toc_url_template="https://ixdzs.tw/read/{id}/",
        book_wait_css=[".booknav2", ".booknav2 h1", ".bookbox", ".mybox", "h1"],
        toc_wait_css=[
            "a[href*='/read/'][href*='/p'][href$='.html']",
            "a[href^='p'][href$='.html']",
            "#loadmore",
        ],
        toc_link_css=[
            "a[href*='/read/'][href*='/p'][href$='.html']",
            "a[href^='p'][href$='.html']",
        ],
        toc_expand_css=["a#loadmore", "#loadmore", "a.more-btn"],
        chapter_title_css=["h1.hide720", "h1", ".chapter-title", ".title"],
        # Current pages have historically used .page-content; <section> is a
        # compatibility fallback used by the closely related ixdzs layout.
        chapter_content_css=[".page-content", "section"],
        # /read/<book>/pN.html is one complete logical chapter on ixdzs.tw.
        # The visible "下一章" link points to p(N+1), i.e. the NEXT CHAPTER,
        # not a continuation page of the current chapter.  Generic pagination
        # must therefore be disabled or the collector will concatenate chapters.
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
            "ins.adsbygoogle",
            ".adsbygoogle",
            "[id*='ads']",
            "[class*='ads']",
            "[id*='google_ads']",
            "[class*='google_ads']",
            "[id*='ad_']",
            "[class*='ad_']",
        ],
        min_text_len=200,
        max_pages=1,
    )


_SERVICE_LINK_TITLES = {
    "立即阅读",
    "立即閱讀",
    "开始阅读",
    "開始閱讀",
    "继续阅读",
    "繼續閱讀",
    "返回目录",
    "返回目錄",
    "上一章",
    "下一章",
    "目录",
    "目錄",
}


def _looks_like_chapter_title(title: str) -> bool:
    clean = re.sub(r"\s+", " ", str(title or "")).strip()
    if not clean or clean in _SERVICE_LINK_TITLES:
        return False
    # URL is the primary authority, but service/navigation labels must not win
    # a dedupe slot for p1 before the real first-chapter title appears.
    return bool(re.search(r"[\w\u3400-\u9fff]", clean, flags=re.UNICODE))


def extract_ixdzs_toc_entries(entries: list[dict], book_id: str | int) -> list[dict]:
    """Keep only physical chapter URLs that belong to the requested ixdzs book."""
    target = str(book_id or "").strip()
    if not target.isdigit() or int(target) <= 0:
        return []
    pattern = re.compile(rf"/read/{re.escape(target)}/p(\d+)\.html(?:$|[?#])", flags=re.IGNORECASE)
    selected: list[tuple[int, dict]] = []
    seen_pages: set[int] = set()
    for entry in entries or []:
        url = str(entry.get("url") or entry.get("chapter_url") or "").strip()
        title = str(entry.get("title") or entry.get("chapter_title") or "").strip()
        if not _looks_like_chapter_title(title):
            continue
        match = pattern.search(url)
        if not match:
            continue
        page_no = int(match.group(1))
        if page_no <= 0 or page_no in seen_pages:
            continue
        seen_pages.add(page_no)
        selected.append((page_no, dict(entry)))
    selected.sort(key=lambda item: item[0])
    return [entry for _page_no, entry in selected]


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Parse TOC without ever accepting author/recommendation links as chapters."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    entries: list[dict] = []
    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        title = " ".join(anchor.stripped_strings).strip()
        if href and title:
            entries.append({"title": title, "url": urljoin(base_url, href)})
    return extract_ixdzs_toc_entries(entries, book_id)[: max(1, int(max_items or 5000))]


def parse_ixdzs_toc_html(html_text: str, *, base_url: str, book_id: str | int) -> list[dict]:
    """Compatibility/test facade for the site-owned TOC extractor."""
    return extract_toc_entries(html_text, base_url=base_url, book_id=book_id)


def expand_toc(
    page,
    *,
    book_id: str | int,
    expected_count: int = 0,
    profile=None,
    timeout_sec: int = 20,
    stop_cb: Callable[[], bool] | None = None,
    click_fn=None,
    log_fn: Callable[[str], None] | None = None,
) -> int:
    """Expand the current ixdzs latest-chapter slice into the full catalogue."""
    target = str(book_id or "").strip()
    if not target.isdigit() or int(target) <= 0:
        raise ValueError("Некорректный ixdzs book ID")

    log = log_fn or (lambda _text: None)
    stopped = stop_cb or (lambda: False)
    chapter_links = page.locator(
        f"a[href*='/read/{target}/p'][href$='.html'], a[href^='p'][href$='.html']"
    )
    before = int(chapter_links.count())
    expected = max(0, int(expected_count or 0))
    if expected and before >= expected:
        log(f"[CHINA_SCAN] ixdzs catalog already complete | chapters={before}")
        return before

    # Current UI label is traditional Chinese.  Keep simplified spelling for
    # mirrors/layout migrations and CSS fallbacks for older variants.
    toggle = page.get_by_text(re.compile(r"查看完整章(?:节|節)目(?:录|錄)"), exact=False).first
    if toggle.count() <= 0:
        toggle = page.locator("#loadmore, a#loadmore, a.more-btn").first
    if toggle.count() <= 0 and before <= 0:
        raise RuntimeError("ixdzs.tw: переключатель каталога и ссылки глав не найдены")

    if toggle.count() > 0 and (not expected or before < expected):
        log(f"[CHINA_SCAN] ixdzs expand catalog | before={before} | expected={expected or '?'}")
        if callable(click_fn):
            click_fn(page, toggle, "ixdzs full catalog")
        else:
            try:
                toggle.click(timeout=max(5, int(timeout_sec or 20)) * 1000)
            except Exception:
                toggle.click(timeout=max(5, int(timeout_sec or 20)) * 1000, force=True)

    deadline = time.monotonic() + max(5, int(timeout_sec or 20))
    last_count = before
    stable_since: float | None = None
    while time.monotonic() < deadline:
        if stopped():
            raise RuntimeError("aborted")
        try:
            page.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
        current = int(chapter_links.count())
        if expected and current >= expected:
            log(f"[CHINA_SCAN] ixdzs catalog ready | chapters={current}")
            return current
        if current != last_count:
            last_count = current
            stable_since = time.monotonic()
        elif current > 0 and stable_since is not None and time.monotonic() - stable_since >= 1.0:
            log(f"[CHINA_SCAN] ixdzs catalog settled | chapters={current}")
            break
        elif current > before and stable_since is None:
            stable_since = time.monotonic()

    current = int(chapter_links.count())
    if current <= 0:
        raise RuntimeError("ixdzs.tw: после раскрытия полного каталога ссылки глав не найдены")
    if expected and current < expected:
        raise RuntimeError(f"ixdzs.tw: неполное оглавление: собрано {current} из {expected} глав")
    log(f"[CHINA_SCAN] ixdzs catalog timeout after growth | chapters={current}")
    return current


expand_ixdzs_catalog = lambda page, *, book_id, expected_count=0, timeout_sec=20, stop_cb=None, log_fn=None: expand_toc(
    page,
    book_id=book_id,
    expected_count=expected_count,
    timeout_sec=timeout_sec,
    stop_cb=stop_cb,
    log_fn=log_fn,
)
