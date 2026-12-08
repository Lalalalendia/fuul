"""Regression for the four ``dl.info`` lists in the real 2026 Rulate sidebar.

The fixture is a reduced, anonymous representation of the user-provided HTML.
No private site data, cookies, or authorization tokens are bundled with it.
"""
from __future__ import annotations

import shutil

import pytest
from bs4 import BeautifulSoup

from full_cycle_app.rulate.book_snapshot import (
    _book_detail_tables,
    collect_rulate_book_page_snapshot,
    extract_rulate_bookmark_count_from_html,
)
from full_cycle_app.rulate.bookmark_monitor import (
    _BOOKMARK_TEXT_JS,
    record_bookmark_from_html,
    record_bookmark_from_page,
)
from full_cycle_app.storage.store import ProjectStore

BOOK_URL = "https://tl.rulate.ru/book/261513"


def real_sidebar_layout(value="6 чел. (в избранном - 0)", *, fake_ad=False):
    fake = (
        '<aside class="ads"><dl class="info"><dt>В закладках:</dt>'
        '<dd><a id="bookmark_stat">999 чел.</a></dd></dl></aside>'
        if fake_ad else ""
    )
    # Same parent/child structure as the actual HTML (article in span8, four
    # separate dl.info lists inside sibling span4.sr).
    return f"""<html lang="ru"><body>
    {fake}
    <div class="container"><div class="row">
      <section class="span8"><article itemscope itemtype="https://schema.org/Product">
        <h1>Sample book</h1><div id="Info"><div class="images"><img src="/i/book/1.jpg"></div></div>
      </article></section>
      <div class="span4 sr">
        <div class="tools"><dl class="info"><dd>2</dd><dd>1</dd></dl></div>
        <div class="tools"><dl class="info">
           <dt>Состояние перевода:</dt><dd>В работе</dd>
           <dt>Перевод:</dt><dd>текст с китайского на русский</dd>
           <dt>Модерация:</dt><dd>одобрена</dd>
           <dt>В закладках:</dt><dd><a href="#" id="bookmark_stat">{value}</a>
              <div class="bookmark-result" style="display:none"></div>
              <script>var irrelevant = 12345;</script></dd>
           <dt>Просмотров:</dt><dd>242</dd>
        </dl></div>
        <div class="tools"><dl class="info"><dt>Цена за главу:</dt><dd>6</dd></dl></div>
        <div class="tools"><dl class="info"></dl></div>
      </div>
    </div></div>
    <div class="row-books-swiper"><dl class="info"><dt>В закладках:</dt>
    <dd>400 чел.</dd></dl></div></body></html>"""


def test_four_sidebar_tables_are_scoped_to_current_book():
    html = real_sidebar_layout(fake_ad=True)
    selected = _book_detail_tables(BeautifulSoup(html, "html.parser"))
    assert len(selected) == 4
    assert extract_rulate_bookmark_count_from_html(html) == 6
    assert extract_rulate_bookmark_count_from_html(real_sidebar_layout("0 чел. (в избранном - 17)")) == 0
    assert extract_rulate_bookmark_count_from_html(real_sidebar_layout("1 234 чел. (в избранном - 0)")) == 1234
    assert extract_rulate_bookmark_count_from_html(real_sidebar_layout("неизвестно")) is None


def test_html_capture_writes_to_project_and_main_list(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="test_account", site_user_id=65222)
        pid = store.add_project(
            account_id=aid, rulate_book_id=261513,
            rulate_url=BOOK_URL, title_ru="Sample book",
        )
        assert record_bookmark_from_html(BOOK_URL, real_sidebar_layout(), store=store) == 6
        assert store.get_project(pid)["rulate_bookmark_count"] == 6
        assert store.get_project_list_row(pid)["rulate_bookmark_count"] == 6
        assert store.list_projects(aid)[0]["rulate_bookmark_count"] == 6
        assert record_bookmark_from_html(BOOK_URL, real_sidebar_layout("0 чел."), store=store) == 0
        assert store.get_project(pid)["rulate_bookmark_count"] == 0
        # No data must never become an accidental zero.
        assert record_bookmark_from_html(BOOK_URL, real_sidebar_layout("неизвестно"), store=store) is None
        assert store.get_project(pid)["rulate_bookmark_count"] == 0
    finally:
        store.close()


def test_real_chromium_side_panel_capture_and_snapshot(tmp_path):
    """Execute the actual JavaScript on the same layout as the user's page."""
    exe = shutil.which("chromium") or shutil.which("google-chrome")
    if not exe:
        pytest.skip("Requires a locally installed Chromium")
    from playwright.sync_api import sync_playwright

    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="test_account", site_user_id=65222)
        pid = store.add_project(
            account_id=aid, rulate_book_id=261513,
            rulate_url=BOOK_URL, title_ru="Sample book",
        )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=exe, headless=True, args=["--no-sandbox"]
            )
            try:
                context = browser.new_context()
                context.route("**/*", lambda route: route.abort())
                page = context.new_page()
                # A local, network-free DOM. Production's canonical URL is
                # emulated by this thin wrapper around the actual browser page.
                page.set_content(real_sidebar_layout(fake_ad=True), wait_until="domcontentloaded")
                assert page.evaluate(_BOOKMARK_TEXT_JS) == "6 чел. (в избранном - 0)"
                class CanonicalPage:
                    url = BOOK_URL
                    def evaluate(self, js):
                        return page.evaluate(js)
                    def content(self):
                        return page.content()
                assert record_bookmark_from_page(CanonicalPage(), BOOK_URL, store=store) == 6
                assert store.get_project(pid)["rulate_bookmark_count"] == 6
                snapshot = collect_rulate_book_page_snapshot(page)
                assert snapshot["bookmarkCount"] == 6
                assert snapshot["siteStatus"] == "В работе"
                assert snapshot["bookDetected"] is True
                context.close()
            finally:
                browser.close()
    finally:
        store.close()
