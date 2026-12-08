"""FictionZone parser contract, modelled on a browser-saved Nuxt page.

These tests are self-contained: no connection to FictionZone, login, or CAPTCHA
is required, and no chapter text from the supplied novel is redistributed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    chapter_html_is_usable,
    extract_chapter_page,
)
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime

SLUG = "american-horror-the-opening-battle-with-jason-my-silver-is-super"
BOOK = f"https://fictionzone.net/novel/{SLUG}"
CHAPTER = f"{BOOK}/5266905"


def _catalog_html(count: int = 239) -> str:
    """Emit the same indexed Nuxt catalogue shape as the user's saved HTML."""
    payload: list = []

    def add(value):
        payload.append(value)
        return len(payload) - 1

    chapter_refs = []
    for n in range(1, count + 1):
        chapter_id = add(str(5266143 + n))
        title = add(f"Chapter {n}: Fixture chapter title {n}")
        number = add(n + 1)  # FictionZone chapter_number is offset from title.
        status = add("unlocked")
        chapter_refs.append(add({
            "chapter_id": chapter_id,
            "title": title,
            "chapter_number": number,
            "status": status,
        }))
    refs = add(chapter_refs)
    chapters = add({"chapters": refs})
    cache = add({"list": chapters})
    add({f"api-session:0:novel-chapters-{SLUG}": cache})
    return (
        "<html><head><title>Fixture book - FictionZone</title></head><body>"
        "<h1 class='novel-title'>Fixture book</h1>"
        f"<div class='chapter-list'><p class='chapter-count'>{count} chapters available</p></div>"
        "<script src='/assets/cloudflare-example.js'></script>"
        f"<script type='application/json' id='__NUXT_DATA__'>{json.dumps(payload)}</script>"
        "</body></html>"
    )


def _chapter_html(*, truncated: bool = False) -> str:
    guard = (
        "<div class='content-truncated-overlay'><div class='login-prompt'>"
        "Login to access the full chapter content</div></div>"
        if truncated else ""
    )
    return (
        "<html><head><title>Chapter 221</title></head><body>"
        "<article class='chapter-article'>"
        "<h1 class='chapter-article-title'>Chapter 221: Fixture</h1>"
        "<div class='chapter-text'><div class='chapter-content-refresh__body'>"
        "<p>Paragraph one, with sufficient text to check that the actual "
        "body is saved separately from navigation and page chrome.</p>"
        "<p>Paragraph two, retaining a distinct paragraph boundary "
        "instead of merging all sentences into one large block.</p>"
        "</div></div></article>"
        f"{guard}"
        "</body></html>"
    )


def test_fictionzone_requires_real_browser_for_catalog_and_chapters() -> None:
    site = get_site_runtime(BOOK)
    assert site.profile is not None
    assert site.profile.extract_book_id(CHAPTER) == SLUG
    assert site.profile.format_book_url(SLUG) == BOOK
    assert site.catalog_transport_order() == ("BROWSER_NAV",)
    assert site.chapter_transport_order(requested_mode="auto") == ("BROWSER_NAV",)
    assert site.chapter_transport_order(requested_mode="external_chrome") == ("BROWSER_NAV",)
    assert site.chapter_verification_policy() == "wait"
    assert site.chapter_verification_timeout_sec() >= 120
    assert build_chapter_execution_plan(CHAPTER).selectors.max_pages == 1


def test_nuxt_catalogue_exposes_all_239_chapters_without_dom_links() -> None:
    html = _catalog_html()
    site = get_site_runtime(BOOK)
    parsed = parse_book_page(url=BOOK, html_text=html)
    assert parsed.exists
    assert parsed.cn_title == "Fixture book"
    assert parsed.chapter_count == 239
    assert parsed.external_book_id == SLUG
    assert site.looks_like_verification(html, page_url=BOOK) is False
    rows = site.extract_toc_entries(html, base_url=BOOK, book_id=SLUG, max_items=5000)
    assert len(rows) == 239
    assert rows[0]["num"] == 1
    assert rows[220]["num"] == 221
    assert rows[-1]["num"] == 239
    assert rows[220]["url"].endswith("/5266364")
    assert len({item["url"] for item in rows}) == 239
    assert site.browser_readiness(object(), page_url=BOOK, html_text=html).ready is True


def test_fictionzone_challenge_must_be_cleared_by_user() -> None:
    site = get_site_runtime(BOOK)
    challenge = "<html><head><title>Just a moment...</title></head><body>Verify you are human</body></html>"
    assert site.looks_like_verification(challenge, page_url=BOOK) is True
    assert site.browser_readiness(object(), page_url=BOOK, html_text=challenge).ready is False
    assert site.extract_toc_entries(challenge, base_url=BOOK, book_id=SLUG) == []


def test_fictionzone_rejects_truncated_login_preview() -> None:
    plan = build_chapter_execution_plan(CHAPTER)
    html = _chapter_html(truncated=True)
    assert chapter_html_is_usable(html, page_url=CHAPTER, plan=plan) is False
    assert plan.site.chapter_browser_readiness(
        object(), page_url=CHAPTER, html_text=html, content_css=plan.selectors.content_css
    ).ready is False
    with pytest.raises(ValueError, match="требуется вход"):
        extract_chapter_page(html, page_url=CHAPTER, plan=plan)


def test_fictionzone_extracts_paragraphs_after_user_has_access() -> None:
    plan = build_chapter_execution_plan(CHAPTER)
    html = _chapter_html()
    assert chapter_html_is_usable(html, page_url=CHAPTER, plan=plan) is True
    assert plan.site.chapter_browser_readiness(
        object(), page_url=CHAPTER, html_text=html, content_css=plan.selectors.content_css
    ).ready is True
    parsed = extract_chapter_page(html, page_url=CHAPTER, plan=plan)
    assert parsed.page_title == "Chapter 221: Fixture"
    assert "Paragraph one" in parsed.text and "Paragraph two" in parsed.text
    assert "\n\n" in parsed.text
    assert "Login to access" not in parsed.text


def test_fictionzone_incomplete_nuxt_catalog_is_not_guessed_from_latest_link() -> None:
    site = get_site_runtime(BOOK)
    html = (
        "<html><body><h1 class='novel-title'>Fixture</h1>"
        f"<a class='latest-chapter-title' href='{CHAPTER}'>Latest Chapter</a>"
        "</body></html>"
    )
    assert site.extract_toc_entries(html, base_url=BOOK, book_id=SLUG) == []
    assert site.browser_readiness(object(), page_url=BOOK, html_text=html).ready is False


def test_manual_toc_collector_respects_navigation_only_policy(monkeypatch, tmp_path: Path) -> None:
    from full_cycle_app.sources.parsers import toc

    opened: list[str] = []
    html = _catalog_html(2)

    class FakePage:
        def content(self):
            return html

    class FakeBrowser:
        def __init__(self, **kwargs):
            assert kwargs["headless"] is False
            self.page = FakePage()
        def start(self, ui_log_fn=None):
            opened.append("browser")
        def goto_get_html_wait(self, url, ui_log_fn, css, **kwargs):
            opened.append(url)
        def close(self):
            opened.append("close")

    def forbid_http():
        raise AssertionError("Navigation-only FictionZone must never initiate HTTP transport")

    monkeypatch.setattr(toc, "PlaywrightSession", FakeBrowser)
    monkeypatch.setattr(toc, "make_session", forbid_http)
    rows = toc.collect_toc_entries(
        BOOK, ["a.latest-chapter-title[href]"], profile_dir=str(tmp_path), fetch_mode="auto", max_items=5000
    )
    assert len(rows) == 2
    assert opened == ["browser", BOOK, "close"]


def test_source_request_chooses_browser_for_fictionzone_slug(tmp_path: Path) -> None:
    from full_cycle_app.sources.parsers.request import SourceParseRequest

    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(BOOK, chrome_exe=str(chrome), profile_dir=str(tmp_path / "profile")).validate()
    payload = request.scan_payload()
    assert payload["external_book_id"] == SLUG
    assert payload["url_template"] == f"https://fictionzone.net/novel/{{id}}"
    assert payload["fetch_mode"] == "external_chrome"
    assert "id_from" not in payload
    assert "id_to" not in payload
