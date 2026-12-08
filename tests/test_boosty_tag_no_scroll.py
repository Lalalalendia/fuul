"""Browser-level checks: optional Boosty tags cannot trap the publisher in scrolling."""
from __future__ import annotations

import shutil
import time

import pytest

from full_cycle_app.boosty.browser import BoostyWebClient


@pytest.fixture(scope="module")
def chromium_browser():
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        executable = shutil.which("chromium") or shutil.which("google-chrome")
        if not executable:
            pytest.skip("Chromium is not installed in this environment")
        try:
            browser = playwright.chromium.launch(
                headless=True, executable_path=executable, args=["--no-sandbox"]
            )
        except Exception as exc:
            pytest.skip(f"Chromium not runnable here: {exc}")
        try:
            yield browser
        finally:
            browser.close()


def test_tag_input_below_large_post_commits_once_no_js_scroll_loop(chromium_browser):
    page = chromium_browser.new_page()
    try:
        page.set_content('''
            <input data-test-id="TITLE" value="Полное название книги(22)">
            <div style="height:14000px;background:#eee">Huge editor content</div>
            <div class="tags">
              <h2>ТЕГИ ПОСТА</h2>
              <input placeholder="Введите теги через Enter (не более 10)" maxlength="40">
              <div id="chips"></div>
            </div>
            <script>
             window.scrollCalls = 0;
             const previousScrollTo = window.scrollTo;
             window.scrollTo = function() {window.scrollCalls++; return previousScrollTo.apply(this, arguments)};
             const field = document.querySelector('.tags input');
             field.addEventListener('keydown', e => {
               if(e.key === 'Enter') {
                 e.preventDefault();
                 const chip=document.createElement('span');
                 chip.textContent=field.value;
                 document.getElementById('chips').append(chip);
                 field.value='';
               }
             });
            </script>
        ''')
        output = []
        client = BoostyWebClient(page, creator_slug="ranobemen", status=output.append)
        full_title = "Очень длинная книга про приключения беззаботных героев большого мира"
        start = time.monotonic()
        applied = client.set_optional_tag(full_title)
        elapsed = time.monotonic()-start
        assert applied == full_title[:40].rstrip()
        assert page.locator("#chips span").all_inner_texts() == [applied]
        assert page.locator('[data-test-id="TITLE"]').input_value() == "Полное название книги(22)"
        assert page.evaluate("window.scrollCalls") == 0
        assert elapsed < 5.0
        assert any("только для тега" in message for message in output)
    finally:
        page.close()


def test_missing_tags_skipped_immediately_without_scrolling_or_touching_other_inputs(chromium_browser):
    page = chromium_browser.new_page()
    try:
        page.set_content('''
            <div style="height:16000px">Long story</div>
            <input id="another" maxlength="40" value="important">
            <script>
             window.scrollCalls = 0;
             const previousScrollTo = window.scrollTo;
             window.scrollTo = function() {window.scrollCalls++; return previousScrollTo.apply(this, arguments)};
            </script>
        ''')
        output = []
        client = BoostyWebClient(page, creator_slug="ranobemen", status=output.append)
        start = time.monotonic()
        assert client.set_optional_tag("Книга с длинным заголовком") is None
        assert time.monotonic()-start < 5.0
        assert page.locator("#another").input_value() == "important"
        assert page.evaluate("window.scrollCalls") == 0
        assert any("тег пропущен" in message for message in output)
    finally:
        page.close()


def test_rejected_tag_is_cleared_before_further_form_steps(chromium_browser):
    page = chromium_browser.new_page()
    try:
        page.set_content('''
            <input placeholder="Введите теги через Enter (не более 10)" maxlength="12">
            <script>
             document.querySelector('input').addEventListener('keydown', e => {
                 if(e.key==='Enter') {e.preventDefault()} // validation rejects tag
             });
            </script>
        ''')
        events=[]
        client=BoostyWebClient(page, creator_slug="ranobemen", status=events.append)
        assert client.set_optional_tag("Слишком длинное название книги") is None
        assert page.locator('input').input_value() == ""
        assert any("Перехожу к публикации без тега" in value for value in events)
    finally:
        page.close()
