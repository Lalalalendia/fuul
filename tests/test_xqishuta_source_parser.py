from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.builtin_sites import site_xqishuta_net as xq
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    chapter_html_is_usable,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


BOOK_ID = "144769"
BOOK_URL = f"http://m.xqishuta.net/Shtml{BOOK_ID}.html"


def test_xqishuta_mobile_url_resolves_active_builtin_and_exact_book_id(tmp_path: Path) -> None:
    profile = get_site_parser_profile(BOOK_URL)
    assert profile is not None
    assert profile.enabled is True
    assert profile.primary_domain == "m.xqishuta.net"
    assert profile.extract_book_id(BOOK_URL) == BOOK_ID
    assert profile.format_book_url(BOOK_ID) == BOOK_URL
    assert profile.format_toc_url(BOOK_ID) == BOOK_URL

    root_profile = get_site_parser_profile("xqishuta.net")
    assert root_profile is not None
    assert root_profile.extract_book_id(BOOK_URL) == BOOK_ID
    runtime = get_site_runtime(BOOK_URL)
    assert runtime.module is not None
    assert runtime.module.__name__.endswith("site_m_xqishuta_net")
    assert runtime.module.extract_toc_entries is xq.extract_toc_entries

    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url=BOOK_URL,
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()
    assert request.external_book_id == BOOK_ID
    assert request.canonical_book_url == BOOK_URL
    assert request.scan_payload()["url_template"] == "http://m.xqishuta.net/Shtml{id}.html"


def test_xqishuta_book_metadata_uses_mobile_h3_title() -> None:
    parsed = parse_book_page(
        url=BOOK_URL,
        final_url=BOOK_URL,
        html_text="""
        <html><head><title>奇书网 - 手机版</title></head><body>
          <div class="bookbox">
            <h3>三国之神级帝王</h3>
            <p>作者：棉花</p>
            <p>类型：历史军事</p>
            <div class="intro"><p>小说简介：测试简介。</p></div>
          </div>
          <ul class="list_xm"><li><a href="/read/144769/10001.html">第1章 重生三国！</a></li></ul>
        </body></html>
        """,
    )
    assert parsed.exists is True
    assert parsed.cn_title == "三国之神级帝王"
    assert parsed.external_book_id == BOOK_ID
    assert parsed.domain == "m.xqishuta.net"


def test_xqishuta_toc_preserves_dom_order_and_physical_hrefs() -> None:
    html = """
    <ul class="list_xm">
      <li><a href="/read/144769/a001.html">第1章 重生三国！</a></li>
      <li><a href="/read/144769/notice-02.html">作者通知</a></li>
      <li><a href="/read/144769/8f93.html?from=toc">第2章 神级选择</a></li>
      <li><a href="/read/144769/a001.html">第1章 重复</a></li>
    </ul>
    """
    rows = xq.extract_toc_entries(html, base_url=BOOK_URL, book_id=BOOK_ID)
    assert rows == [
        {"title": "第1章 重生三国！", "url": "http://m.xqishuta.net/read/144769/a001.html"},
        {"title": "作者通知", "url": "http://m.xqishuta.net/read/144769/notice-02.html"},
        {"title": "第2章 神级选择", "url": "http://m.xqishuta.net/read/144769/8f93.html?from=toc"},
    ]


def test_xqishuta_walks_option_catalog_pages_and_dedupes_boundary_rows() -> None:
    page1 = """
    <ul class="list_xm">
      <li><a href="/read/144769/c1.html">第1章 重生三国！</a></li>
      <li><a href="/read/144769/c2.html">第2章 继续</a></li>
    </ul>
    <select name="pageselect">
      <option value="/Shtml144769.html" selected>1</option>
      <option value="/Shtml144769_2.html">2</option>
      <option value="/Shtml144769_3.html">3</option>
    </select>
    <select name="unrelated"><option value="/soft/sort01/index_2.html">分类下一页</option></select>
    """
    page2 = """
    <ul class="list_xm">
      <li><a href="/read/144769/c2.html">第2章 继续</a></li>
      <li><a href="/read/144769/c3.html">番外</a></li>
    </ul>
    <select name="pageselect">
      <option value="/Shtml144769.html">1</option>
      <option value="/Shtml144769_2.html" selected>2</option>
      <option value="/Shtml144769_3.html">3</option>
    </select>
    """
    page3 = """
    <ul class="list_xm">
      <li><a href="/read/144769/c4.html">第3章 完成</a></li>
    </ul>
    <a href="/Shtml144769_3.html">下一页</a>
    """
    fetched: list[str] = []

    def fetch_html(url: str) -> str:
        fetched.append(url)
        if url == "http://m.xqishuta.net/Shtml144769_2.html":
            return page2
        if url == "http://m.xqishuta.net/Shtml144769_3.html":
            return page3
        raise AssertionError(f"unexpected page {url}")

    entries, pages = xq.collect_toc_entries(
        page1,
        first_url=BOOK_URL,
        book_id=BOOK_ID,
        fetch_html=fetch_html,
    )
    assert pages == [
        BOOK_URL,
        "http://m.xqishuta.net/Shtml144769_2.html",
        "http://m.xqishuta.net/Shtml144769_3.html",
    ]
    assert fetched == pages[1:]
    assert [row["title"] for row in entries] == ["第1章 重生三国！", "第2章 继续", "番外", "第3章 完成"]
    assert [row["url"] for row in entries] == [
        "http://m.xqishuta.net/read/144769/c1.html",
        "http://m.xqishuta.net/read/144769/c2.html",
        "http://m.xqishuta.net/read/144769/c3.html",
        "http://m.xqishuta.net/read/144769/c4.html",
    ]


def test_xqishuta_walks_next_link_when_no_option_pager_exists() -> None:
    page1 = """
    <ul class="list_xm"><li><a href="/r/one.html">第1章</a></li></ul>
    <div class="pager"><a href="/Shtml144769_2.html">下一页</a></div>
    """
    page2 = """
    <ul class="list_xm"><li><a href="/r/two.html">第2章</a></li></ul>
    <div class="pager"><a href="/Shtml144769_2.html">下一页</a></div>
    """
    fetched: list[str] = []

    def fetch_html(url: str) -> str:
        fetched.append(url)
        return page2

    entries, pages = xq.collect_toc_entries(
        page1,
        first_url=BOOK_URL,
        book_id=BOOK_ID,
        fetch_html=fetch_html,
    )
    assert [row["title"] for row in entries] == ["第1章", "第2章"]
    assert fetched == ["http://m.xqishuta.net/Shtml144769_2.html"]
    assert len(pages) == 2


def test_xqishuta_chapter_extracts_novelcontent_and_surgically_drops_reader_chrome() -> None:
    url = "http://m.xqishuta.net/read/144769/c1.html"
    prose1 = "曹操望着远处的城池，命令众人继续前进。" * 6
    prose2 = "秦峰收起思绪，重新看向帐中的众人。" * 6
    html = f"""
    <html><body>
      <h1>第1章 重生三国！</h1>
      <div id="novelcontent">
        第1章 重生三国！<br>
        {prose1}<br>
        最新网址：请记住本站阅读地址<br>
        {prose2}<br>
        （本章未完，请点击下一页继续阅读）<br>
        (第1/2页)<br>
        加入书签<br>
      </div>
      <div class="pager">
        <a href="/read/144769/c0.html">上一章</a>
        <a href="/read/144769/c1_2.html">下一页</a>
        <a href="/read/144769/c2.html">下一章</a>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    assert plan.selectors.content_css == ["#novelcontent"]
    assert plan.selectors.max_pages == 20
    assert chapter_html_is_usable(html, page_url=url, plan=plan) is True

    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章 重生三国！")
    assert prose1 in page.text
    assert prose2 in page.text
    assert "第1章 重生三国" not in page.text
    assert "最新网址" not in page.text
    assert "本章未完" not in page.text
    assert "第1/2页" not in page.text
    assert "加入书签" not in page.text

    assert next_chapter_page_url(html, page_url=url, plan=plan) == "http://m.xqishuta.net/read/144769/c1_2.html"


def test_xqishuta_chapter_pagination_rejects_next_chapter_and_cross_host() -> None:
    url = "http://m.xqishuta.net/read/144769/c1.html"
    plan = build_chapter_execution_plan(url)
    next_chapter_only = """
    <div id="novelcontent">这是足够长的正文内容。为了测试解析器，这段正文会重复很多次。为了测试解析器，这段正文会重复很多次。</div>
    <a href="/read/144769/c2.html">下一章</a>
    """
    assert next_chapter_page_url(next_chapter_only, page_url=url, plan=plan) == ""

    cross_host = """
    <div id="novelcontent">这是足够长的正文内容。为了测试解析器，这段正文会重复很多次。为了测试解析器，这段正文会重复很多次。</div>
    <a href="https://evil.example/c1_2.html">下一页</a>
    """
    assert next_chapter_page_url(cross_host, page_url=url, plan=plan) == ""
