from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.rulate.schedule import parse_rulate_schedule_text



_COVER_NORMALIZE_RE = re.compile(
    r"^(.*?/i/book/\d+/\d+/\d+)(-\d+)?(\.[A-Za-z0-9]+)(?:\?.*)?$",
    re.IGNORECASE,
)


def normalize_rulate_cover_url(url: str) -> str:
    """Normalize a trusted Rulate book-cover URL without accepting page ads.

    Older cover sync normalized canonical /i/book/... images to the 220x220
    variant when the page returned the unsuffixed original.  Keep that behavior
    so advertising does not store tiny/temporary image URLs.
    """
    value = str(url or "").strip()
    if not value:
        return ""
    if value.startswith("//"):
        value = "https:" + value
    elif value.startswith("/"):
        value = urljoin(BASE_URL + "/", value)
    match = _COVER_NORMALIZE_RE.match(value)
    if not match:
        return value
    base, suffix, ext = match.groups()
    return f"{base}{suffix}{ext}" if suffix else f"{base}-220220{ext}"


def rulate_cover_identity(url: str) -> str:
    """Return a size-independent identity for one Rulate cover image.

    Rulate can expose the same physical cover as ``.../123.jpg`` and
    ``.../123-220220.jpg`` (or another generated size).  Advertising must
    treat those URLs as the same image, otherwise a stale cover attached to
    two projects can slip through the duplicate guard merely because the
    size suffix differs.
    """
    value = normalize_rulate_cover_url(url)
    if not value:
        return ""
    parts = urlsplit(value)
    path = re.sub(r"-\d+(?=\.[A-Za-z0-9]+$)", "", parts.path, flags=re.IGNORECASE)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", "")).casefold()


def extract_rulate_cover_from_html(page_html: str) -> tuple[bool, str]:
    """Extract only the real book cover from a public Rulate book page.

    Returns ``(page_detected, cover_url)``.  ``page_detected=True`` with an
    empty cover is meaningful: the book page loaded successfully but has no
    cover, so a stale cached cover may safely be cleared.  Advertising cards
    and recommendation images are intentionally never used as fallbacks.
    """
    text = str(page_html or "")
    if not text.strip():
        return False, ""
    try:
        soup = BeautifulSoup(text, "lxml")
    except Exception:
        soup = BeautifulSoup(text, "html.parser")
    # Current Rulate layout (2026) keeps the actual book cover under
    # ``#Info .images .slick``.  Older pages used ``.book-img``.
    # Keep both layouts, but never fall back to a generic /i/book/ image
    # outside the book-info area: recommendation/ad cards use the same path.
    cover_root = soup.select_one("#Info .images") or soup.select_one(".book-img")
    h1 = soup.find("h1")
    info = soup.select_one("dl.info")
    detected = cover_root is not None or (h1 is not None and info is not None)
    if not detected:
        return False, ""
    if cover_root is None:
        return True, ""

    img = (
        cover_root.select_one('img[src*="/i/book/"]')
        or cover_root.select_one('img[data-src*="/i/book/"]')
        or cover_root.select_one('img[data-original*="/i/book/"]')
        or cover_root.find("img")
    )
    if img is None:
        return True, ""
    raw = ""
    for attr in ("src", "data-src", "data-original"):
        candidate = str(img.get(attr) or "").strip()
        if candidate and "/i/book/" in candidate:
            raw = candidate
            break
    if not raw:
        srcset = str(img.get("srcset") or "").strip()
        if srcset:
            candidate = srcset.split(",", 1)[0].strip().split(" ", 1)[0].strip()
            if "/i/book/" in candidate:
                raw = candidate
    return True, normalize_rulate_cover_url(raw)


_BOOKMARK_COUNT_RE = re.compile(r"^\s*(\d[\d\s\u00a0\u202f.,]*?)(?=\s*(?:чел|пользоват|\(|$))", re.I)


def parse_rulate_bookmark_count(value: str) -> int | None:
    """The first number in '6 чел. (в избранном - 0)' counts bookmarks, not favorites."""
    match = _BOOKMARK_COUNT_RE.search(str(value or ""))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits else None


def _book_detail_tables(soup: BeautifulSoup):
    """Find the current book's detail tables (often *four* sidebar tables).

    Live Rulate's 2026 layout puts ``#Info`` inside ``section.span8`` and
    ``dl.info`` inside the adjacent ``div.span4.sr``, in the same top-level
    ``div.row``. Previous code searched only ``#Info`` or a single ``dl.info``
    and therefore missed all actual bookmark counts in this layout.
    """
    tables = soup.select("dl.info")

    def eligible(table) -> bool:
        for node in (table, *table.parents):
            cls = " ".join(node.get("class", [])) if hasattr(node, "get") else ""
            if re.search(
                r"(?:recommend|advertis|\bads\b|related|promo|row-books-swiper|row-book)",
                cls, re.I,
            ):
                return False
        return True

    safe = [table for table in tables if eligible(table)]
    if not safe:
        return []

    # The real book article and its sibling sidebar share an immediate .row.
    # Inspect the entire row, not just the article / #Info descendants.
    book_root = soup.select_one("#Info") or soup.select_one(".book-info")
    article = book_root.find_parent("article") if book_root is not None else None
    if article is None:
        article = soup.select_one('article[itemtype*="Product"]') or soup.select_one("article")
    if article is not None:
        section = article.find_parent("section")
        if section is not None:
            row = section.find_parent("div", class_="row")
            if row is not None:
                nested = [table for table in safe if row in table.parents]
                if nested:
                    return nested

    # Older templates place their detail list inside the book info itself.
    for selector in ("#Info", ".book-info", "main", "article", "#content", "#main"):
        root = soup.select_one(selector)
        if root is not None:
            nested = [table for table in safe if root in table.parents]
            if nested:
                return nested
    # Last resort for minimal or old layouts: avoid guessing between different
    # disjoint groups (which may include recommendations).
    if len(safe) == 1 and soup.find("h1"):
        return safe
    return []


def extract_rulate_bookmark_count_from_html(page_html: str | BeautifulSoup) -> int | None:
    """Read the real ``В закладках`` value, not the favorites counter."""
    if not isinstance(page_html, BeautifulSoup) and not str(page_html or "").strip():
        return None
    soup = page_html if isinstance(page_html, BeautifulSoup) else BeautifulSoup(page_html, "html.parser")
    for table in _book_detail_tables(soup):
        for dt in table.select("dt"):
            label = re.sub(r"\s+", " ", dt.get_text(" ", strip=True)).strip(" :\u00a0").casefold().replace("ё", "е")
            if label != "в закладках":
                continue
            dd = dt.find_next_sibling("dd")
            if dd is None:
                continue
            # Current Rulate exposes the exact value in this link. The full dd
            # may also contain an AJAX script with unrelated numbers.
            anchor = dd.select_one("#bookmark_stat")
            count = parse_rulate_bookmark_count(
                anchor.get_text(" ", strip=True) if anchor else dd.get_text(" ", strip=True)
            )
            if count is not None:
                return count
    return None


def parse_rulate_chapter_number(title: str) -> int | None:
    """Extract an ordinary chapter number without inventing one for special rows."""
    match = re.match(r"^\s*глава\s+(\d+)\b", str(title or ""), flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def rulate_lifecycle_from_site_status(value: str) -> str | None:
    """Map Rulate's visible translation state to the local project lifecycle."""
    text = re.sub(r"\s+", " ", str(value or "")).strip().lower().replace("ё", "е")
    if not text:
        return None
    active_markers = ("в работе", "в процессе", "активен", "активна", "активный")
    completed_markers = ("завершен", "завершена", "завершено", "закончен", "закончена")
    archive_markers = ("брошен", "брошена", "заброшен", "заброшена")
    if any(marker in text for marker in active_markers):
        return "active"
    if any(marker in text for marker in completed_markers):
        return "completed"
    if any(marker in text for marker in archive_markers):
        return "archive"
    return None


def collect_rulate_book_page_snapshot(page) -> dict:
    """Collect reusable book-page data: visible state, trusted cover and chapter rows."""
    data = dict(page.evaluate(r"""
        () => {
            let siteStatus = '';
            let statusLabelFound = false;
            let bookmarkCount = null;
            // Most 2026 Rulate pages put the detail lists in four separate
            // dl.info tables in a sibling .span4.sr, OUTSIDE article / #Info.
            const excluded = 'aside, .recommendations, .recommendation, .related, .ads, .advertisement, .advertising, .row-books-swiper, .row-book';
            const bookRoot = document.querySelector('#Info') || document.querySelector('.book-info');
            const article = (bookRoot && typeof bookRoot.closest === 'function' && bookRoot.closest('article')) || document.querySelector('article');
            const column = article && typeof article.closest === 'function' ? article.closest('section, .span8') : null;
            const row = column && column.parentElement && column.parentElement.classList && column.parentElement.classList.contains('row') ? column.parentElement : null;
            const infos = [];
            const addInfos = root => {
                if (!root) return;
                const found = root.querySelectorAll ? Array.from(root.querySelectorAll('dl.info')) :
                    (root.querySelector ? [root.querySelector('dl.info')].filter(Boolean) : []);
                for (const info of found) {
                    if (!info || (typeof info.closest === 'function' && info.closest(excluded))) continue;
                    if (!infos.includes(info)) infos.push(info);
                }
            };
            addInfos(row);
            if (!infos.length) addInfos(bookRoot);
            if (!infos.length) {
                for (const selector of ['main', 'article', '#content', '#main']) {
                    addInfos(document.querySelector(selector));
                    if (infos.length) break;
                }
            }
            if (!infos.length && document.querySelector('h1')) {
                const others = [...document.querySelectorAll('dl.info')].filter(
                    node => typeof node.closest !== 'function' || !node.closest(excluded)
                );
                if (others.length === 1) infos.push(others[0]);
            }
            for (const info of infos) {
                for (const dt of info.querySelectorAll('dt')) {
                    const label = (dt.innerText || dt.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase().replace(/[\s:]+$/g, '').replace(/ё/g, 'е');
                    if (label === 'в закладках') {
                        let dd = dt.nextElementSibling;
                        while (dd && dd.tagName && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
                        if (dd) {
                            const link = dd.querySelector ? dd.querySelector('#bookmark_stat') : null;
                            const text = ((link && (link.innerText || link.textContent)) || dd.innerText || dd.textContent || '').replace(/\u00a0|\u202f/g, ' ').trim();
                            const match = text.match(/^(\d[\d\s.,]*?)(?=\s*(?:чел|пользоват|\(|$))/i);
                            if (match) {
                                const digits = match[1].replace(/\D/g, '');
                                if (digits) bookmarkCount = Number(digits);
                            }
                        }
                    }
                    if (!label.startsWith('состояние перевода')) continue;
                    statusLabelFound = true;
                    let dd = dt.nextElementSibling;
                    while (dd && dd.tagName && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
                    if (dd) siteStatus = (dd.innerText || dd.textContent || '').replace(/\s+/g, ' ').trim();
                    // Other rows (including bookmarks) may follow the status row.
                }
            }
            // Current Rulate layout keeps the real book cover in:
            //   #Info .images .slick ... <img src="/i/book/...">
            // Older pages used .book-img.  Restrict the lookup to those book-info
            // containers so recommendation/ad cards can never be mistaken for the cover.
            const coverRoot = document.querySelector('#Info .images') || document.querySelector('.book-img');
            let img = null;
            if (coverRoot) {
                img = coverRoot.querySelector('img[src*="/i/book/"]') ||
                    coverRoot.querySelector('img[data-src*="/i/book/"]') ||
                    coverRoot.querySelector('img[data-original*="/i/book/"]') ||
                    coverRoot.querySelector('img');
            }
            let coverUrl = '';
            if (img) {
                const candidates = [
                    img.currentSrc,
                    img.getAttribute('src'),
                    img.getAttribute('data-src'),
                    img.getAttribute('data-original'),
                ];
                const raw = (candidates.find(value => (value || '').includes('/i/book/')) || '').trim();
                if (raw) {
                    try { coverUrl = new URL(raw, location.origin).href; } catch (_) { coverUrl = raw; }
                }
            }
            const items = [];
            for (const tr of document.querySelectorAll('tr.chapter_row')) {
                const titleCell = tr.querySelector('td.t');
                const a = titleCell ? titleCell.querySelector('a[href]') : null;
                if (!a) continue;
                let href = (a.getAttribute('href') || '').trim();
                for (const suffix of ['/ready_new', '/ready', '/read']) {
                    if (href.endsWith(suffix)) href = href.slice(0, -suffix.length);
                }
                let paid = false;
                for (const td of tr.querySelectorAll('td')) {
                    const txt = (td.innerText || td.textContent || '').replace(/\s+/g, ' ').trim();
                    if (/^\d+\s*\(\d+\)$/.test(txt)) { paid = true; break; }
                }
                const titleText = (titleCell.innerText || titleCell.textContent || '').replace(/\s+/g, ' ').trim();
                const rowText = (tr.innerText || tr.textContent || '').replace(/\s+/g, ' ').trim();
                const delayed = !!titleCell.querySelector('i.icon-time, .icon-time') ||
                    /\b\d{1,2}\s+[А-Яа-яA-Za-z]{3,}\s+в\s+\d{1,2}(?::\d{2})?\s*ч?\b/.test(titleText);
                items.push({
                    dataId: (tr.getAttribute('data-id') || '').trim(),
                    rowId: (tr.getAttribute('id') || '').trim(),
                    title: (a.textContent || '').trim(),
                    href,
                    isPaid: paid,
                    isDelayed: delayed,
                    scheduleText: delayed ? rowText : '',
                    chapterStatus: '3',
                });
            }
            const bookDetected = statusLabelFound || bookmarkCount !== null || !!document.querySelector('#Info .images') || !!document.querySelector('.book-img') || items.length > 0;
            return {siteStatus, coverUrl, bookmarkCount, items, bookDetected};
        }
    """) or {})
    data["coverUrl"] = normalize_rulate_cover_url(str(data.get("coverUrl") or ""))
    # The same HTML is already needed for taxonomy.  Reuse it as a fallback
    # when the fast JS lookup missed a differently nested details table.
    from full_cycle_app.rulate.book_rescue import extract_book_taxonomy
    try:
        html = page.content()
        data.update(extract_book_taxonomy(html))
        if data.get("bookmarkCount") is None:
            data["bookmarkCount"] = extract_rulate_bookmark_count_from_html(html)
            if data["bookmarkCount"] is not None:
                data["bookDetected"] = True
    except Exception:
        data.update({"genres": None, "tags": None})
    return data


def normalize_rulate_book_snapshot(snapshot: dict) -> tuple[list[dict], str, str, str | None]:
    """Convert raw browser snapshot to durable ProjectStore rows and lifecycle metadata."""
    data = dict(snapshot or {})
    chapters: list[dict] = []
    for order_index, item in enumerate(data.get("items") or [], start=1):
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("dataId") or item.get("rowId") or "")
        match = re.search(r"(\d+)", raw_id)
        if not match:
            continue
        href = str(item.get("href") or "").strip()
        if not href:
            continue
        url = href if href.startswith("http://") or href.startswith("https://") else BASE_URL + "/" + href.lstrip("/")
        title = str(item.get("title") or "").strip()
        is_delayed = bool(item.get("isDelayed"))
        schedule_text = str(item.get("scheduleText") or "").strip() if is_delayed else ""
        chapters.append({
            "toc_order": order_index,
            "rulate_chapter_id": int(match.group(1)),
            "chapter_number": parse_rulate_chapter_number(title),
            "chapter_title": title,
            "chapter_url": url,
            "is_paid": bool(item.get("isPaid")),
            "is_delayed": is_delayed,
            "scheduled_at": parse_rulate_schedule_text(schedule_text) if is_delayed else "",
            "scheduled_text": schedule_text,
            "chapter_status": str(item.get("chapterStatus") or "3"),
        })
    site_status = re.sub(r"\s+", " ", str(data.get("siteStatus") or "")).strip()
    cover_url = normalize_rulate_cover_url(str(data.get("coverUrl") or ""))
    return chapters, cover_url, site_status, rulate_lifecycle_from_site_status(site_status)
