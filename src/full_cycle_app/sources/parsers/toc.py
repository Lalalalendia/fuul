# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any
from typing import Callable
from typing import Dict
from typing import List
from typing import Optional
from pathlib import Path
from typing import Tuple
from full_cycle_app.common.utils import ensure_dir
from full_cycle_app.browser.profiles import get_profile_lock_path
from full_cycle_app.browser.profiles import get_shared_profile_dir
from full_cycle_app.common.utils import log_msg
from lxml import html as lxml_html
from full_cycle_app.common.utils import normalize_text
import re
import requests
from urllib.parse import urljoin
from .browser import ExternalChromeSession, PlaywrightSession, _raise_if_aborted
from .config import SiteSelectors
from .content import extract_chapter_number
from .titles import natural_keys
from .transport import fetch_html, make_session
from .site_runtime import get_site_runtime

def find_next_url(doc, base_url: str, sel: SiteSelectors, ui_log_fn=None) -> Optional[str]:
    ui_log_fn = ui_log_fn or (lambda x: None)

    def _abs(href: str) -> str:
        try:
            return urljoin(base_url, href or "")
        except Exception:
            return ""

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", (s or "")).strip().lower()

    def _is_valid_href(href: str) -> bool:
        h = (href or "").strip()
        if not h:
            return False
        hl = h.lower()
        if hl.startswith(("javascript:", "mailto:", "tel:")):
            return False
        if h.endswith("#"):
            return False
        return True

    candidates: List[Tuple[str, str]] = []

    def _add_candidate(text: str, href: str):
        href_abs = _abs(href)
        if not _is_valid_href(href_abs):
            return
        candidates.append((_norm(text), href_abs))

    # 0) <link rel=next>
    try:
        rel = doc.xpath("//link[@rel='next']/@href")
        if rel and rel[0]:
            nxt = _abs(rel[0])
            if _is_valid_href(nxt):
                log_msg(ui_log_fn, "➡️", f"Next via <link rel=next>: {nxt}")
                return nxt
    except Exception:
        pass

    # 1) сначала идем по next_css из доменных селекторов
    for css in (sel.next_css or []):
        try:
            nodes = doc.cssselect(css)
        except Exception:
            continue

        for node in nodes:
            try:
                tag = (getattr(node, "tag", "") or "").lower()
            except Exception:
                tag = ""

            if tag == "a":
                _add_candidate(node.text_content(), node.get("href") or "")
                continue

            try:
                for a in node.cssselect("a[href]"):
                    _add_candidate(a.text_content(), a.get("href") or "")
            except Exception:
                continue

    # 2) общий fallback по частым контейнерам пагинации
    if not candidates:
        fallback_css_list = [
            ".page1 a[href]",
            ".page a[href]",
            ".pagination a[href]",
            ".pager a[href]",
            ".chapter-pages a[href]",
            ".nav-links a[href]",
            ".read-page a[href]",
            ".pages a[href]",
            ".article-pages a[href]",
        ]
        for css in fallback_css_list:
            try:
                for a in doc.cssselect(css):
                    _add_candidate(a.text_content(), a.get("href") or "")
            except Exception:
                continue

    # 3) широкий xpath fallback
    if not candidates:
        try:
            xpath_selector = (
                "//a[@href and ("
                "contains(@rel, 'next') or "
                "contains(@class, 'next') or "
                "contains(@id, 'next') or "
                "contains(normalize-space(string(.)), '下一页') or "
                "contains(normalize-space(string(.)), '下一頁') or "
                "contains(normalize-space(string(.)), 'next page') or "
                "contains(normalize-space(string(.)), 'next') or "
                "contains(normalize-space(string(.)), 'след') or "
                "contains(normalize-space(string(.)), 'далее')"
                ")]"
            )
            for a in doc.xpath(xpath_selector):
                _add_candidate(a.text_content(), a.get("href") or "")
        except Exception:
            pass

    # 4) дедуп
    uniq: List[Tuple[str, str]] = []
    seen = set()
    for t, h in candidates:
        if h in seen:
            continue
        seen.add(h)
        uniq.append((t, h))
    candidates = uniq

    if candidates:
        preview = " | ".join([f"'{t[:18]}'→{h.split('/')[-1]}" for t, h in candidates[:12]])
        log_msg(ui_log_fn, "🔗", f"Next candidates ({len(candidates)}): {preview}")
    else:
        log_msg(ui_log_fn, "⚠️", "Next candidates: 0")
        return None

    forward_markers = [
        "下一页", "下一頁", "下页", "下頁",
        "next page", "next",
        "след", "следующая", "далее",
        "»", "›", "→",
    ]
    backward_markers = [
        "上一页", "上一頁",
        "prev", "previous",
        "назад", "пред", "предыдущ",
        "«", "‹", "←",
    ]
    neutral_bad_markers = [
        "章节列表", "章節列表", "chapter list", "list", "目录", "目錄",
    ]

    def _has_any_marker(text: str, markers: List[str]) -> bool:
        t = _norm(text)
        return any(m in t for m in markers)

    # 5) сначала явный forward, но не список глав
    forward = [
        (t, h) for (t, h) in candidates
        if _has_any_marker(t, forward_markers) and not _has_any_marker(t, neutral_bad_markers)
    ]
    if forward:
        chosen = forward[0][1]
        log_msg(ui_log_fn, "➡️", f"Next chosen by FORWARD marker: {chosen}")
        return chosen

    # 6) иначе выкидываем backward и списки
    non_backward = [
        (t, h) for (t, h) in candidates
        if not _has_any_marker(t, backward_markers)
        and not _has_any_marker(t, neutral_bad_markers)
    ]
    if non_backward:
        chosen = non_backward[-1][1]
        log_msg(ui_log_fn, "➡️", f"Next chosen as LAST non-backward: {chosen}")
        return chosen

    log_msg(ui_log_fn, "⚠️", "Only backward-like/list links detected; not moving.")
    return None

def _html_has_any_css(raw_html: str, css_list: List[str]) -> bool:
    if not raw_html or not css_list:
        return False
    try:
        doc = lxml_html.fromstring(raw_html)
    except Exception:
        return False

    for css in css_list:
        try:
            if doc.cssselect(css):
                return True
        except Exception:
            continue
    return False

def _extract_toc_entries_from_doc(
    doc,
    base_url: str,
    toc_link_css: List[str],
    ui_log_fn=None,
    max_items: int = 200,
) -> List[Dict[str, Any]]:
    ui_log_fn = ui_log_fn or (lambda x: None)

    site = get_site_runtime(base_url)
    if site.has_custom_toc_extractor:
        try:
            raw_html = lxml_html.tostring(doc, encoding="unicode")
        except Exception:
            raw_html = ""
        book_id = site.profile.extract_book_id(base_url) if site.profile is not None else ""
        entries = site.extract_toc_entries(
            raw_html,
            base_url=base_url,
            book_id=book_id,
            selectors=toc_link_css,
            max_items=max_items,
        )
        if entries:
            preview = " | ".join(
                [f"{str(e.get('title') or '')[:20]}→{str(e.get('url') or '').split('/')[-1]}" for e in entries[:10]]
            )
            log_msg(ui_log_fn, "📚", f"TOC entries ({len(entries)}): {preview}")
            return entries

    def _abs(href: str) -> str:
        try:
            return urljoin(base_url, href or "")
        except Exception:
            return ""

    def _is_valid_href(href: str) -> bool:
        h = (href or "").strip()
        if not h:
            return False
        hl = h.lower()
        if hl.startswith(("javascript:", "mailto:", "tel:")):
            return False
        if h.endswith("#"):
            return False
        return True

    def _norm_title(value: str) -> str:
        return normalize_text(value or "").strip()

    def _looks_like_chapter_title(title: str) -> bool:
        value = _norm_title(title)
        if not value:
            return False
        if re.match(r"^\s*第\s*\d+\s*章\b", value):
            return True
        if re.match(r"^\s*chapter\s*\d+\b", value, flags=re.I):
            return True
        if re.match(r"^\s*глава\s*\d+\b", value, flags=re.I):
            return True
        return False

    entries: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _push(title: str, href: str) -> None:
        href_abs = _abs(href)
        if not _is_valid_href(href_abs) or href_abs in seen_urls:
            return
        title_norm = _norm_title(title)
        if not title_norm or not _looks_like_chapter_title(title_norm):
            return
        seen_urls.add(href_abs)
        entries.append({
            "title": title_norm,
            "url": href_abs,
            "num": extract_chapter_number(title_norm),
        })

    for css in (toc_link_css or []):
        try:
            nodes = doc.cssselect(css)
        except Exception:
            continue
        for node in nodes:
            tag = str(getattr(node, "tag", "") or "").lower()
            if tag == "a":
                _push(node.text_content(), node.get("href") or "")
                continue
            try:
                for anchor in node.cssselect("a[href]"):
                    _push(anchor.text_content(), anchor.get("href") or "")
            except Exception:
                continue

    if not entries:
        for css in [".all.flex a[href]", ".all.flex li a[href]", ".chaplist a[href]", "a[href]"]:
            try:
                for anchor in doc.cssselect(css):
                    _push(anchor.text_content(), anchor.get("href") or "")
            except Exception:
                continue

    entries.sort(
        key=lambda e: (
            10**9 if e.get("num") is None else int(e.get("num")),
            natural_keys(e.get("title") or ""),
        )
    )
    if max_items and len(entries) > max_items:
        entries = entries[:max_items]
    if entries:
        preview = " | ".join([f"{e['title'][:20]}→{e['url'].split('/')[-1]}" for e in entries[:10]])
        log_msg(ui_log_fn, "📚", f"TOC entries ({len(entries)}): {preview}")
    else:
        log_msg(ui_log_fn, "⚠️", "TOC entries: 0")
    return entries


def collect_toc_entries(
    url: str,
    toc_link_css: List[str],
    ui_log_fn=None,
    profile_dir: str = None,
    abort_event=None,
    abort_cb: Optional[Callable[[], bool]] = None,
    account_id: int | None = None,
    profile_mode: str = "account_profile",
    chosen_path_reason: str = "",
    fetch_mode: str = "auto",
    chrome_exe: str = "",
    max_items: int = 200,
) -> List[Dict[str, Any]]:
    """
    Собирает список глав со страницы оглавления.
    Возвращает:
    [
        {"title": "...", "url": "...", "num": 12},
        ...
    ]
    """
    ui_log_fn = ui_log_fn or (lambda x: None)

    fetch_mode = (fetch_mode or "auto").strip().lower()
    if fetch_mode not in {"auto", "external_chrome"}:
        fetch_mode = "auto"

    if not toc_link_css:
        raise RuntimeError("toc_link_css is empty")

    # Honour a site's navigation-only policy in the manual TOC collector too.
    # In particular, a protected site must not be probed with requests before
    # the user has completed verification in the visible browser.
    site = get_site_runtime(url)
    browser_only = site.catalog_transport_order() == ("BROWSER_NAV",)
    s: Optional[requests.Session] = make_session() if fetch_mode == "auto" and not browser_only else None
    mode = (
        "external_chrome" if fetch_mode == "external_chrome"
        else "playwright" if browser_only else "requests"
    )

    pw: Optional[PlaywrightSession] = None
    ext: Optional[ExternalChromeSession] = None

    if profile_dir:
        chrome_profile_dir = profile_dir
    else:
        if account_id is None:
            raise ValueError("account_id is required for shared profile resolver")
        chrome_profile_dir = str(get_shared_profile_dir(int(account_id)))

    ensure_dir(chrome_profile_dir)

    log_msg(ui_log_fn, "🧭", f"collect_toc_entries start: {url}")
    log_msg(ui_log_fn, "🧷", f"TOC selectors: {toc_link_css}")
    log_msg(ui_log_fn, "🛠️", f"fetch_mode={fetch_mode}")
    log_msg(
        ui_log_fn,
        "🧩",
        "parser_profile mode={} profile_dir={} chosen_path_reason={} lock_path={} account_id={}".format(
            profile_mode,
            chrome_profile_dir,
            chosen_path_reason or "runtime_default",
            get_profile_lock_path(Path(chrome_profile_dir)),
            account_id,
        ),
    )

    def _ensure_pw():
        nonlocal pw
        if pw is None:
            pw = PlaywrightSession(
                user_data_dir=chrome_profile_dir,
                headless=False,
                account_id=account_id,
            )
            pw.start(ui_log_fn=ui_log_fn)

    def _ensure_external():
        nonlocal ext
        if ext is None:
            if not chrome_exe:
                raise RuntimeError("Для режима external_chrome нужен путь к chrome.exe")
            ext = ExternalChromeSession(
                chrome_exe=chrome_exe,
                user_data_dir=chrome_profile_dir,
                start_url=url or "about:blank",
                account_id=account_id,
            )
            ext.start(ui_log_fn=ui_log_fn)

    def _get_raw_html(page_url: str) -> str:
        nonlocal mode

        if mode == "external_chrome":
            _ensure_external()
            log_msg(ui_log_fn, "🌐", f"External Chrome fetch TOC: {page_url}")
            return ext.goto_get_html_wait(
                page_url,
                ui_log_fn,
                toc_link_css,
                timeout_sec=90,
                abort_event=abort_event,
                abort_cb=abort_cb,
            )

        if mode == "playwright":
            _ensure_pw()
            log_msg(ui_log_fn, "🌐", f"Playwright fetch TOC: {page_url}")
            pw.goto_get_html_wait(
                page_url,
                ui_log_fn,
                toc_link_css,
                timeout_sec=60,
                abort_event=abort_event,
                abort_cb=abort_cb,
            )
            return pw.page.content()

        if s is None:
            raise RuntimeError("requests session is not initialized")

        raw, _status = fetch_html(s, page_url, ui_log_fn=ui_log_fn)

        if get_site_runtime(page_url).looks_like_verification(raw, page_url=page_url):
            log_msg(ui_log_fn, "🛡️", "verify/anti-bot в TOC HTML → переключаюсь на Playwright.")
            mode = "playwright"
            _ensure_pw()
            pw.goto_get_html_wait(
                page_url,
                ui_log_fn,
                toc_link_css,
                timeout_sec=60,
                abort_event=abort_event,
                abort_cb=abort_cb,
            )
            return pw.page.content()

        if _html_has_any_css(raw, toc_link_css):
            return raw

        log_msg(ui_log_fn, "🛡️", "requests HTML не содержит TOC-селекторов → переключаюсь на Playwright.")
        mode = "playwright"
        _ensure_pw()
        pw.goto_get_html_wait(
            page_url,
            ui_log_fn,
            toc_link_css,
            timeout_sec=60,
            abort_event=abort_event,
            abort_cb=abort_cb,
        )
        return pw.page.content()

    try:
        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)
        raw = _get_raw_html(url)
        _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

        doc = lxml_html.fromstring(raw)
        entries = _extract_toc_entries_from_doc(
            doc,
            base_url=url,
            toc_link_css=toc_link_css,
            ui_log_fn=ui_log_fn,
            max_items=max_items,
        )
        return entries

    finally:
        try:
            if pw is not None:
                pw.close()
        except Exception:
            pass
        try:
            if ext is not None:
                ext.close()
        except Exception:
            pass
