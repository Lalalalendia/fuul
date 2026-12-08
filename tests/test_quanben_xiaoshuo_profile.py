from __future__ import annotations

from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


def test_quanben_xiaoshuo_profile_uses_slug_and_real_catalog_url():
    url = "https://quanben-xiaoshuo.com/n/chuanqi-jinengdiewanbei-wobingpaoxiaopumanquantu/"
    profile = get_site_parser_profile(url)
    assert profile is not None
    assert profile.extract_book_id(url) == "chuanqi-jinengdiewanbei-wobingpaoxiaopumanquantu"
    assert profile.format_book_url("menghuidaqing") == "https://quanben-xiaoshuo.com/n/menghuidaqing/"
    assert profile.format_toc_url("menghuidaqing") == "https://quanben-xiaoshuo.com/n/menghuidaqing/xiaoshuo.html"


def test_quanben_xiaoshuo_toc_filters_site_links_and_keeps_prologue():
    base = "https://quanben-xiaoshuo.com/n/menghuidaqing/xiaoshuo.html"
    html = """
    <html><body>
      <a href="/">首页</a>
      <a href="/n/menghuidaqing/">书页</a>
      <a href="/n/menghuidaqing/xiaoshuo.html">目录</a>
      <a href="/n/menghuidaqing/0.html">楔子</a>
      <a href="/n/menghuidaqing/1.html">第1章 开始</a>
      <a href="/n/menghuidaqing/2.html">第2章 继续</a>
      <a href="/n/other-book/1.html">别的书</a>
      <a href="https://example.com/n/menghuidaqing/3.html">外站</a>
    </body></html>
    """
    runtime = get_site_runtime(base)
    entries = runtime.extract_toc_entries(html, base_url=base, book_id="menghuidaqing", selectors=["a[href]"])
    assert [(row["title"], row["url"]) for row in entries] == [
        ("楔子", "https://quanben-xiaoshuo.com/n/menghuidaqing/0.html"),
        ("第1章 开始", "https://quanben-xiaoshuo.com/n/menghuidaqing/1.html"),
        ("第2章 继续", "https://quanben-xiaoshuo.com/n/menghuidaqing/2.html"),
    ]


def test_quanben_xiaoshuo_extracts_articlebody_and_never_joins_next_chapter():
    url = "https://quanben-xiaoshuo.com/n/menghuidaqing/1.html"
    body = "这是第一段正文。" * 20
    html = f"""
    <html><body>
      <h1>第1章 开始</h1>
      <div id="articlebody">{body}<br>最后一句。</div>
      <div class="pager">
        <a rel="prev" href="0.html">上一章</a>
        <a href="xiaoshuo.html">回目录</a>
        <a rel="next" href="2.html">下一章</a>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章 开始")
    assert "这是第一段正文。" in page.text
    assert "最后一句。" in page.text
    assert "下一章" not in page.text
    assert next_chapter_page_url(html, page_url=url, plan=plan) == ""
    assert plan.transport_order == ("HTTP_DIRECT", "BROWSER_NAV")
    assert plan.selectors.max_pages == 1
