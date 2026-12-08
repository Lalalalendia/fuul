"""Collect Rulate bookmark counts on *every* already-opened main book page.

No navigation or HTTP request is performed here.  Unknown/malformed values never
replace an existing count.  The registered ProjectStore is held weakly so this
module cannot keep an old application database open at shutdown.
"""
from __future__ import annotations

import logging
import re
import weakref
from urllib.parse import urlsplit

from full_cycle_app.rulate.book_snapshot import (
    extract_rulate_bookmark_count_from_html,
    parse_rulate_bookmark_count,
)

_log = logging.getLogger(__name__)
_store_reference = None
_BOOK_PATH = re.compile(r"^/book/([1-9]\d*)/?$", re.ASCII)

# Read only the live book's detail table, never numbers from linked books,
# recommendations, author pages, paid chapters, or the stats page.
_BOOKMARK_TEXT_JS = r"""
() => {
    const normalize = value => (value || '').replace(/\s+/g, ' ').trim().toLowerCase()
        .replace(/ё/g, 'е').replace(/[:\s]+$/g, '');
    const excluded = 'aside, .recommendations, .recommendation, .related, .ads, .advertisement, .advertising, .row-books-swiper, .row-book';
    // Fast path for the 2026 Rulate HTML: the official statistics anchor is
    // already server-rendered inside the book sidebar's "В закладках" dd.
    const anchor = document.querySelector('#bookmark_stat');
    if (anchor && (!anchor.closest || !anchor.closest(excluded))) {
        const dd = anchor.closest && anchor.closest('dd');
        if (dd && normalize(dd.previousElementSibling && dd.previousElementSibling.textContent) === 'в закладках') {
            return (anchor.innerText || anchor.textContent || '').trim();
        }
    }
    // Alternate layouts: the whole book article shares a .row with its sidebar.
    // Do not stop after seeing the first unrelated dl.info (there are four).
    const bookRoot = document.querySelector('#Info') || document.querySelector('.book-info');
    const article = (bookRoot && bookRoot.closest && bookRoot.closest('article')) || document.querySelector('article');
    const column = article && article.closest && article.closest('section, .span8');
    const row = column && column.parentElement && column.parentElement.classList && column.parentElement.classList.contains('row') ? column.parentElement : null;
    const all = [...document.querySelectorAll('dl.info')];
    const safe = all.filter(dl => !dl.closest || !dl.closest(excluded));
    let selected = row ? safe.filter(dl => row.contains(dl)) : [];
    if (!selected.length && bookRoot) selected = safe.filter(dl => bookRoot.contains(dl));
    if (!selected.length) {
        for (const selector of ['main', 'article', '#content', '#main']) {
            const root = document.querySelector(selector);
            if (!root) continue;
            const nested = safe.filter(dl => root.contains(dl));
            if (nested.length) { selected = nested; break; }
        }
    }
    if (!selected.length && safe.length === 1 && document.querySelector('h1')) selected = safe;
    for (const info of selected) {
        for (const dt of info.querySelectorAll('dt')) {
            if (normalize(dt.innerText || dt.textContent) !== 'в закладках') continue;
            let dd = dt.nextElementSibling;
            while (dd && dd.tagName && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
            const direct = dd && dd.querySelector ? dd.querySelector('#bookmark_stat') : null;
            return dd ? ((direct && (direct.innerText || direct.textContent)) || dd.innerText || dd.textContent || '').trim() : null;
        }
    }
    return null;
}
"""


def main_rulate_book_id(url: str) -> int | None:
    """Only the canonical MAIN page, not /stat, /members, /edit or chapters."""
    try:
        parts = urlsplit(str(url or "").strip())
        if parts.scheme.lower() not in {"https", "http"}:
            return None
        if parts.hostname is None or parts.hostname.lower() not in {"tl.rulate.ru", "rulate.ru"}:
            return None
        if parts.username or parts.password:
            return None
        match = _BOOK_PATH.fullmatch(parts.path)
        return int(match.group(1)) if match else None
    except (ValueError, AttributeError):
        return None


def register_bookmark_store(store) -> None:
    """Bind the main-window store so unrelated worker navigations can update it."""
    global _store_reference
    _store_reference = weakref.ref(store) if store is not None else None


def unregister_bookmark_store(store=None) -> None:
    global _store_reference
    if _store_reference is not None and (store is None or _store_reference() is store):
        _store_reference = None


def bookmark_store():
    return _store_reference() if _store_reference is not None else None


def record_bookmark_value(book_id: int, count: int | None, *, store=None) -> bool:
    """Write an authoritative count by book ID if this book is in our database."""
    if count is None or int(book_id or 0) <= 0:
        return False
    target = store if store is not None else bookmark_store()
    if target is None:
        return False
    try:
        return bool(target.update_rulate_bookmark_by_site_id(int(book_id), int(count)))
    except Exception as exc:
        # Bookmark collection is strictly auxiliary: never break publishing or TOC.
        _log.debug("Skipping bookmark count save for book %s: %s", book_id, exc)
        return False


def record_bookmark_from_html(url: str, html: str, *, store=None) -> int | None:
    """Capture a count from an HTTP response that has already been downloaded."""
    book_id = main_rulate_book_id(url)
    if book_id is None:
        return None
    count = extract_rulate_bookmark_count_from_html(html)
    if count is not None:
        record_bookmark_value(book_id, count, store=store)
    return count


def record_bookmark_from_page(page, requested_url: str, *, store=None) -> int | None:
    """Capture from an already-navigated Playwright page with no extra request.

    Verify page.url so a redirect to a login or unrelated book cannot mutate
    another project's count. When the fast DOM lookup misses a recognized book,
    try the *same* page HTML for alternate Rulate layouts.
    """
    book_id = main_rulate_book_id(requested_url)
    if book_id is None:
        return None
    try:
        if main_rulate_book_id(page.url) != book_id:
            return None
        raw = page.evaluate(_BOOKMARK_TEXT_JS)
        count = parse_rulate_bookmark_count(raw)
        if count is None:
            count = extract_rulate_bookmark_count_from_html(page.content())
        if count is not None:
            record_bookmark_value(book_id, count, store=store)
        return count
    except Exception as exc:
        _log.debug("Could not capture bookmarks from Rulate book %s: %s", book_id, exc)
        return None
