from __future__ import annotations

CHINA_MANAGER_EXACT_TEXT_FLOW = True

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("BROWSER_NAV",)
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_VERIFICATION_POLICY = "skip"
CHAPTER_VERIFICATION_TIMEOUT_SEC = 45
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)
CATALOG_VERIFICATION_TIMEOUT_SEC = 45


def build_profile(profile_cls):
    """Return the authoritative parser profile for twkan.com."""
    return profile_cls(
        name='TWKan',
        domains=['twkan.com'],
        enabled=True,
        book_id_regex='twkan\\.com/book/(?P<id>\\d+)\\.html(?:$|[?#])',
        book_url_template='https://twkan.com/book/{id}.html',
        toc_url_template='https://twkan.com/ajax_novels/chapterlist/{id}.html',
        book_wait_css=['h1', "meta[property='og:novel:book_name']", "meta[property='og:title']"],
        toc_wait_css=["ul li a[href*='/txt/']", "li a[href*='/txt/']"],
        toc_link_css=["ul li a[href*='/txt/']", "li a[href*='/txt/']"],
        toc_expand_css=[],
        chapter_title_css=['h1'],
        chapter_content_css=['#txtcontent0', '#txtcontent', '.txtnav'],
        chapter_next_css=[],
        chapter_remove_css=['script', 'style', 'noscript', '.ads', '.ad', '.advert', '#ad', '.banner'],
        min_text_len=200,
        max_pages=1,
    )
