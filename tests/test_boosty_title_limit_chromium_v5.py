"""Local Chromium smoke tests of the actual Playwright title input behavior."""
from __future__ import annotations

from pathlib import Path

import pytest

from full_cycle_app.boosty.browser import BOOSTY_TITLE_SELECTOR, BoostyWebClient, _utf16_units


@pytest.fixture(scope="module")
def chromium_page():
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
        except Exception as exc:
            pytest.skip(f"Chromium not available: {exc}")
        try:
            page = browser.new_page()
            yield page
        finally:
            browser.close()


def test_dom_maxlength_does_not_cut_part_number(chromium_page):
    page = chromium_page
    page.set_content('<input data-test-id="TITLE" maxlength="36" />')
    client = BoostyWebClient(page, creator_slug="author")
    actual = client.set_title("POV статиста: Моя одержимая невеста злодейка финальный босс игры(123)")
    assert actual.endswith("(123)")
    assert _utf16_units(actual) <= 36
    assert page.locator(BOOSTY_TITLE_SELECTOR).input_value() == actual


def test_react_like_silent_truncation_is_rewritten_with_the_part_number(chromium_page):
    page = chromium_page
    page.set_content('''
    <input data-test-id="TITLE" />
    <script>
      const input = document.querySelector('input');
      input.addEventListener('input', () => {
        if (input.value.length > 31) input.value = input.value.slice(0,31);
      });
    </script>
    ''')
    client = BoostyWebClient(page, creator_slug="author")
    title = "Книга с очень длинным названием, которая публикуется частями(75)"
    actual = client.set_title(title)
    assert actual.endswith("(75)")
    assert actual != title
    assert page.locator(BOOSTY_TITLE_SELECTOR).input_value() == actual
