from __future__ import annotations

# Chapter execution policy for this domain. Change these here, not in common workers.
CHAPTER_TRANSPORT_ORDER = ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
CHAPTER_HTTP_TIMEOUT_SEC = 20
CHAPTER_BROWSER_TIMEOUT_SEC = 60
CHAPTER_PAGE_DELAY_RANGE = (0.8, 1.4)


def build_profile(profile_cls):
    """Return the authoritative parser profile for biquge.tw."""
    return profile_cls(
        name='biquge.tw',
        domains=['biquge.tw'],
        enabled=True,
        book_id_regex=r'biquge\.tw/book/(?P<id>[^/?#]+)\.html(?:[?#]|$)',
        book_url_template='https://biquge.tw/book/{id}.html',
        toc_url_template='',
        book_wait_css=['.booknav2', '.booknav2 h1', '.bookbox', '.mybox', 'h1'],
        toc_wait_css=['#allchapter li a', '#tab_chapters ul li a', 'ul.gustime li a', '.catalog li a', '.catalog a', '#loadmore'],
        toc_link_css=['#allchapter li a', '#tab_chapters ul li a', 'ul.gustime li a', '.catalog li a', '.catalog a'],
        toc_expand_css=['a#loadmore', '#loadmore', 'a.more-btn'],
        chapter_title_css=['h1'],
        chapter_content_css=['#chaptercontent'],
        chapter_next_css=['#next_url'],
        chapter_remove_css=['script', 'style', 'noscript', '.ads', '.ad', '.advert', '#ad', '.banner'],
        min_text_len=600,
        max_pages=2,
    )
