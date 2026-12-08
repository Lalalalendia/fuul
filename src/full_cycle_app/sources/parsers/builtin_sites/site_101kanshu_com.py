from __future__ import annotations

"""101kanshu.com profile.

101kanshu uses the same AJAX catalogue / ``#txtcontent`` chapter layout as the
101kks/twkan family.  Keep the shared WAF/content-first behavior in one place by
reusing the tested hooks from ``site_101kks_com``; only URL/selectors that are
part of 101kanshu's own contract live here.
"""

CHINA_MANAGER_EXACT_TEXT_FLOW = True

from .site_101kks_com import (
    ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC,
    ALLOW_SAVED_PROBE_METADATA,
    CATALOG_TRANSPORT_ORDER,
    CATALOG_VERIFICATION_TIMEOUT_SEC,
    CHAPTER_BROWSER_TIMEOUT_SEC,
    CHAPTER_VERIFICATION_POLICY,
    CHAPTER_VERIFICATION_TIMEOUT_SEC,
    CHAPTER_HTTP_TIMEOUT_SEC,
    CHAPTER_PAGE_DELAY_RANGE,
    CHAPTER_TRANSPORT_ORDER,
    TOC_CAN_SUPPLY_METADATA,
    TOC_FIRST,
    enrich_book_metadata,
    looks_like_verification,
    page_looks_missing,
)


def build_profile(profile_cls):
    """Authoritative parser profile for 101kanshu.com."""
    return profile_cls(
        name="101kanshu.com",
        domains=["101kanshu.com"],
        enabled=True,
        book_id_regex=r"(?:www\.)?101kanshu\.com/book/(?P<id>\d+)\.html(?:$|[?#])",
        book_url_template="https://101kanshu.com/book/{id}.html",
        toc_url_template="https://101kanshu.com/ajax_novels/chapterlist/{id}.html",
        book_wait_css=["h1", "meta[property='og:novel:book_name']", "meta[property='og:title']"],
        toc_wait_css=["li a[href*='/txt/']", "a[href*='/txt/']"],
        toc_link_css=["li a[href*='/txt/']", "a[href*='/txt/']"],
        toc_expand_css=[],
        chapter_title_css=["h1"],
        chapter_content_css=["#txtcontent"],
        # A next-chapter link changes logical chapters; it is not continuation
        # pagination and therefore must not be followed by the chapter merger.
        chapter_next_css=[],
        chapter_remove_css=[
            "script", "style", "noscript", ".ads", ".ad", ".advert", "#ad", ".banner",
            ".hide720.txtinfo", ".chase-book-btn",
        ],
        min_text_len=200,
        max_pages=1,
    )
