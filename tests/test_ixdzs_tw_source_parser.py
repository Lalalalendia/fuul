import json
from pathlib import Path

from full_cycle_app.sources.parsers.builtin_sites.site_ixdzs_tw import (
    expand_ixdzs_catalog,
    extract_ixdzs_toc_entries,
    parse_ixdzs_toc_html,
)
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


def test_ixdzs_profile_no_longer_uses_broad_catalog_anchor_selector() -> None:
    site = get_site_runtime("https://ixdzs.tw/read/557784/")
    profile = site.profile

    assert profile is not None
    assert site.dynamic_toc is True
    assert ".catalog a" not in profile.toc_link_css
    assert ".catalog li a" not in profile.toc_link_css
    assert any("href" in selector and "p" in selector for selector in profile.toc_link_css)
    assert profile.chapter_next_css == []
    assert profile.max_pages == 1


def test_ixdzs_next_chapter_link_is_not_treated_as_same_chapter_pagination() -> None:
    plan = build_chapter_execution_plan("https://ixdzs.tw/read/557784/p1.html")
    html = """
    <html>
      <h1>第1章 啥玩意？世界聯邦調查局？</h1>
      <section>正文內容足夠長。</section>
      <a class="chapter-next chapter-paging" href="/read/557784/p2.html">下一章</a>
    </html>
    """

    assert plan.selectors.next_css == []
    assert plan.selectors.max_pages == 1
    assert next_chapter_page_url(
        html,
        page_url="https://ixdzs.tw/read/557784/p1.html",
        plan=plan,
        logical_url="https://ixdzs.tw/read/557784/p1.html",
        title_hint="第1章 啥玩意？世界聯邦調查局？",
    ) == ""


def test_ixdzs_toc_filters_author_recommendations_and_other_books() -> None:
    entries = [
        {"title": "第1267章 最新", "url": "https://ixdzs.tw/read/557784/p1267.html"},
        {"title": "窮成冰茶其他作品 更多", "url": "https://ixdzs.tw/author/%E7%A9%B7%E6%88%90%E5%86%B0%E8%8C%B6"},
        {"title": "海賊：銀隼大將今日也很暴躁", "url": "https://ixdzs.tw/read/999999/"},
        {"title": "第二章", "url": "https://ixdzs.tw/read/557784/p2.html"},
        {"title": "第一章", "url": "https://ixdzs.tw/read/557784/p1.html"},
        {"title": "duplicate", "url": "https://ixdzs.tw/read/557784/p2.html"},
        {"title": "p0 detail", "url": "https://ixdzs.tw/read/557784/p0.html"},
    ]

    result = extract_ixdzs_toc_entries(entries, 557784)

    assert [row["url"] for row in result] == [
        "https://ixdzs.tw/read/557784/p1.html",
        "https://ixdzs.tw/read/557784/p2.html",
        "https://ixdzs.tw/read/557784/p1267.html",
    ]


def test_ixdzs_rendered_book_page_regression_does_not_parse_other_works_as_toc() -> None:
    html = """
    <main>
      <a href="/read/557784/p1.html">立即閱讀</a>
      <h2>目錄 共1267章</h2>
      <ul class="latest">
        <li><a href="/read/557784/p1267.html">第1267章 神諭</a></li>
        <li><a href="/read/557784/p1266.html">第1266章 滅霸降臨地球</a></li>
      </ul>
      <a id="loadmore">查看完整章節目錄&gt;&gt;&gt;</a>
      <h2 class="catalog"><a href="/author/foo">窮成冰茶其他作品 更多</a></h2>
      <a href="/read/999999/">其他作品</a>
    </main>
    """

    result = parse_ixdzs_toc_html(
        html,
        base_url="https://ixdzs.tw/read/557784/",
        book_id=557784,
    )

    assert [row["title"] for row in result] == ["第1266章 滅霸降臨地球", "第1267章 神諭"]
    assert all("/author/" not in row["url"] for row in result)


def test_ixdzs_toc_keeps_distinct_pages_with_same_title() -> None:
    html = """
    <div>
      <a href="p3.html">同名章</a>
      <a href="p1.html">第一章</a>
      <a href="p2.html">同名章</a>
    </div>
    """

    result = parse_ixdzs_toc_html(
        html,
        base_url="https://ixdzs.tw/read/557784/",
        book_id="557784",
    )

    assert [row["url"] for row in result] == [
        "https://ixdzs.tw/read/557784/p1.html",
        "https://ixdzs.tw/read/557784/p2.html",
        "https://ixdzs.tw/read/557784/p3.html",
    ]


def test_ixdzs_legacy_chapter_config_has_section_fallback_and_no_pagination() -> None:
    config = json.loads(Path("src/full_cycle_app/resources/source_parser/config_lxml_parser.json").read_text(encoding="utf-8"))
    assert config["ixdzs.tw"]["content_css"] == [".page-content", "section"]
    assert config["ixdzs.tw"]["next_css"] == []
    assert config["ixdzs.tw"]["max_pages"] == 1


class _FakeChapterLinks:
    def __init__(self, page):
        self.page = page

    def count(self) -> int:
        return self.page.chapter_count


class _FakeButton:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self) -> int:
        return 1

    def click(self, **_kwargs) -> None:
        self.page.clicked = True
        self.page.chapter_count = self.page.expected_count


class _FakePage:
    def __init__(self, expected_count: int):
        self.expected_count = expected_count
        self.chapter_count = 8
        self.clicked = False

    def locator(self, _selector: str):
        return _FakeChapterLinks(self)

    def get_by_text(self, _pattern, exact: bool = False):
        return _FakeButton(self)

    def wait_for_timeout(self, _timeout_ms: int) -> None:
        return None


def test_ixdzs_full_catalog_click_waits_for_expected_chapter_count() -> None:
    page = _FakePage(expected_count=1267)

    count = expand_ixdzs_catalog(page, book_id=557784, expected_count=1267, timeout_sec=5)

    assert page.clicked is True
    assert count == 1267


def test_ixdzs_update_snapshot_is_append_only_and_detects_new_suffix() -> None:
    from full_cycle_app.sources.monitoring import detected_new_chapter_count, is_append_only_toc, toc_snapshot

    old_entries = [
        {"title": f"第{index}章", "url": f"https://ixdzs.tw/read/557784/p{index}.html"}
        for index in range(1, 1248)
    ]
    new_html = "<div>" + "".join(
        f'<a href="p{index}.html">第{index}章</a>' for index in range(1267, 0, -1)
    ) + '<a href="/author/foo">窮成冰茶其他作品 更多</a></div>'
    parsed = parse_ixdzs_toc_html(
        new_html,
        base_url="https://ixdzs.tw/read/557784/",
        book_id=557784,
    )

    before = toc_snapshot(old_entries)
    after = toc_snapshot(parsed)

    assert len(parsed) == 1267
    assert is_append_only_toc(before, after) is True
    assert detected_new_chapter_count(
        before,
        after,
        previous_toc_count=1247,
        current_toc_count=1267,
    ) == 20
