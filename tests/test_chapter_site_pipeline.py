from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.parsers.builtin_sites import registry
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


def test_builtin_profile_overrides_stale_caller_chapter_selectors() -> None:
    plan = build_chapter_execution_plan(
        "https://twkan.com/txt/90008/51197462",
        {
            "title_css": [".definitely-wrong-title"],
            "content_css": [".definitely-wrong-content"],
            "next_css": [".definitely-wrong-next"],
            "min_text_len": 999999,
            "max_pages": 99,
        },
    )

    assert "#txtcontent0" in plan.selectors.content_css
    assert ".definitely-wrong-content" not in plan.selectors.content_css
    assert plan.selectors.max_pages == 1


def test_every_builtin_site_declares_chapter_execution_policy() -> None:
    assert len(registry._PROFILE_MODULES) >= 38
    for domain, module in registry._PROFILE_MODULES:
        order = tuple(getattr(module, "CHAPTER_TRANSPORT_ORDER"))
        assert order, domain
        assert set(order) <= {"HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV"}, domain
        assert int(getattr(module, "CHAPTER_HTTP_TIMEOUT_SEC")) >= 3, domain
        assert int(getattr(module, "CHAPTER_BROWSER_TIMEOUT_SEC")) >= 5, domain
        low, high = getattr(module, "CHAPTER_PAGE_DELAY_RANGE")
        assert 0 <= float(low) <= float(high), domain


def test_site_owned_pagination_empty_result_blocks_generic_next_chapter_fallback() -> None:
    url = "https://www.qidiy.com/book/110839/52084016/2.html"
    plan = build_chapter_execution_plan(url)
    html = """
    <div id="content">正文二</div>
    <div class="section-opt"><a href="/book/110839/52084017.html">下一章</a></div>
    """

    assert plan.site.has_custom_chapter_pagination is True
    assert next_chapter_page_url(html, page_url=url, plan=plan) == ""


def test_site_owned_cleanup_runs_inside_generic_chapter_extractor() -> None:
    url = "https://www.qidiy.com/book/110839/52084016.html"
    plan = build_chapter_execution_plan(url)
    html = """
    <h1 class="title">第457章 人之长子（四）</h1>
    <div id="content">
      第457章 人之长子（四） (第1/2页)<br>
      正文一<br>
      （本章未完，请点击下一页继续阅读）
    </div>
    """

    page = extract_chapter_page(
        html,
        page_url=url,
        plan=plan,
        title_hint="第457章 人之长子（四）",
    )

    assert page.text == "正文一"


def test_transport_order_is_read_from_the_site_module(monkeypatch) -> None:
    runtime = get_site_runtime("https://twkan.com/txt/90008/51197462")
    assert runtime.module is not None
    monkeypatch.setattr(
        runtime.module,
        "CHAPTER_TRANSPORT_ORDER",
        ("BROWSER_NAV", "HTTP_DIRECT"),
    )

    plan = build_chapter_execution_plan("https://twkan.com/txt/90008/51197462")
    assert plan.transport_order == ("BROWSER_NAV", "HTTP_DIRECT")


def test_common_chapter_engine_contains_no_known_site_names() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "sources"
    generic_files = [
        root / "parsers" / "chapter_pipeline.py",
        root / "parsers" / "chapters.py",
        root / "parsers" / "http_transport.py",
        root / "parsers" / "chunked_parse_worker.py",
        root / "china" / "continuous.py",
    ]
    forbidden = ("101kks", "69shuba", "timotxt", "qidiy", "ixdzs8", "twbook", "twkan")

    for path in generic_files:
        text = path.read_text(encoding="utf-8").lower()
        for domain_fragment in forbidden:
            assert domain_fragment not in text, f"{domain_fragment} leaked into generic engine: {path}"
