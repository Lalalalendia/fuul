from pathlib import Path

from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


BOOK_URL = "https://www.nana00.com/xs54956/"
CHAPTER_1 = "https://www.nana00.com/xs54956/30363213.html"
CHAPTER_1_P2 = "https://www.nana00.com/xs54956/30363213_2.html"
CHAPTER_2 = "https://www.nana00.com/xs54956/30363217.html"


def test_nana00_profile_extracts_xs_book_token_and_preserves_canonical_url(tmp_path: Path) -> None:
    profile = get_site_parser_profile(BOOK_URL)
    assert profile is not None
    assert profile.extract_book_id(BOOK_URL) == "xs54956"
    assert profile.format_book_url("xs54956") == BOOK_URL
    assert profile.format_toc_url("xs54956") == BOOK_URL
    assert profile.max_pages == 20

    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url=BOOK_URL,
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()
    assert request.external_book_id == "xs54956"
    assert request.canonical_book_url == BOOK_URL
    assert request.scan_payload()["url_template"] == "https://www.nana00.com/{id}/"
    assert "id_from" not in request.scan_payload()


def test_nana00_toc_uses_zhengwen_section_not_latest_chapter_block() -> None:
    html = f"""
    <html><body>
      <h1>测试小说</h1>
      <h2>《测试小说》最新章节</h2>
      <ul>
        <li><a href="{CHAPTER_2}">第2章 第二章</a></li>
        <li><a href="{CHAPTER_1}">第1章 第一章</a></li>
      </ul>
      <h2>《测试小说》正文</h2>
      <ul>
        <li><a href="{CHAPTER_1}">第1章 第一章</a></li>
        <li><a href="{CHAPTER_2}">第2章 第二章</a></li>
      </ul>
      <h2>热门推荐</h2>
      <a href="https://www.nana00.com/xs77777/123.html">别的书</a>
    </body></html>
    """
    site = get_site_runtime(BOOK_URL)
    rows = site.extract_toc_entries(html, base_url=BOOK_URL, book_id="xs54956")
    assert rows == [
        {"title": "第1章 第一章", "url": CHAPTER_1},
        {"title": "第2章 第二章", "url": CHAPTER_2},
    ]


def test_nana00_toc_fallback_sorts_numeric_chapter_files_and_ignores_continuations() -> None:
    html = f"""
    <html><body><h1>测试小说</h1>
      <a href="{CHAPTER_2}">第2章 第二章</a>
      <a href="{CHAPTER_1_P2}">第1章 第二页</a>
      <a href="{CHAPTER_1}">第1章 第一章</a>
      <a href="{CHAPTER_2}">第2章 第二章重复</a>
    </body></html>
    """
    site = get_site_runtime(BOOK_URL)
    rows = site.extract_toc_entries(html, base_url=BOOK_URL, book_id="xs54956")
    assert [row["url"] for row in rows] == [CHAPTER_1, CHAPTER_2]


def test_nana00_next_page_hook_never_follows_next_chapter() -> None:
    html = f"""
    <html><body>
      <a href="{CHAPTER_2}">下一章</a>
      <a href="{CHAPTER_1_P2}">下一页</a>
    </body></html>
    """
    plan = build_chapter_execution_plan(CHAPTER_1)
    assert plan.site.has_custom_chapter_pagination is True
    assert next_chapter_page_url(html, page_url=CHAPTER_1, plan=plan, logical_url=CHAPTER_1) == CHAPTER_1_P2

    final_html = f'<html><body><a href="{CHAPTER_2}">下一章</a></body></html>'
    assert next_chapter_page_url(final_html, page_url=CHAPTER_1_P2, plan=plan, logical_url=CHAPTER_1) == ""


def test_nana00_chapter_extraction_strips_page_marker_navigation_and_reader_footer() -> None:
    html = f"""
    <html><body>
      <div class="reader">
        <h1>第1章 第一章（1 / 3）</h1>
        <div id="content">
          第一段。<br/>第二段。<br/>
          本章未完，点击下一页继续阅读
          <a href="{CHAPTER_1_P2}">下一页</a>
        </div>
      </div>
      <div>热门推荐</div><a href="https://www.nana00.com/xs77777/123.html">别的书</a>
    </body></html>
    """
    plan = build_chapter_execution_plan(CHAPTER_1)
    page = extract_chapter_page(
        html,
        page_url=CHAPTER_1,
        plan=plan,
        title_hint="第1章 第一章",
    )
    assert page.page_title == "第1章 第一章"
    assert page.logical_title == "第1章 第一章"
    assert page.text == "第一段。\n第二段。"


def test_nana00_h1_fallback_works_without_known_content_wrapper() -> None:
    html = f"""
    <html><body>
      <h1>第1章 第一章（2 / 3）</h1>
      <p>第三段。</p><p>第四段。</p>
      <a href="{CHAPTER_1_P2}">上一页</a>
      <a href="{CHAPTER_2}">下一章</a>
      <div>热门推荐</div>
      <a href="https://www.nana00.com/xs77777/123.html">别的书</a>
    </body></html>
    """
    plan = build_chapter_execution_plan(CHAPTER_1_P2)
    assert plan.site.chapter_html_usable(
        html,
        page_url=CHAPTER_1_P2,
        content_css=list(plan.selectors.content_css),
    )
    page = extract_chapter_page(
        html,
        page_url=CHAPTER_1_P2,
        plan=plan,
        title_hint="第1章 第一章",
    )
    assert page.text == "第三段。\n第四段。"
