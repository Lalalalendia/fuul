# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any
from typing import Callable
from typing import Dict
from typing import List
from typing import Optional
from pathlib import Path
from full_cycle_app.browser.profiles import ProfileInUseError
from full_cycle_app.common.utils import ensure_dir
from full_cycle_app.browser.profiles import get_profile_busy_user_message
from full_cycle_app.browser.profiles import get_profile_lock_path
from full_cycle_app.browser.profiles import get_shared_profile_dir
from full_cycle_app.common.utils import log_msg
from full_cycle_app.common.utils import normalize_text
import random
import requests
from full_cycle_app.common.utils import strip_line_leading_whitespace
import time
import traceback
from .browser import ABORTED_ERROR_TEXT, ExternalChromeSession, PlaywrightSession, _is_abort_requested, _raise_if_aborted
from .config import DEFAULT_SELECTORS, SiteSelectors
from .content import strip_duplicated_toc_title_prefix
from .chapter_pipeline import (
    build_chapter_execution_plan,
    chapter_html_is_usable,
    extract_chapter_page,
    final_chapter_validation,
    next_chapter_page_url,
    wait_for_chapter_browser_readiness,
)
from .http_transport import BROWSER_FETCH, BROWSER_NAV, HTTP_DIRECT, browser_context_fetch
from .transport import fetch_html, make_session
from .text_policy import chapter_text_is_present, configured_short_text_warning_len, is_short_chapter_text

def parse_book_from_entries(
    entries: List[Dict[str, Any]],
    content_css: List[str],
    next_css: List[str],
    remove_css: List[str],
    ui_log_fn=None,
    profile_dir: str = None,
    abort_event=None,
    abort_cb: Optional[Callable[[], bool]] = None,
    account_id: int | None = None,
    profile_mode: str = "account_profile",
    chosen_path_reason: str = "",
    fetch_mode: str = "auto",
    chrome_exe: str = "",
    min_text_len: int = 0,
    max_pages: int = 20,
    allow_chapter_pagination: bool = True,
) -> Dict[str, str]:
    """
    Собирает книгу по уже утверждённому списку глав.

    Если в процессе что-то падает, но уже есть собранные главы,
    возвращает partial result вместо полной потери текста.
    """
    ui_log_fn = ui_log_fn or (lambda x: None)

    if not entries:
        raise RuntimeError("entries is empty")

    chapter_max_pages = 1
    if allow_chapter_pagination:
        chapter_max_pages = max(1, int(max_pages or 20))

    chapter_sel = SiteSelectors(
        title_css=[".__never_match_title__"],
        content_css=list(content_css or DEFAULT_SELECTORS.content_css),
        next_css=list(next_css or DEFAULT_SELECTORS.next_css),
        remove_css=list(remove_css or DEFAULT_SELECTORS.remove_css),
        min_text_len=int(min_text_len or 0),
        max_pages=chapter_max_pages,
    )

    parts: List[str] = []
    ok_count = 0
    total_pages = 0
    fatal_error_text = ""

    log_msg(
        ui_log_fn,
        "🧭",
        f"parse_book_from_entries start: entries={len(entries)} "
        f"allow_chapter_pagination={allow_chapter_pagination} "
        f"chapter_max_pages={chapter_max_pages}"
    )

    try:
        for idx, entry in enumerate(entries, start=1):
            _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)

            title_from_toc = normalize_text(str(entry.get("title") or "").strip())
            chapter_url = str(entry.get("url") or "").strip()

            if not chapter_url:
                log_msg(ui_log_fn, "⚠️", f"[{idx}/{len(entries)}] skip empty url")
                continue

            if not title_from_toc:
                title_from_toc = f"Глава {idx}"

            log_msg(ui_log_fn, "📘", f"[{idx}/{len(entries)}] {title_from_toc}")
            log_msg(ui_log_fn, "🔗", f"[{idx}/{len(entries)}] url={chapter_url}")

            data = parse_chapter(
                chapter_url,
                chapter_sel,
                ui_log_fn=ui_log_fn,
                profile_dir=profile_dir,
                abort_event=abort_event,
                abort_cb=abort_cb,
                account_id=account_id,
                profile_mode=profile_mode,
                chosen_path_reason=chosen_path_reason,
                fetch_mode=fetch_mode,
                chrome_exe=chrome_exe,
                title_hint=title_from_toc,
            )

            chapter_text = normalize_text(data.get("text", "") or "")

            chapter_text = strip_duplicated_toc_title_prefix(
                chapter_text,
                title_from_toc,
                ui_log_fn=ui_log_fn,
            )

            if is_short_chapter_text(chapter_text, chapter_sel):
                log_msg(
                    ui_log_fn,
                    "WARNING",
                    f"short chapter accepted: title={title_from_toc} "
                    f"len={len(chapter_text.strip())} warn_below={configured_short_text_warning_len(chapter_sel)}",
                )

            if chapter_text.strip():
                parts.append(title_from_toc)
                parts.append("-" * min(80, max(10, len(title_from_toc))))
                parts.append(chapter_text)
                ok_count += 1

            try:
                total_pages += int(data.get("pages", "0") or "0")
            except Exception:
                pass

            if str(data.get("partial") or "0") == "1":
                fatal_error_text = str(data.get("error") or "").strip()
                log_msg(
                    ui_log_fn,
                    "⚠️",
                    f"[{idx}/{len(entries)}] глава собрана частично, останавливаю общий TOC-сбор."
                )
                break

    except RuntimeError:
        raise

    except Exception:
        fatal_error_text = traceback.format_exc()
        if parts:
            log_msg(ui_log_fn, "⚠️", "Во время TOC-сбора произошла ошибка, но часть книги уже собрана.")
            log_msg(ui_log_fn, "⚠️", fatal_error_text)
        else:
            raise

    full = normalize_text("\n".join(parts))
    full = strip_line_leading_whitespace(full)

    ok = ok_count > 0
    partial = bool(fatal_error_text)

    log_msg(
        ui_log_fn,
        "✅" if not partial else "⚠️",
        f"TOC done: chapters_ok={ok_count}/{len(entries)} total_pages={total_pages} "
        f"total_len={len(full)} ok={ok} partial={partial}"
    )

    return {
        "title": "Собранная книга",
        "text": full,
        "pages": str(total_pages),
        "ok": "1" if ok else "0",
        "partial": "1" if partial else "0",
        "error": fatal_error_text,
    }

def parse_chapter(
    url: str,
    sel: SiteSelectors,
    ui_log_fn=None,
    profile_dir: str = None,
    abort_event=None,
    abort_cb: Optional[Callable[[], bool]] = None,
    account_id: int | None = None,
    profile_mode: str = "account_profile",
    chosen_path_reason: str = "",
    fetch_mode: str = "auto",
    chrome_exe: str = "",
    title_hint: str = "",
) -> Dict[str, str]:
    """Execute one site's chapter plan.

    Site modules own selectors, transport order, browser readiness, extraction,
    cleaning, pagination and validation.  This function only executes that plan
    and preserves partial-result semantics for legacy callers.
    """
    ui_log_fn = ui_log_fn or (lambda x: None)
    fetch_mode = (fetch_mode or "auto").strip().lower()
    if fetch_mode not in {"auto", "external_chrome"}:
        fetch_mode = "auto"

    plan = build_chapter_execution_plan(url, sel, requested_mode=fetch_mode)
    effective_sel = plan.selectors
    target_pages = max(1, int(effective_sel.max_pages or 1))
    transport_order = plan.transport_order

    log_msg(ui_log_fn, "🧭", f"parse start: {url}")
    log_msg(
        ui_log_fn,
        "🧩",
        f"site={plan.site.domain or '-'} transports={' -> '.join(transport_order)} "
        f"max_pages={target_pages}",
    )
    log_msg(
        ui_log_fn,
        "🧷",
        f"selectors title={effective_sel.title_css} content={effective_sel.content_css} "
        f"next={effective_sel.next_css}",
    )

    session: Optional[requests.Session] = make_session() if HTTP_DIRECT in transport_order else None
    pw: Optional[PlaywrightSession] = None
    ext: Optional[ExternalChromeSession] = None
    resolved_profile_dir: str | None = None
    transport_floor = 0
    last_mode = transport_order[0] if transport_order else HTTP_DIRECT

    def _chrome_profile_dir() -> str:
        nonlocal resolved_profile_dir
        if resolved_profile_dir:
            return resolved_profile_dir
        if profile_dir:
            resolved_profile_dir = str(profile_dir)
        else:
            if account_id is None:
                raise ValueError("account_id is required when browser fallback is needed")
            resolved_profile_dir = str(get_shared_profile_dir(int(account_id)))
        ensure_dir(resolved_profile_dir)
        log_msg(
            ui_log_fn,
            "🧩",
            "parser_profile mode={} profile_dir={} chosen_path_reason={} lock_path={} account_id={}".format(
                profile_mode,
                resolved_profile_dir,
                chosen_path_reason or "runtime_default",
                get_profile_lock_path(Path(resolved_profile_dir)),
                account_id,
            ),
        )
        return resolved_profile_dir

    def _ensure_pw() -> PlaywrightSession:
        nonlocal pw
        if pw is None:
            pw = PlaywrightSession(
                user_data_dir=_chrome_profile_dir(),
                headless=False,
                account_id=account_id,
            )
            try:
                pw.start(ui_log_fn=ui_log_fn)
            except ProfileInUseError as e:
                log_msg(ui_log_fn, "⛔", get_profile_busy_user_message())
                raise RuntimeError(f"profile_busy: profile_dir={_chrome_profile_dir()}; err={e}")
        return pw

    def _ensure_external(start_url: str) -> ExternalChromeSession:
        nonlocal ext
        if ext is None:
            if not chrome_exe:
                raise RuntimeError("Для режима external_chrome нужен путь к chrome.exe")
            ext = ExternalChromeSession(
                chrome_exe=chrome_exe,
                user_data_dir=_chrome_profile_dir(),
                start_url=start_url or url or "about:blank",
                account_id=account_id,
            )
            ext.start(ui_log_fn=ui_log_fn)
        return ext

    def _fetch_raw(page_url: str) -> tuple[str, str, str]:
        nonlocal transport_floor, last_mode
        errors: list[str] = []
        for index in range(transport_floor, len(transport_order)):
            mode = transport_order[index]
            try:
                if mode == HTTP_DIRECT:
                    if session is None:
                        raise RuntimeError("requests session is not initialized")
                    raw, _status = fetch_html(
                        session,
                        page_url,
                        timeout=plan.http_timeout_sec,
                        ui_log_fn=ui_log_fn,
                    )
                    final_url = page_url
                    if not chapter_html_is_usable(raw, page_url=final_url, plan=plan):
                        raise RuntimeError("HTTP_DIRECT returned unusable chapter HTML")

                elif mode == BROWSER_FETCH:
                    browser = _ensure_pw()
                    fetched = browser_context_fetch(browser, page_url, timeout_sec=plan.http_timeout_sec)
                    raw = fetched.html
                    final_url = str(fetched.final_url or page_url)
                    if not chapter_html_is_usable(raw, page_url=final_url, plan=plan):
                        raise RuntimeError("BROWSER_FETCH returned unusable chapter HTML")

                elif mode == BROWSER_NAV:
                    if fetch_mode == "external_chrome":
                        browser = _ensure_external(page_url)
                        raw = browser.goto_get_html_wait(
                            page_url,
                            ui_log_fn,
                            effective_sel.content_css,
                            timeout_sec=plan.browser_timeout_sec,
                            abort_event=abort_event,
                            abort_cb=abort_cb,
                            allow_human_simulation=False,
                        )
                        page = browser.page
                    else:
                        browser = _ensure_pw()
                        raw = browser.goto_get_html_wait(
                            page_url,
                            ui_log_fn,
                            effective_sel.content_css,
                            timeout_sec=plan.browser_timeout_sec,
                            abort_event=abort_event,
                            abort_cb=abort_cb,
                        )
                        page = browser.page
                    final_url = str(getattr(page, "url", "") or page_url)
                    if page is not None:
                        ready = wait_for_chapter_browser_readiness(
                            page,
                            page_url=final_url,
                            plan=plan,
                            timeout_sec=plan.browser_timeout_sec,
                            stop_cb=lambda: _is_abort_requested(abort_event=abort_event, abort_cb=abort_cb),
                            log_fn=lambda message: log_msg(ui_log_fn, "🧭", message),
                        )
                        if not ready:
                            raise RuntimeError("BROWSER_NAV chapter readiness timeout")
                    raw = str(raw or "")
                else:
                    raise RuntimeError(f"Unsupported chapter transport: {mode}")

                transport_floor = index
                last_mode = mode
                log_msg(ui_log_fn, "🌐", f"chapter transport={mode} url={final_url}")
                return raw, final_url, mode
            except RuntimeError as exc:
                if str(exc) == ABORTED_ERROR_TEXT:
                    raise
                errors.append(f"{mode}: {exc}")
                log_msg(ui_log_fn, "⚠️", f"{mode} fallback: {exc}")
                transport_floor = min(index + 1, max(0, len(transport_order) - 1))
            except Exception as exc:
                errors.append(f"{mode}: {exc}")
                log_msg(ui_log_fn, "⚠️", f"{mode} fallback: {exc}")
                transport_floor = min(index + 1, max(0, len(transport_order) - 1))
        raise RuntimeError("Все транспорты главы завершились ошибкой: " + " | ".join(errors))

    visited: set[str] = set()
    pages_data: List[Dict[str, str]] = []
    title_final = ""
    last_seen_title = ""
    current = url
    fatal_error_text = ""
    next_url = ""

    try:
        for page_i in range(1, target_pages + 1):
            _raise_if_aborted(abort_event=abort_event, abort_cb=abort_cb)
            if current in visited:
                log_msg(ui_log_fn, "🛑", f"Loop detected: {current}")
                break
            visited.add(current)
            log_msg(ui_log_fn, "📄", f"Page {page_i}/{target_pages}: {current}")

            raw, final_url, _mode = _fetch_raw(current)
            parsed_page = extract_chapter_page(
                raw,
                page_url=final_url,
                plan=plan,
                title_hint=title_hint,
            )
            page_title = (parsed_page.page_title or "").strip()
            if not page_title and last_seen_title:
                page_title = last_seen_title
            elif page_title:
                last_seen_title = page_title
            if not title_final:
                title_final = page_title or str(title_hint or "").strip()

            pages_data.append({
                "url": final_url,
                "title": page_title,
                "text": parsed_page.text,
            })
            if parsed_page.warning:
                log_msg(ui_log_fn, "WARNING", parsed_page.warning)
            log_msg(
                ui_log_fn,
                "📝",
                f"Extracted: title_len={len(page_title)} text_len={len(parsed_page.text)}",
            )

            next_url = next_chapter_page_url(
                raw,
                page_url=final_url,
                plan=plan,
                logical_url=url,
                title_hint=title_hint,
                ui_log_fn=ui_log_fn,
            )
            if not next_url:
                break
            if page_i >= target_pages:
                raise RuntimeError(
                    f"{plan.site.domain or 'site'} pagination exceeds max_pages={target_pages}"
                )

            low, high = plan.page_delay_range
            if high > 0:
                time.sleep(random.uniform(low, high))
            current = next_url

    except RuntimeError:
        raise
    except Exception:
        fatal_error_text = traceback.format_exc()
        if pages_data:
            log_msg(ui_log_fn, "⚠️", "Во время парсинга произошла ошибка, но уже есть частично собранные данные.")
            log_msg(ui_log_fn, "⚠️", fatal_error_text)
        else:
            raise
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

    # When a TOC title hint is present the caller owns the visible heading, so the
    # chapter result contains body text only. Direct callers keep page headings.
    parts: List[str] = []
    prev_written_title = ""
    for page_data in pages_data:
        page_title = (page_data.get("title") or "").strip()
        text = (page_data.get("text") or "").strip()
        if not title_hint and page_title and page_title != prev_written_title:
            parts.append(page_title)
            parts.append("-" * min(80, max(10, len(page_title))))
            prev_written_title = page_title
        if text:
            parts.append(text)

    full = strip_line_leading_whitespace(normalize_text("\n".join(parts)))
    body_text = normalize_text("\n".join(str(p.get("text") or "") for p in pages_data))
    valid, final_warning = final_chapter_validation(
        body_text,
        title=title_final or str(title_hint or "").strip(),
        page_url=str(pages_data[-1].get("url") if pages_data else url),
        plan=plan,
    )
    if final_warning:
        log_msg(ui_log_fn, "WARNING", final_warning)
    partial = bool(fatal_error_text)

    log_msg(
        ui_log_fn,
        "✅" if not partial else "⚠️",
        f"Done: pages_collected={len(pages_data)} total_len={len(full)} "
        f"ok={valid} partial={partial} mode={last_mode}",
    )
    return {
        "title": title_final,
        "text": full,
        "pages": str(len(pages_data)),
        "ok": "1" if valid else "0",
        "partial": "1" if partial else "0",
        "error": fatal_error_text,
    }

