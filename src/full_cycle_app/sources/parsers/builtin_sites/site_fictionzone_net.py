from __future__ import annotations

"""FictionZone parser policy.

Navigation always takes place in a visible, user-controlled Chrome session. The
reader may need to complete a human verification and sign in. Never use HTTP
or a browser-context fetch as a substitute for that interaction.

Nuxt's SSR catalogue is serialized as an indexed array. Reading that array is
only an HTML *parsing* technique, not a way to fetch pages without Chrome.
"""

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

CATALOG_TRANSPORT_ORDER = ("BROWSER_NAV",)
CHAPTER_TRANSPORT_ORDER = ("BROWSER_NAV",)
CHAPTER_HTTP_TIMEOUT_SEC = 20  # Policy contract; HTTP is never selected.
CATALOG_VERIFICATION_TIMEOUT_SEC = 180
CHAPTER_VERIFICATION_POLICY = "wait"
CHAPTER_VERIFICATION_TIMEOUT_SEC = 180
CHAPTER_BROWSER_TIMEOUT_SEC = 180
CHAPTER_PAGE_DELAY_RANGE = (1.5, 2.5)

_BOOK_RE = re.compile(r"^/novel/(?P<slug>[a-z0-9-]+)(?:/(?P<chapter>\d+))?/?$", re.I)
_NUMBER_RE = re.compile(r"^\s*Chapter\s*(\d+)\b", re.I)
_TRUNCATED_SELECTORS = (
    ".content-truncated-overlay .login-prompt",
    ".content-truncated-overlay",
)


def build_profile(profile_cls):
    return profile_cls(
        name="fictionzone.net",
        domains=["fictionzone.net"],
        enabled=True,
        book_id_regex=r"fictionzone\.net/novel/(?P<id>[A-Za-z0-9-]+)(?:/\d+)?/?(?:[?#]|$)",
        book_url_template="https://fictionzone.net/novel/{id}",
        toc_url_template="https://fictionzone.net/novel/{id}",
        book_wait_css=[".novel-title", ".chapter-list .chapter-count"],
        toc_wait_css=[".chapter-list .chapter-count", "#__NUXT_DATA__"],
        # Nuxt stores chapter IDs in __NUXT_DATA__, not in <a href> tags.
        toc_link_css=[".chapter-list a[href]", "a.latest-chapter-title[href]"],
        toc_expand_css=[],
        chapter_title_css=[".chapter-article-title"],
        chapter_content_css=[".chapter-article .chapter-text"],
        chapter_next_css=[],
        chapter_remove_css=["script", "style", "noscript", ".content-truncated-overlay"],
        min_text_len=200,
        max_pages=1,
    )


def _slug(url: str) -> str:
    parsed = urlparse(str(url or ""))
    if parsed.netloc.lower().removeprefix("www.") != "fictionzone.net":
        return ""
    match = _BOOK_RE.fullmatch(parsed.path)
    return str(match.group("slug")).lower() if match else ""


def _resolve(payload: list, ref):
    # False is also an int in Python. Treat only actual integer indices as
    # devalue references, and -1 as Nuxt's null sentinel.
    if type(ref) is not int or ref < 0 or ref >= len(payload):
        return None
    return payload[ref]


def _nuxt_chapters(soup: BeautifulSoup, slug: str) -> list[dict]:
    node = soup.select_one("script#__NUXT_DATA__[type='application/json']")
    if node is None or not slug:
        return []
    try:
        payload = json.loads(node.string or node.get_text() or "")
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []

    chapter_refs = None
    # Find the named catalogue cache. Do not assume fixed array indices: Nuxt
    # reuses references, and the offsets change for every novel/page revision.
    expected = "novel-chapters-" + slug
    for item in payload:
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if not isinstance(key, str) or expected not in key:
                continue
            wrapper = _resolve(payload, value)
            if not isinstance(wrapper, dict):
                continue
            listing = _resolve(payload, wrapper.get("list"))
            if not isinstance(listing, dict):
                continue
            chapter_refs = _resolve(payload, listing.get("chapters"))
            if isinstance(chapter_refs, list):
                break
        if isinstance(chapter_refs, list):
            break

    if not isinstance(chapter_refs, list):
        return []
    result: list[dict] = []
    for ref in chapter_refs:
        row = _resolve(payload, ref)
        if not isinstance(row, dict):
            continue
        chapter_id = _resolve(payload, row.get("chapter_id"))
        title = _resolve(payload, row.get("title"))
        chapter_number = _resolve(payload, row.get("chapter_number"))
        status = _resolve(payload, row.get("status"))
        # The catalogue may contain coming-soon or restricted entries. Keep
        # their metadata in the TOC; a later chapter read must still prove that
        # the user can see the complete text.
        chapter_id = str(chapter_id or "").strip()
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if not chapter_id.isascii() or not chapter_id.isdigit() or not title:
            continue
        match = _NUMBER_RE.match(title)
        number = int(match.group(1)) if match else None
        if number is None and type(chapter_number) is int and chapter_number > 0:
            number = chapter_number
        result.append({
            "chapter_id": chapter_id,
            "title": title,
            "num": number,
            "status": str(status or ""),
        })
    return result


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    slug = _slug(base_url)
    if not slug or (str(book_id or "").lower() not in ("", slug)):
        return []
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    chapters = _nuxt_chapters(soup, slug)
    seen: set[str] = set()
    result: list[dict] = []
    limit = max(1, int(max_items or 5000))
    for item in chapters:
        chapter_id = item["chapter_id"]
        if chapter_id in seen:
            continue
        seen.add(chapter_id)
        result.append({
            "title": item["title"],
            "url": f"https://fictionzone.net/novel/{slug}/{chapter_id}",
            "num": item["num"],
        })
        if len(result) >= limit:
            break
    return result


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title_node = soup.select_one("h1.novel-title")
    title = title_node.get_text(" ", strip=True) if title_node else ""
    if not title:
        og = soup.select_one("meta[property='og:title'][content]")
        title = str(og.get("content") or "").strip() if og is not None else ""
    slug = _slug(page_url)
    chapters = _nuxt_chapters(soup, slug)
    result = dict(metadata)
    if title:
        result.update({"exists": True, "title": title, "status_text": "ok"})
    if chapters:
        result["chapter_count"] = len({item["chapter_id"] for item in chapters})
    return result


def looks_like_verification(html_text: str, *, page_title: str = "", page_url: str = "") -> bool | None:
    """Do not mistake FictionZone's static Cloudflare-related JS/CSS for a challenge."""
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    title = str(page_title or (soup.title.get_text(" ", strip=True) if soup.title else "")).lower()
    if "just a moment" in title or "verify you are human" in title:
        return True
    if soup.select_one(".chapter-list .chapter-count, .novel-hero h1.novel-title"):
        return False
    if soup.select_one(".chapter-article .chapter-text"):
        # A sign-in prompt is *not* a human-verification page; handle it as a
        # separate access blocker so that a truncated chapter is never saved.
        return False
    return None


def browser_readiness(page, *, page_url: str, html_text: str, wait_css: list[str]):
    if _slug(page_url) and not _BOOK_RE.fullmatch(urlparse(page_url).path.rstrip("/")):
        return {"ready": False, "poll_ms": 500}
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    ready = bool(
        soup.select_one("h1.novel-title")
        and _nuxt_chapters(soup, _slug(page_url))
    )
    return {"ready": ready, "poll_ms": 500, "settle_ms": 150}


def _requires_login(soup: BeautifulSoup) -> bool:
    return any(soup.select_one(selector) is not None for selector in _TRUNCATED_SELECTORS)


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    return bool(
        not _requires_login(soup)
        and soup.select_one(".chapter-article-title")
        and soup.select_one(".chapter-article .chapter-text p")
    )


def chapter_browser_readiness(page, *, page_url: str, html_text: str, content_css: list[str]):
    return {
        "ready": chapter_html_usable(html_text, page_url=page_url, content_css=content_css),
        "poll_ms": 500,
        "settle_ms": 150,
    }


def extract_chapter_page(html_text: str, *, title_hint: str, page_url: str, selectors: dict) -> dict:
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    if _requires_login(soup):
        raise ValueError("FictionZone: для полной главы требуется вход в аккаунт; отрывок не сохранён")
    title_node = soup.select_one(".chapter-article-title")
    container = soup.select_one(".chapter-article .chapter-text")
    if title_node is None or container is None:
        raise ValueError("FictionZone: страница главы не загружена полностью")

    paragraphs: list[str] = []
    for paragraph in container.select("p"):
        for br in paragraph.select("br"):
            br.replace_with("\n")
        value = paragraph.get_text("", strip=False).replace("\xa0", " ")
        value = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in value.split("\n"))
        value = value.strip()
        if value:
            paragraphs.append(value)
    if not paragraphs:
        raise ValueError("FictionZone: пустой текст главы (возможна проверка доступа)")
    return {"title": title_node.get_text(" ", strip=True), "text": "\n\n".join(paragraphs)}
