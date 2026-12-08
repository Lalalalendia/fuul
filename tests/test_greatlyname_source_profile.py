from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime
from full_cycle_app.sources.china.service import parse_book_page


def test_greatlyname_profile_uses_real_book_url_and_numeric_id(tmp_path: Path):
    url = "https://www.greatlyname.com/shu/623322.html"
    profile = get_site_parser_profile(url)
    assert profile is not None
    assert profile.extract_book_id(url) == "623322"
    assert profile.format_book_url("623322") == url
    assert profile.format_toc_url("623322") == url

    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url=url,
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()
    assert request.external_book_id == "623322"
    assert request.canonical_book_url == url
    assert request.scan_payload()["url_template"] == "https://www.greatlyname.com/shu/{id}.html"


def test_greatlyname_toc_discards_latest_block_duplicates_and_keeps_full_order():
    base = "https://www.greatlyname.com/shu/623322.html"
    html = """
    <html><body>
      <h1>测试小说</h1>
      <div>目录（4章）</div>
      <section id="latest">
        <a href="/shu/623322/9004.html">第4章 最新</a>
        <a href="/shu/623322/9003.html">第3章 最新</a>
      </section>
      <section id="catalogue">
        <a href="/shu/623322/9001.html">第1章 开始</a>
        <a href="/shu/623322/9002.html">第2章 继续</a>
        <a href="/shu/623322/9003.html">第3章 最新</a>
        <a href="/shu/623322/9004.html">第4章 最新</a>
      </section>
      <a href="/shu/623322/9004_2.html">物理续页不能进目录</a>
      <a href="/shu/999999/1.html">别的书</a>
    </body></html>
    """
    runtime = get_site_runtime(base)
    entries = runtime.extract_toc_entries(html, base_url=base, book_id="623322")
    assert [(row["title"], row["url"]) for row in entries] == [
        ("第1章 开始", "https://www.greatlyname.com/shu/623322/9001.html"),
        ("第2章 继续", "https://www.greatlyname.com/shu/623322/9002.html"),
        ("第3章 最新", "https://www.greatlyname.com/shu/623322/9003.html"),
        ("第4章 最新", "https://www.greatlyname.com/shu/623322/9004.html"),
    ]

    parsed = parse_book_page(url=base, html_text=html, final_url=base)
    assert parsed.external_book_id == "623322"
    assert parsed.chapter_count == 4


def test_greatlyname_chapter_joins_only_next_page_not_next_chapter():
    first_url = "https://www.greatlyname.com/shu/120717/15549747.html"
    body = "第一物理页正文。" * 30
    first_html = f"""
    <html><body>
      <h1>第20章 第 20 章（1 / 2）</h1>
      <div class="reader-meta">反派BOSS救赎指南 开心是福嘛 8817 字 2023-11-03</div>
      <div class="read-content">{body}<br>第一页最后一句。</div>
      <div class="pager">
        <a href="/shu/120717/15549746.html">上一章</a>
        <a href="/shu/120717.html">书页/目录</a>
        <a href="/shu/120717/15549747_2.html">下一页</a>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(first_url)
    page = extract_chapter_page(first_html, page_url=first_url, plan=plan, title_hint="第20章 第 20 章")
    assert "第一物理页正文" in page.text
    assert "第一页最后一句" in page.text
    assert "书页/目录" not in page.text
    assert next_chapter_page_url(first_html, page_url=first_url, plan=plan) == (
        "https://www.greatlyname.com/shu/120717/15549747_2.html"
    )
    assert plan.transport_order == ("HTTP_DIRECT", "BROWSER_NAV")
    assert plan.selectors.max_pages == 10

    second_url = "https://www.greatlyname.com/shu/120717/15549747_2.html"
    second_html = """
    <html><body>
      <h1>第20章 第 20 章（2 / 2）</h1>
      <div id="content">第二物理页正文。第二物理页最后一句。</div>
      <div class="pager">
        <a href="/shu/120717/15549747.html">上一页</a>
        <a href="/shu/120717.html">书页/目录</a>
        <a href="/shu/120717/15549748.html">下一章</a>
      </div>
    </body></html>
    """
    assert next_chapter_page_url(second_html, page_url=second_url, plan=plan) == ""


def test_greatlyname_content_readiness_does_not_accept_book_or_nav_shell():
    runtime = get_site_runtime("https://www.greatlyname.com/shu/623322/9001.html")
    shell = """
    <html><body>
      <h1>第1章</h1>
      <nav><a href="/">首页</a><a href="/shu/623322.html">目录</a></nav>
    </body></html>
    """
    assert not runtime.chapter_html_usable(
        shell,
        page_url="https://www.greatlyname.com/shu/623322/9001.html",
        content_css=["#content"],
    )
