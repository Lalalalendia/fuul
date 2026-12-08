from pathlib import Path

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, SourceFetchResult, fetch_chunk_without_navigation
from full_cycle_app.sources.parsers.qidiy import collect_qidiy_toc_entries, extract_qidiy_toc_entries
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile


def test_qidiy_paginated_catalog_url_resolves_book_id_and_canonical_url(tmp_path: Path, monkeypatch) -> None:
    # A user may paste any catalog page such as _24; parsing must still target the canonical book.
    monkeypatch.chdir(tmp_path)
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")

    request = SourceParseRequest(
        source_url="https://www.qidiy.com/book/110839_24/",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.external_book_id == "110839"
    assert request.canonical_book_url == "https://www.qidiy.com/book/110839/"
    assert request.scan_payload()["url_template"] == "https://www.qidiy.com/book/{id}/"


def test_qidiy_book_page_uses_novel_title_not_site_logo() -> None:
    parsed = parse_book_page(
        url="https://www.qidiy.com/book/110839/",
        html_text="""
        <html><head>
          <meta property="og:novel:book_name" content="人在哥谭当神父，开局捡到小男孩">
        </head><body>
          <h1 class="logo">启迪小说</h1>
          <div class="info"><h1>人在哥谭当神父，开局捡到小男孩</h1></div>
          <p>最新章节：<a href="/book/110839/53794239.html">第567章 大结局：三位一体</a></p>
        </body></html>
        """,
    )

    assert parsed.exists is True
    assert parsed.cn_title == "人在哥谭当神父，开局捡到小男孩"
    assert parsed.chapter_count == 567
    assert parsed.external_book_id == "110839"


def test_qidiy_profile_exposes_catalog_and_chapter_selectors(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    profile = get_site_parser_profile("www.qidiy.com")

    assert profile is not None
    assert profile.toc_url_template == "https://www.qidiy.com/book/{id}/"
    assert "#content" in profile.chapter_content_css
    assert ".section-opt a" in profile.chapter_next_css
    assert profile.max_pages == 20


def test_qidiy_catalog_collects_all_advertised_pages_and_only_body_entries() -> None:
    page1 = """
    <div class="row row-section">
      <h2 class="layout-tit">《书》最新章节</h2>
      <div class="section-box"><ul class="section-list">
        <li><a href="/book/110839/300.html">第3章 最新重复</a></li>
      </ul></div>
      <h2 class="layout-tit">《书》正文</h2>
      <div class="section-box"><ul class="section-list">
        <li><a href="/book/110839/100.html">第1章 开始</a></li>
        <li><a href="/book/110839/101.html">请个假</a></li>
      </ul></div>
    </div>
    <select name="pageselect">
      <option value="/book/110839/">第1章 - 20章</option>
      <option value="/book/110839_2/">第21章 - 40章</option>
    </select>
    """
    page2 = """
    <div class="row row-section">
      <h2 class="layout-tit">《书》最新章节</h2>
      <div class="section-box"><ul class="section-list">
        <li><a href="/book/110839/300.html">第3章 最新重复</a></li>
      </ul></div>
      <h2 class="layout-tit">《书》正文</h2>
      <div class="section-box"><ul class="section-list">
        <li><a href="/book/110839/200.html">第2章 继续</a></li>
        <li><a href="/book/110839/300.html">第3章 完成</a></li>
      </ul></div>
    </div>
    """
    fetched: list[str] = []

    def fetch_html(url: str) -> str:
        fetched.append(url)
        assert url == "https://www.qidiy.com/book/110839_2/"
        return page2

    entries, pages = collect_qidiy_toc_entries(
        page1,
        first_url="https://www.qidiy.com/book/110839/",
        book_id=110839,
        fetch_html=fetch_html,
    )

    assert pages == [
        "https://www.qidiy.com/book/110839/",
        "https://www.qidiy.com/book/110839_2/",
    ]
    assert fetched == ["https://www.qidiy.com/book/110839_2/"]
    assert entries == [
        {"title": "第1章 开始", "url": "https://www.qidiy.com/book/110839/100.html"},
        {"title": "请个假", "url": "https://www.qidiy.com/book/110839/101.html"},
        {"title": "第2章 继续", "url": "https://www.qidiy.com/book/110839/200.html"},
        {"title": "第3章 完成", "url": "https://www.qidiy.com/book/110839/300.html"},
    ]

    first_page_entries = extract_qidiy_toc_entries(
        page1,
        base_url="https://www.qidiy.com/book/110839/",
        book_id=110839,
    )
    assert all("最新重复" not in row["title"] for row in first_page_entries)


class _QidiyTransport:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def fetch(self, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
        self.urls.append(url)
        if url == "https://www.qidiy.com/book/110839/52084016.html":
            html = """
            <h1 class="title">第457章 人之长子（四）</h1>
            <div id="content">
              第457章 人之长子（四） (第1/2页)<br>
              正文一<br>
              （本章未完，请点击下一页继续阅读）
            </div>
            <div class="section-opt">
              <a href="/book/110839/52084016/2.html">下一页</a>
            </div>
            """
        elif url == "https://www.qidiy.com/book/110839/52084016/2.html":
            html = """
            <h1 class="title">第457章 人之长子（四）</h1>
            <div id="content">
              第457章 人之长子（四） (第2/2页)<br>
              正文二
            </div>
            <div class="section-opt">
              <a href="/book/110839/52084017.html">下一章</a>
            </div>
            """
        else:
            raise AssertionError(f"unexpected fetch: {url}")
        return SourceFetchResult(html=html, final_url=url, mode=HTTP_DIRECT)


def test_qidiy_static_chapter_pages_are_joined_without_following_next_chapter() -> None:
    transport = _QidiyTransport()
    pages, removed = fetch_chunk_without_navigation(
        [
            {
                "chapter_title": "第457章 人之长子（四）",
                "chapter_url": "https://www.qidiy.com/book/110839/52084016.html",
            }
        ],
        selectors={
            "content_css": "#content",
            "remove_css": ["script", "style", "noscript"],
            "next_css": [".section-opt a"],
            "min_text_len": 0,
            "max_pages": 20,
        },
        mode=HTTP_DIRECT,
        http_transport=transport,
    )

    assert removed == 0
    assert len(pages) == 1
    assert "正文一" in pages[0]
    assert "正文二" in pages[0]
    assert "第1/2页" not in pages[0]
    assert "第2/2页" not in pages[0]
    assert "本章未完" not in pages[0]
    assert transport.urls == [
        "https://www.qidiy.com/book/110839/52084016.html",
        "https://www.qidiy.com/book/110839/52084016/2.html",
    ]
