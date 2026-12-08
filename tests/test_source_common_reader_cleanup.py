from __future__ import annotations

from full_cycle_app.sources.cleanup import (
    COMMON_CHAPTER_REMOVE_CSS,
    clean_common_source_reader_text,
    merge_chapter_remove_css,
)
from full_cycle_app.sources.parsers.chapter_pipeline import build_chapter_execution_plan, extract_chapter_page


def test_common_remove_css_uses_safe_dom_first_ad_subset_and_preserves_profile_order() -> None:
    merged = merge_chapter_remove_css([".site-banner", ".ad", "script"])
    assert "script" in merged
    assert ".adsbygoogle" in merged
    assert "ins.adsbygoogle" in merged
    assert ".site-banner" in merged
    assert len(merged) == len(set(merged))
    assert set(COMMON_CHAPTER_REMOVE_CSS).issubset(set(merged))


def test_common_reader_text_removes_only_strong_navigation_and_site_promo_signatures() -> None:
    dirty = "\n".join(
        [
            "第一段正文。",
            "下一章",
            "请收藏本站，记住本站域名 example.com",
            "https://example.com/read/123",
            "第二段正文。 本书首发 example.com",
            "最新消息传来，他打开网站阅读资料。",
            "她说：请收藏这封信，别弄丢。",
        ]
    )
    cleaned = clean_common_source_reader_text(dirty)
    assert "第一段正文。" in cleaned
    assert "下一章" not in cleaned
    assert "请收藏本站" not in cleaned
    assert "https://example.com" not in cleaned
    assert "第二段正文。" in cleaned
    assert "本书首发 example.com" not in cleaned
    assert "最新消息传来，他打开网站阅读资料。" in cleaned
    assert "她说：请收藏这封信，别弄丢。" in cleaned


def test_generic_chapter_pipeline_applies_common_dom_and_text_cleanup_even_when_profile_remove_is_empty() -> None:
    url = "https://unknown-reader.example/chapter/1"
    plan = build_chapter_execution_plan(
        url,
        {
            "title_css": ["h1"],
            "content_css": ["#content"],
            "next_css": [],
            "remove_css": [],
            "min_text_len": 0,
            "max_pages": 1,
        },
    )
    assert ".adsbygoogle" in plan.selectors.remove_css
    html = """
    <html><body>
      <h1>第1章 测试</h1>
      <div id="content">
        <p>第一段正文。</p>
        <ins class="adsbygoogle">BUY NOW</ins>
        <div class="ad">ANOTHER AD</div>
        <p>请收藏本站，记住本站域名 example.com</p>
        <p>第二段正文。</p>
      </div>
    </body></html>
    """
    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章 测试")
    assert "BUY NOW" not in page.text
    assert "ANOTHER AD" not in page.text
    assert "请收藏本站" not in page.text
    assert "第一段正文。" in page.text
    assert "第二段正文。" in page.text
