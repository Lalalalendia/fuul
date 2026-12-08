# -*- coding: utf-8 -*-
"""Compatibility facade for the decomposed source parser.

Implementations live in focused parser modules; the public import surface remains stable.
"""
from __future__ import annotations

from .browser import (
    ABORTED_ERROR_TEXT,
    _fix_playwright_browsers_path,
    _is_abort_requested,
    _raise_if_aborted,
    wait_for_cloudflare_playwright,
    wait_for_cf_or_content_playwright,
    simulate_human_reading,
    PlaywrightSession,
    _pick_free_tcp_port,
    _wait_cdp_http_ready,
    ExternalChromeSession,
    sync_playwright,
    PlaywrightTimeoutError,
    stealth_sync,
)

from .config import (
    SELECTORS_REMOTE_URL,
    SiteSelectors,
    DEFAULT_SELECTORS,
    _download_remote_config,
    _normalize_selectors_cfg,
    load_config,
    save_config,
    selectors_from_config,
    selectors_to_config,
)

from .titles import (
    natural_keys,
    _RE_RU_NUM_HINT,
    _WRAPPER_PAIRS,
    _CHUNK_CUT_RE,
    _RE_CH_RU_NUM,
    _RE_CH_EN_NUM,
    _RE_CH_ZH_NUM,
    _RE_CH_RU_START_NUM,
    _RE_CH_EN_START_NUM,
    _RE_CH_ZH_START_NUM,
    _RE_CH_RU_WORDS_AFTER,
    _RE_CH_RU_WORDS_START,
    _RE_FN_LEADING_DIGITS,
    _RE_FN_CHAPTER_UNDERSCORE,
    _RE_FN_RU_Gлава,
    _RE_FN_EN_Chapter,
    _RE_FN_ZH_Di,
    WNUM_ORD_UNITS,
    _strip_outer_wrappers_once,
    _unbracket_leading_chapter,
    _maybe_ru_number_words,
    WNUM_UNITS,
    WNUM_TEENS,
    WNUM_TENS,
    WNUM_HUNDREDS,
    WNUM_THOUSAND_WORDS,
    WNUM_MILLION_WORDS,
    _words_to_num,
    _int_or_none,
    _m_int,
    _extract_chapter_num_strict,
    _looks_like_chapter_title_smart,
    is_trash_title,
    split_title_and_body,
    _normalize_chapter_title_smart,
    _canonical_title_for_cmp,
    _extract_local_index_from_filename,
    split_into_chapters_from_txt,
)

from .transport import (
    make_session,
    fetch_html,
)

from .content import (
    _norm_line_for_compare,
    strip_leading_title_and_meta,
    _normalize_for_loose_prefix_compare,
    strip_duplicated_toc_title_prefix,
    strip_leading_lines_by_candidates,
    strip_leading_chapter_title_for_toc,
    remove_nodes_by_css,
    pick_first_by_css,
    node_text_with_newlines,
    looks_like_verification,
    _CJK_DIGITS,
    _CJK_UNITS,
    _CJK_BIG,
    _cjk_to_int,
    _EN_UNITS,
    _EN_TENS,
    _EN_SCALES,
    _english_words_to_int,
    _ROMAN_MAP,
    _roman_to_int,
    _looks_like_title_line,
    extract_chapter_number,
    _has_hidden_ancestor,
    dedupe_obvious_double_text,
    suggest_chapter_markers,
    extract_title_and_text,
)

from .toc import (
    find_next_url,
    _html_has_any_css,
    _extract_toc_entries_from_doc,
    collect_toc_entries,
)

from .chapters import (
    parse_book_from_entries,
    parse_chapter,
)
