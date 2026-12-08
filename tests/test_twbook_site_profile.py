from __future__ import annotations

from full_cycle_app.sources.parsers.builtin_sites import site_twbook_cc as twbook
from full_cycle_app.sources.parsers.chapter_pipeline import build_chapter_execution_plan, chapter_html_is_usable


def test_twbook_profile_uses_complete_dir_and_no_chapter_pagination() -> None:
    plan = build_chapter_execution_plan("https://www.twbook.cc/2412190535/205.html")
    assert plan.site.profile is not None
    assert plan.site.profile.format_toc_url("2412190535") == "https://www.twbook.cc/2412190535/dir"
    assert plan.selectors.max_pages == 1
    assert plan.selectors.next_css == []


def test_twbook_toc_ignores_latest_duplicates_and_other_links() -> None:
    html = """
    <a href="/2412190535/205.html">第205章</a>
    <a href="/2412190535/204.html">第204章</a>
    <a href="/2412190535/1.html">第1章</a>
    <a href="/2412190535/205.html?from=latest">第205章</a>
    <a href="/999/2.html">other book</a>
    <a href="/2412190535/dir">目錄</a>
    """
    rows = twbook.extract_toc_entries(
        html,
        base_url="https://www.twbook.cc/2412190535/dir",
        book_id="2412190535",
    )
    assert [(row["num"], row["title"]) for row in rows] == [
        (1, "第1章"),
        (204, "第204章"),
        (205, "第205章"),
    ]


def test_twbook_chapter_url_contract() -> None:
    assert twbook.is_chapter_url("https://www.twbook.cc/2412190535/205.html") is True
    assert twbook.is_chapter_url("https://twbook.cc/2412190535/205.html?x=1") is True
    assert twbook.is_chapter_url("https://www.twbook.cc/2412190535/dir") is False
    assert twbook.is_chapter_url("https://www.twbook.cc/2412190535/") is False


def test_twbook_http_200_repair_placeholder_is_not_usable() -> None:
    plan = build_chapter_execution_plan("https://www.twbook.cc/2311160510/1.html")
    html = """
    <h1>第1章</h1>
    <div class="content">
      努力更新中……<br>
      您可以點擊下面的〖報錯〗按鈕催更<br>
      〖報錯〗後系統會在兩分鐘內自動修復
    </div>
    """
    assert chapter_html_is_usable(html, page_url="https://www.twbook.cc/2311160510/1.html", plan=plan) is False
    assert twbook.clean_chapter_text("努力更新中……\n請您先收藏此頁吧", title="第1章") == ""


def test_twbook_cleanup_drops_site_notice_tail() -> None:
    text = "正文第一段\n正文第二段\n溫馨提示: 網站即將改版, 可能會造成閱讀進度丟失\n上一章 目錄 下一章"
    assert twbook.clean_chapter_text(text, title="第1章") == "正文第一段\n正文第二段"
