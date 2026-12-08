from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.parsers.chapter_pipeline import build_chapter_execution_plan
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import extract_profile_toc_entries, get_site_parser_profile
from full_cycle_app.sources.parsers.builtin_sites.registry import legacy_unsupported_domains


def test_101kanshu_is_active_builtin_not_legacy() -> None:
    profile = get_site_parser_profile("101kanshu.com")
    assert profile is not None
    assert profile.enabled is True
    assert "101kanshu.com" not in legacy_unsupported_domains()


def test_101kanshu_profile_matches_ajax_family_contract() -> None:
    profile = get_site_parser_profile("https://101kanshu.com/book/25538.html")
    assert profile is not None
    assert profile.extract_book_id("https://101kanshu.com/book/25538.html") == "25538"
    assert profile.book_url_template == "https://101kanshu.com/book/{id}.html"
    assert profile.toc_url_template == "https://101kanshu.com/ajax_novels/chapterlist/{id}.html"
    assert profile.format_toc_url("25538") == "https://101kanshu.com/ajax_novels/chapterlist/25538.html"
    assert profile.chapter_content_css == ["#txtcontent"]
    assert profile.chapter_next_css == []
    assert profile.max_pages == 1


def test_101kanshu_request_is_accepted(tmp_path: Path) -> None:
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url="https://101kanshu.com/book/25538.html",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.external_book_id == "25538"
    assert request.canonical_book_url == "https://101kanshu.com/book/25538.html"
    assert request.scan_payload()["url_template"] == "https://101kanshu.com/book/{id}.html"


def test_101kanshu_ajax_toc_keeps_only_txt_chapters() -> None:
    profile = get_site_parser_profile("101kanshu.com")
    assert profile is not None
    html = """
    <ul>
      <li><a href="/txt/25538/15019161.html">第56章 這次，天真的塌了</a></li>
      <li><a href="/txt/25538/15019162.html">第57章 下一章</a></li>
      <li><a href="/book/999.html">另一本文</a></li>
    </ul>
    """
    rows = extract_profile_toc_entries(
        html,
        base_url=profile.format_toc_url("25538"),
        selectors=profile.toc_link_css,
    )
    assert rows == [
        {"title": "第56章 這次，天真的塌了", "url": "https://101kanshu.com/txt/25538/15019161.html"},
        {"title": "第57章 下一章", "url": "https://101kanshu.com/txt/25538/15019162.html"},
    ]


def test_101kanshu_uses_content_first_verification_logic() -> None:
    url = "https://101kanshu.com/txt/25538/15019161.html"
    plan = build_chapter_execution_plan(url)
    body = "正文" * 200
    html = f"<html><script>provider='cloudflare'</script><div id='txtcontent'>{body}</div></html>"

    assert plan.site.domain == "101kanshu.com"
    assert plan.transport_order == ("BROWSER_NAV",)
    assert plan.site.looks_like_verification(html, page_title="第56章", page_url=url) is False
