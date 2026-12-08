from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup


# ffxs8 is a server-rendered ebook mirror. Its public TOC uses technical
# ``第N节`` slices, not logical novel chapters. A logical chapter can start in
# the middle of one slice and continue into the next one, so the site module
# reconstructs chapters from the internal ``001章 ...`` / ``第1章 ...`` markers.
CATALOG_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 30
CHAPTER_PAGE_DELAY_RANGE = (0.15, 0.35)
CATALOG_VERIFICATION_TIMEOUT_SEC = 20

# The normal ffxs8 HTML currently contains CDN/Cloudflare-related strings in
# page chrome/scripts.  Those strings are not evidence that the rendered page
# is a challenge.  Keep the detector site-owned and intentionally strict.
_STRONG_VERIFICATION_MARKERS = (
    "just a moment",
    "checking your browser",
    "verify you are human",
    "cf-browser-verification",
    "cf-challenge",
    "cf-turnstile",
    "/cdn-cgi/challenge-platform",
    "challenges.cloudflare.com",
    "captcha",
    "安全验证",
    "安全驗證",
    "人机验证",
    "人機驗證",
)

TOC_CAN_SUPPLY_METADATA = True
ALLOW_SAVED_PROBE_METADATA = True
ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC = True

# Enough headroom for unusually long logical chapters split into many physical
# ebook slices. Normal ffxs8 books use one or two slices per logical chapter.
_LOGICAL_MAX_PHYSICAL_PAGES = 64
_LOGICAL_QUERY_CHAPTER = "fc_chapter"
_LOGICAL_QUERY_END = "fc_end"

# Browser-mode TOC reconstruction must not navigate one Chrome tab through
# hundreds of technical ebook slices. Chromium keeps navigation/history/cache
# state around long enough for 700-900 sequential page.goto() calls to become
# a real renderer-memory problem. Keep the verified book page mounted and read
# slice HTML with same-origin window.fetch in bounded batches instead.
_BROWSER_SCAN_BATCH_SIZE = 20
_BROWSER_SCAN_CONCURRENCY = 3
_BROWSER_FETCH_TIMEOUT_SEC = 15

_BROWSER_BATCH_FETCH_JS = r"""
async ({urls, concurrency, timeoutMs}) => {
    const results = new Array(urls.length);
    let cursor = 0;

    async function fetchOne(index) {
        const url = urls[index];
        const targetUrl = new URL(url, window.location.origin).href;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const response = await fetch(targetUrl, {
                credentials: 'include',
                cache: 'no-store',
                redirect: 'follow',
                signal: controller.signal,
            });
            const text = await response.text();
            results[index] = {
                requestedUrl: url,
                url: response.url || targetUrl,
                status: response.status || 0,
                ok: !!response.ok,
                text,
                error: '',
            };
        } catch (error) {
            results[index] = {
                requestedUrl: url,
                url: targetUrl,
                status: 0,
                ok: false,
                text: '',
                error: String(error && (error.message || error) || 'fetch failed'),
            };
        } finally {
            clearTimeout(timer);
        }
    }

    async function worker() {
        while (true) {
            const index = cursor++;
            if (index >= urls.length) return;
            await fetchOne(index);
        }
    }

    const workerCount = Math.max(1, Math.min(Number(concurrency) || 1, urls.length));
    await Promise.all(Array.from({length: workerCount}, () => worker()));
    if (globalThis.performance && typeof performance.clearResourceTimings === 'function') {
        performance.clearResourceTimings();
    }
    return results;
}
"""

_BOOK_PATH_RE = re.compile(r"^/trxs/(?P<book_id>\d+)\.html/?$", flags=re.IGNORECASE)
_CHAPTER_PATH_RE = re.compile(
    r"^/trxs/(?P<book_id>\d+)/(?P<section_id>\d+)\.html/?$",
    flags=re.IGNORECASE,
)
_BOOK_RANGE_RE = re.compile(r"[（(]\s*1\s*[-~—–至到]\s*(\d{1,6})\s*[）)]")
_LOGICAL_HEADING_RE = re.compile(
    r"^\s*(?:第\s*)?0*([0-9０-９]{1,6})\s*章(?:\s*[：:、.．\-—]?\s*)(.*?)\s*$"
)


def _clean_host(value: str) -> str:
    return str(value or "").lower().split(":", 1)[0].removeprefix("www.")


def _is_site_host(value: str) -> bool:
    return _clean_host(value) == "ffxs8.com"


def _book_id_from_url(value: str) -> str:
    path = urlparse(str(value or "").strip()).path
    match = _BOOK_PATH_RE.match(path) or _CHAPTER_PATH_RE.match(path)
    return str(match.group("book_id") or "").strip() if match else ""


def _section_id_from_url(value: str) -> int:
    match = _CHAPTER_PATH_RE.match(urlparse(str(value or "").strip()).path)
    return int(match.group("section_id")) if match else 0


def _to_ascii_digits(value: str) -> str:
    return str(value or "").translate(str.maketrans("０１２３４５６７８９", "0123456789"))


def _logical_heading(line: str) -> tuple[int, str] | None:
    text = " ".join(str(line or "").replace("\u3000", " ").split()).strip()
    if not text:
        return None
    match = _LOGICAL_HEADING_RE.match(text)
    if match is None:
        return None
    try:
        chapter_no = int(_to_ascii_digits(match.group(1)))
    except Exception:
        return None
    if chapter_no <= 0:
        return None
    tail = " ".join(str(match.group(2) or "").split()).strip()
    title = f"第{chapter_no}章"
    if tail:
        title += f" {tail}"
    return chapter_no, title


def _content_node(html_text: str):
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    for selector in (".article .content", ".article>.content", ".content"):
        try:
            node = soup.select_one(selector)
        except Exception:
            node = None
        if node is not None:
            return node
    return None


def looks_like_verification(
    html_text: str,
    *,
    page_title: str = "",
    page_url: str = "",
) -> bool:
    """Treat useful ffxs8 content as stronger evidence than generic CDN text.

    The shared detector intentionally has broad markers such as ``cloudflare``
    and ``verification``.  ffxs8 includes such words on ordinary rendered
    pages, which previously caused a false 20-second wait even while the full
    book catalogue was already visible in Chrome.

    For this site we only classify a page as blocked when a *strong* challenge
    marker is present and no useful book/chapter content has already rendered.
    """
    raw = str(html_text or "")
    if not raw:
        return False

    # Chapter content wins immediately.
    node = _content_node(raw)
    if node is not None:
        text = "".join(node.stripped_strings).strip()
        if len(text) >= 40:
            return False

    # A real physical TOC on the book page also wins immediately.  Three links
    # are enough to distinguish a normal page from a verification shell while
    # still allowing the DOM to be only partially rendered.
    parsed_page = urlparse(str(page_url or "").strip())
    page_book_id = _book_id_from_url(page_url)
    soup = BeautifulSoup(raw, "lxml")
    toc_hits = 0
    for anchor in soup.select("a[href]"):
        full_url = urljoin(page_url or "https://www.ffxs8.com/", str(anchor.get("href") or ""))
        parsed = urlparse(full_url)
        if not _is_site_host(parsed.netloc):
            continue
        match = _CHAPTER_PATH_RE.match(parsed.path)
        if match is None:
            continue
        if page_book_id and str(match.group("book_id") or "") != page_book_id:
            continue
        toc_hits += 1
        if toc_hits >= 3:
            return False

    # Even before all catalogue anchors are available, the normal server-side
    # book shell is sufficient evidence that navigation succeeded.
    if _BOOK_PATH_RE.match(parsed_page.path):
        page_text = " ".join(soup.stripped_strings)
        if soup.select_one("h1") is not None and (
            "作品简介" in page_text or "作品簡介" in page_text or "在线阅读" in page_text or "在線閱讀" in page_text
        ):
            return False

    lowered = raw.lower()
    title = str(page_title or "").strip().lower()
    if "just a moment" in title or "attention required" in title:
        return True
    return any(marker in lowered for marker in _STRONG_VERIFICATION_MARKERS)


def _content_lines(html_text: str) -> list[str]:
    node = _content_node(html_text)
    if node is None:
        return []
    for br in node.find_all("br"):
        br.replace_with("\n")
    raw = str(node.get_text("\n", strip=True) or "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for value in raw.splitlines():
        line = str(value or "").replace("\u3000", " ").strip()
        if line:
            out.append(line)
    return out


def _logical_markers(lines: list[str]) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for line_index, line in enumerate(lines):
        marker = _logical_heading(line)
        if marker is None:
            continue
        chapter_no, title = marker
        found.append((line_index, chapter_no, title))
    return found


def _expected_logical_count(html_text: str) -> int:
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    candidates: list[str] = []
    for selector in ("h1", "title"):
        try:
            node = soup.select_one(selector)
        except Exception:
            node = None
        if node is not None:
            candidates.append(" ".join(node.stripped_strings))
    candidates.append(" ".join(soup.stripped_strings)[:800])
    for value in candidates:
        match = _BOOK_RANGE_RE.search(str(value or ""))
        if match is not None:
            try:
                return max(0, int(match.group(1)))
            except Exception:
                pass
    return 0


def _logical_request_meta(value: str) -> tuple[int, int]:
    parsed = urlparse(str(value or "").strip())
    query = parse_qs(parsed.query or "")
    try:
        chapter_no = int((query.get(_LOGICAL_QUERY_CHAPTER) or ["0"])[0] or 0)
    except Exception:
        chapter_no = 0
    try:
        end_section = int((query.get(_LOGICAL_QUERY_END) or ["0"])[0] or 0)
    except Exception:
        end_section = 0
    return max(0, chapter_no), max(0, end_section)


def _logical_url(start_url: str, *, chapter_no: int, end_section: int) -> str:
    parsed = urlparse(str(start_url or "").strip())
    query = urlencode(
        {
            _LOGICAL_QUERY_CHAPTER: int(chapter_no),
            _LOGICAL_QUERY_END: int(end_section),
        }
    )
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", query, ""))


def _physical_url_like(value: str, *, section_id: int, logical_url: str = "") -> str:
    parsed = urlparse(str(value or logical_url or "").strip())
    match = _CHAPTER_PATH_RE.match(parsed.path)
    if match is None:
        return ""
    book_id = str(match.group("book_id") or "")
    query = urlparse(str(logical_url or value or "")).query
    return urlunparse(
        (
            parsed.scheme or "https",
            parsed.netloc or "www.ffxs8.com",
            f"/trxs/{book_id}/{int(section_id)}.html",
            "",
            query,
            "",
        )
    )


def build_profile(profile_cls):
    """Authoritative profile for ffxs8.com (饭饭小说).

    Public URLs expose technical ebook slices::

      /trxs/<book_id>.html            book page + physical slice list
      /trxs/<book_id>/<section>.html  one physical ``节`` slice

    The original chapter headings live *inside* those slices. Runtime TOC
    collection reconstructs logical chapters and stores virtual query metadata
    identifying the physical start/end slice for each chapter.
    """
    return profile_cls(
        name="ffxs8.com",
        domains=["ffxs8.com"],
        enabled=True,
        book_id_regex=r"(?:www\.)?ffxs8\.com/trxs/(?P<id>\d+)(?:\.html|/)",
        book_url_template="https://www.ffxs8.com/trxs/{id}.html",
        toc_url_template="https://www.ffxs8.com/trxs/{id}.html",
        book_wait_css=["h1", ".info", ".bookinfo"],
        toc_wait_css=["a[href*='/trxs/'][href$='.html']"],
        toc_link_css=["a[href*='/trxs/'][href$='.html']"],
        toc_expand_css=[],
        chapter_title_css=[".article h1", "h1"],
        chapter_content_css=[".article .content", ".content"],
        # Non-empty only to route cheap HTTP transport through the site-owned
        # pagination hook. The hook never follows the site's generic 下一节 link;
        # it advances only inside the precomputed logical chapter range.
        chapter_next_css=["a[href]"],
        chapter_remove_css=[
            "script",
            "style",
            "noscript",
            ".mPage",
            ".next_pre",
            ".hotlist",
            ".ads",
            ".ad",
            ".advert",
            "#ad",
            ".banner",
            "ins",
        ],
        min_text_len=80,
        max_pages=_LOGICAL_MAX_PHYSICAL_PAGES,
    )


def is_chapter_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    return _is_site_host(parsed.netloc) and _CHAPTER_PATH_RE.match(parsed.path) is not None


def extract_toc_entries(
    html_text: str,
    *,
    base_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
) -> list[dict]:
    """Extract the site's *physical* ``第N节`` slices in source order.

    This helper intentionally remains physical. ``collect_toc_entries`` is the
    authoritative public TOC collector and converts these slices into logical
    novel chapters by inspecting internal chapter markers.
    """
    book_id_text = str(book_id or "").strip() or _book_id_from_url(base_url)
    if not book_id_text.isdigit():
        return []

    limit = max(1, int(max_items or 5000))
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    by_num: dict[int, dict] = {}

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

        section_num = int(match.group("section_id"))
        canonical = f"https://www.ffxs8.com{parsed.path}"
        by_num[section_num] = {
            "title": title,
            "url": canonical,
            "num": section_num,
        }

    ordered = [by_num[key] for key in sorted(by_num)]
    return ordered[:limit]



def _record_logical_markers(
    *,
    html_text: str,
    section_id: int,
    page_url: str,
    expected: int,
    starts: list[dict],
    seen_numbers: set[int],
) -> None:
    lines = _content_lines(html_text)
    for line_index, chapter_no, title in _logical_markers(lines):
        if expected > 0 and chapter_no > expected:
            continue
        if chapter_no in seen_numbers:
            continue
        seen_numbers.add(chapter_no)
        starts.append(
            {
                "chapter_no": chapter_no,
                "title": title,
                "section_id": int(section_id),
                "line_index": int(line_index),
                "physical_url": str(page_url),
            }
        )


def _logical_entries_from_starts(
    *,
    starts: list[dict],
    seen_numbers: set[int],
    expected: int,
    physical: list[dict],
    max_items: int,
    log_fn=None,
) -> list[dict]:
    starts.sort(
        key=lambda item: (
            int(item["chapter_no"]),
            int(item["section_id"]),
            int(item["line_index"]),
        )
    )
    if expected > 0:
        expected_numbers = set(range(1, expected + 1))
        missing = sorted(expected_numbers.difference(seen_numbers))
        if missing:
            preview = ",".join(str(value) for value in missing[:12])
            raise RuntimeError(
                f"ffxs8 logical TOC incomplete: found={len(seen_numbers)}/{expected}; missing={preview}"
            )
        starts = [item for item in starts if int(item["chapter_no"]) <= expected]
    if not starts:
        raise RuntimeError("ffxs8 logical chapter markers were not found inside physical slices")

    physical_last = max(int(row.get("num") or 0) for row in physical)
    logical_entries: list[dict] = []
    for index, item in enumerate(starts):
        chapter_no = int(item["chapter_no"])
        start_section = int(item["section_id"])
        end_section = physical_last

        if index + 1 < len(starts):
            nxt = starts[index + 1]
            next_section = int(nxt["section_id"])
            next_line = int(nxt["line_index"])
            if next_section == start_section:
                end_section = start_section
            elif next_line <= 0:
                end_section = max(start_section, next_section - 1)
            else:
                # The next chapter starts in the middle of its physical slice;
                # the prefix of that slice still belongs to this chapter.
                end_section = next_section

        if end_section < start_section:
            end_section = start_section
        if end_section - start_section + 1 > _LOGICAL_MAX_PHYSICAL_PAGES:
            raise RuntimeError(
                f"ffxs8 logical chapter {chapter_no} spans too many slices: "
                f"{start_section}-{end_section}"
            )

        logical_entries.append(
            {
                "title": str(item["title"]),
                "url": _logical_url(
                    str(item["physical_url"]),
                    chapter_no=chapter_no,
                    end_section=end_section,
                ),
                "num": chapter_no,
            }
        )

    if expected > 0 and len(logical_entries) != expected:
        raise RuntimeError(
            f"ffxs8 logical TOC count mismatch: {len(logical_entries)}/{expected}"
        )
    if callable(log_fn):
        log_fn(
            f"[SOURCE_TOC_BATCH][FFXS8.COM] logical TOC ready | "
            f"chapters={len(logical_entries)} | physical_slices={len(physical)}"
        )
    return logical_entries[: max(1, int(max_items or 5000))]


def _same_origin_fetch_path(url: str) -> str:
    """Return a relative path so browser fetch always stays on the verified origin."""
    parsed = urlparse(str(url or "").strip())
    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    return path


def _browser_fetch_slice_batch(page, urls: list[str], *, timeout_sec: int) -> list[dict]:
    payload = {
        "urls": [_same_origin_fetch_path(url) for url in urls],
        "concurrency": _BROWSER_SCAN_CONCURRENCY,
        "timeoutMs": max(1_000, int(float(timeout_sec or _BROWSER_FETCH_TIMEOUT_SEC) * 1000)),
    }
    result = page.evaluate(_BROWSER_BATCH_FETCH_JS, payload)
    if not isinstance(result, list):
        raise RuntimeError("ffxs8 browser batch fetch returned invalid payload")
    return [dict(item or {}) for item in result]


def collect_toc_entries_browser(
    page,
    first_html: str,
    *,
    first_url: str,
    book_id: str | int,
    selectors: list[str] | None = None,
    max_items: int = 5000,
    timeout_sec: int = 20,
    verification_timeout_sec: float = CATALOG_VERIFICATION_TIMEOUT_SEC,
    verification_fn=None,
    stop_cb=None,
    log_fn=None,
) -> tuple[list[dict], list[str]]:
    """Reconstruct the logical TOC without navigating Chrome through 800 pages.

    A verified ffxs8 book page is kept mounted. Physical ``第N节`` pages are read
    with same-origin ``window.fetch`` in small bounded batches. Only one batch of
    HTML lives in the renderer/Python at a time; after parsing it is discarded.
    This avoids Chromium history/DOM/cache growth from hundreds of ``page.goto``
    calls and lets very large ebook mirrors complete without renderer OOM.
    """
    physical = extract_toc_entries(
        first_html,
        base_url=first_url,
        book_id=book_id,
        selectors=selectors,
        max_items=max_items,
    )
    if not physical:
        return [], [first_url]

    expected = _expected_logical_count(first_html)
    total_physical = len(physical)
    batch_size = max(1, int(_BROWSER_SCAN_BATCH_SIZE))
    total_batches = (total_physical + batch_size - 1) // batch_size
    fetch_timeout = min(
        max(5, int(timeout_sec or _BROWSER_FETCH_TIMEOUT_SEC)),
        max(5, int(_BROWSER_FETCH_TIMEOUT_SEC)),
    )
    starts: list[dict] = []
    seen_numbers: set[int] = set()
    pages: list[str] = [first_url]
    log = log_fn or (lambda _message: None)

    log(
        f"[SOURCE_TOC_BATCH][FFXS8.COM] browser streaming scan | "
        f"physical_slices={total_physical} | batch={batch_size} | "
        f"concurrency={_BROWSER_SCAN_CONCURRENCY} | expected={expected or '?'}"
    )

    for batch_index in range(total_batches):
        if stop_cb is not None and bool(stop_cb()):
            raise RuntimeError("aborted")

        start_pos = batch_index * batch_size
        batch_rows = physical[start_pos : start_pos + batch_size]
        batch_urls = [str(row.get("url") or "").strip() for row in batch_rows]
        raw_results = _browser_fetch_slice_batch(
            page,
            batch_urls,
            timeout_sec=fetch_timeout,
        )
        if len(raw_results) != len(batch_rows):
            raise RuntimeError(
                f"ffxs8 browser batch fetch count mismatch: {len(raw_results)}/{len(batch_rows)}"
            )

        for row, fetched in zip(batch_rows, raw_results):
            if stop_cb is not None and bool(stop_cb()):
                raise RuntimeError("aborted")
            page_url = str(row.get("url") or "").strip()
            section_id = int(row.get("num") or _section_id_from_url(page_url) or 0)
            status = int(fetched.get("status") or 0)
            error = str(fetched.get("error") or "").strip()
            html_text = str(fetched.get("text") or "")
            final_url = str(fetched.get("url") or page_url).strip() or page_url

            if error or status <= 0:
                raise RuntimeError(
                    f"ffxs8 browser batch fetch failed | section={section_id} | "
                    f"error={error or 'network error'}"
                )
            if status == 403:
                raise RuntimeError(
                    f"blocked: http_403 | ffxs8 section={section_id} | url={page_url}"
                )
            if status >= 400:
                raise RuntimeError(
                    f"ffxs8 section HTTP {status} | section={section_id} | url={page_url}"
                )
            if verification_fn is not None and verification_fn(
                html_text,
                page_title="",
                page_url=final_url,
            ):
                raise RuntimeError(
                    f"cloudflare: ffxs8 batch fetch returned verification page | "
                    f"section={section_id} | url={page_url}"
                )
            if section_id <= 0 or not html_text:
                raise RuntimeError(
                    f"ffxs8 empty physical slice | section={section_id} | url={page_url}"
                )

            pages.append(page_url)
            _record_logical_markers(
                html_text=html_text,
                section_id=section_id,
                page_url=page_url,
                expected=expected,
                starts=starts,
                seen_numbers=seen_numbers,
            )

        first_section = int(batch_rows[0].get("num") or 0)
        last_section = int(batch_rows[-1].get("num") or 0)
        log(
            f"[SOURCE_TOC_BATCH][FFXS8.COM] browser batch "
            f"{batch_index + 1}/{total_batches} | slices={first_section}-{last_section} | "
            f"chapters={len(seen_numbers)}"
        )

        # Drop all batch HTML references before the next fetch and give the
        # renderer a short idle point. ``performance.clearResourceTimings`` is
        # also executed inside the JS fetch helper after every batch.
        raw_results.clear()
        try:
            page.wait_for_timeout(25)
        except Exception:
            pass

        if expected > 0 and len(seen_numbers) >= expected and all(
            chapter_no in seen_numbers for chapter_no in range(1, expected + 1)
        ):
            break

    entries = _logical_entries_from_starts(
        starts=starts,
        seen_numbers=seen_numbers,
        expected=expected,
        physical=physical,
        max_items=max_items,
        log_fn=log_fn,
    )
    return entries, pages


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
    """Reconstruct logical chapters from ffxs8 physical ``节`` slices.

    Each physical page is inspected once during catalog collection. The returned
    chapter URL stays a real ffxs8 URL but carries two harmless query parameters:
    the logical chapter number and the last physical slice belonging to it.
    This makes two logical chapters that start in the same ``节`` distinct DB
    rows and lets text collection stitch the exact physical range later.
    """
    physical = extract_toc_entries(
        first_html,
        base_url=first_url,
        book_id=book_id,
        selectors=selectors,
        max_items=max_items,
    )
    if not physical:
        return [], [first_url]
    if fetch_html is None:
        raise RuntimeError("ffxs8 logical TOC reconstruction requires fetch_html")

    expected = _expected_logical_count(first_html)
    pages: list[str] = [first_url]
    starts: list[dict] = []
    seen_numbers: set[int] = set()
    total_physical = len(physical)
    if callable(log_fn):
        log_fn(
            f"[SOURCE_TOC_BATCH][FFXS8.COM] physical slices={total_physical} | "
            f"expected logical chapters={expected or '?'}"
        )

    for pos, row in enumerate(physical, start=1):
        page_url = str(row.get("url") or "").strip()
        section_id = int(row.get("num") or _section_id_from_url(page_url) or 0)
        if not page_url or section_id <= 0:
            continue
        html_text = str(fetch_html(page_url) or "")
        pages.append(page_url)
        lines = _content_lines(html_text)
        markers = _logical_markers(lines)

        for line_index, chapter_no, title in markers:
            if expected > 0 and chapter_no > expected:
                continue
            if chapter_no in seen_numbers:
                continue
            seen_numbers.add(chapter_no)
            starts.append(
                {
                    "chapter_no": chapter_no,
                    "title": title,
                    "section_id": section_id,
                    "line_index": line_index,
                    "physical_url": page_url,
                }
            )

        if callable(log_fn) and (pos == 1 or pos % 25 == 0 or pos == total_physical):
            log_fn(
                f"[SOURCE_TOC_BATCH][FFXS8.COM] logical scan {pos}/{total_physical} | "
                f"chapters={len(seen_numbers)}"
            )

        if expected > 0 and seen_numbers == set(range(1, expected + 1)):
            # The last logical chapter can continue through the remaining slices;
            # its end is the physical TOC tail and does not require scanning them.
            break

    starts.sort(key=lambda item: (int(item["chapter_no"]), int(item["section_id"]), int(item["line_index"])))
    if expected > 0:
        expected_numbers = set(range(1, expected + 1))
        missing = sorted(expected_numbers.difference(seen_numbers))
        if missing:
            preview = ",".join(str(value) for value in missing[:12])
            raise RuntimeError(
                f"ffxs8 logical TOC incomplete: found={len(seen_numbers)}/{expected}; missing={preview}"
            )
        starts = [item for item in starts if int(item["chapter_no"]) <= expected]
    if not starts:
        raise RuntimeError("ffxs8 logical chapter markers were not found inside physical slices")

    physical_last = max(int(row.get("num") or 0) for row in physical)
    logical_entries: list[dict] = []
    for index, item in enumerate(starts):
        chapter_no = int(item["chapter_no"])
        start_section = int(item["section_id"])
        end_section = physical_last

        if index + 1 < len(starts):
            nxt = starts[index + 1]
            next_section = int(nxt["section_id"])
            next_line = int(nxt["line_index"])
            if next_section == start_section:
                end_section = start_section
            elif next_line <= 0:
                end_section = max(start_section, next_section - 1)
            else:
                # The next chapter starts in the middle of its physical slice;
                # the prefix of that slice still belongs to this chapter.
                end_section = next_section

        if end_section < start_section:
            end_section = start_section
        if end_section - start_section + 1 > _LOGICAL_MAX_PHYSICAL_PAGES:
            raise RuntimeError(
                f"ffxs8 logical chapter {chapter_no} spans too many slices: "
                f"{start_section}-{end_section}"
            )

        logical_entries.append(
            {
                "title": str(item["title"]),
                "url": _logical_url(
                    str(item["physical_url"]),
                    chapter_no=chapter_no,
                    end_section=end_section,
                ),
                "num": chapter_no,
            }
        )

    if expected > 0 and len(logical_entries) != expected:
        raise RuntimeError(
            f"ffxs8 logical TOC count mismatch: {len(logical_entries)}/{expected}"
        )
    if callable(log_fn):
        log_fn(
            f"[SOURCE_TOC_BATCH][FFXS8.COM] logical TOC ready | "
            f"chapters={len(logical_entries)} | physical_slices={total_physical}"
        )
    return logical_entries[: max(1, int(max_items or 5000))], pages


def enrich_book_metadata(metadata: dict, *, html_text: str, page_url: str) -> dict:
    """Keep the logical chapter count from the book header, never ``节`` count."""
    result = dict(metadata or {})
    logical_count = _expected_logical_count(html_text)
    if logical_count > 0:
        result["chapter_count"] = logical_count
    return result


def chapter_html_usable(html_text: str, *, page_url: str, content_css: list[str]) -> bool:
    raw = str(html_text or "")
    if not raw:
        return False
    lines = _content_lines(raw)
    return len("".join(lines)) >= 40


def _target_chapter_no(title_hint: str, page_url: str) -> int:
    query_no, _ = _logical_request_meta(page_url)
    if query_no > 0:
        return query_no
    marker = _logical_heading(str(title_hint or ""))
    return int(marker[0]) if marker is not None else 0


def _clean_body_line(line: str) -> str:
    value = str(line or "").replace("\u3000", " ").strip()
    if not value:
        return ""
    # Ebook conversion artifacts visible on ffxs8 (e.g. standalone "930" or
    # "4.2") are page counters, not prose. Do not remove numbers embedded in a
    # normal sentence.
    if re.fullmatch(r"\d{1,5}(?:\.\d{1,2})?", value):
        return ""
    glued = re.match(r"^\d{1,5}\s{2,}(.+)$", value)
    if glued is not None and not _logical_heading(value):
        value = str(glued.group(1) or "").strip()
    return value


def extract_chapter_page(
    html_text: str,
    *,
    title_hint: str,
    page_url: str,
    selectors: dict,
) -> dict:
    """Return only the part of one physical slice belonging to target chapter."""
    lines = _content_lines(html_text)
    if not lines:
        return {"title": title_hint, "text": ""}

    target = _target_chapter_no(title_hint, page_url)
    markers = _logical_markers(lines)
    start = 0
    end = len(lines)

    if target > 0:
        target_positions = [idx for idx, num, _title in markers if num == target]
        if target_positions:
            start = target_positions[0] + 1

        for idx, num, _title in markers:
            if idx < start:
                continue
            if num != target:
                end = idx
                break

    selected: list[str] = []
    for raw_line in lines[start:end]:
        if _logical_heading(raw_line) is not None:
            continue
        line = _clean_body_line(raw_line)
        if line:
            selected.append(line)

    return {
        "title": str(title_hint or "").strip(),
        "text": "\n".join(selected).strip(),
    }


def chapter_next_page_url(
    html_text: str,
    *,
    base_url: str,
    logical_url: str = "",
    title_hint: str = "",
) -> str:
    """Advance only within the precomputed physical range of one logical chapter."""
    source = str(logical_url or base_url or "").strip()
    _chapter_no, end_section = _logical_request_meta(source)
    current_section = _section_id_from_url(base_url)
    if end_section <= 0 or current_section <= 0 or current_section >= end_section:
        return ""
    return _physical_url_like(
        base_url,
        section_id=current_section + 1,
        logical_url=source,
    )


def clean_chapter_text(text: str, *, title: str, page_url: str = "") -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        return ""
    nav_labels = {
        "上一页",
        "上一頁",
        "下一页",
        "下一頁",
        "上一节",
        "上一節",
        "下一节",
        "下一節",
        "返回目录",
        "返回目錄",
        "目录",
        "目錄",
        "txt下载",
        "TXT下载",
    }
    lines: list[str] = []
    for raw_line in value.splitlines():
        line = _clean_body_line(raw_line)
        if not line or line in nav_labels:
            continue
        lines.append(line)
    return "\n".join(lines).strip()
