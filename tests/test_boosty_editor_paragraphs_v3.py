"""Real Chromium against a local Editor.js-like fixture; never calls Boosty."""
from __future__ import annotations

import shutil

import pytest

from full_cycle_app.boosty.browser import (
    BoostyWebClient, BoostyDomError, BOOSTY_TITLE_SELECTOR,
    normalized_boosty_lines, editor_lines_match,
)
from full_cycle_app.boosty.builder import _html_to_plain_text


@pytest.fixture(scope="module")
def chrome_page():
    if not shutil.which("chromium"):
        pytest.skip("No local Chromium")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True,
                                             args=["--no-sandbox"])
        page = browser.new_page()
        page.set_content('''<!DOCTYPE html><html><head><style>
          .ce-paragraph { white-space: pre-wrap; min-height: 1em; }
          .ce-block { margin-bottom: 1px; }
        </style></head><body>
        <input data-test-id="TITLE" value="Полная книга(1)">
        <div data-test-id="RICHEDITOR:EDITOR_JS"><div class="codex-editor__redactor">
          <div class="ce-block"><div class="ce-paragraph" contenteditable="true"></div></div>
        </div></div>
        <script>
          document.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' || !event.target.closest('.ce-paragraph')) return;
            event.preventDefault();
            const oldBlock = event.target.closest('.ce-block');
            const next = oldBlock.cloneNode(true);
            const el = next.querySelector('.ce-paragraph');
            el.innerText = '';
            oldBlock.after(next);
            el.focus();
          });
        </script>
        </body></html>''')
        yield page
        browser.close()


def test_multiline_editor_creates_blocks_for_every_line_including_blank_lines(chrome_page):
    text = 'Глава 1. Начало\n\n— Привет!\n— Снова привет!\n\nГлава 2. Развязка\n\nПервый абзац.\nВторой абзац.'
    client = BoostyWebClient(chrome_page, creator_slug="ranobemen")
    client.set_body(text)
    assert editor_lines_match(normalized_boosty_lines(text), client._editor_blocks())
    client.validate_form(title="Полная книга(1)", body=text)


def test_linebreak_lost_in_editor_is_detected_before_publish(chrome_page):
    client = BoostyWebClient(chrome_page, creator_slug="ranobemen")
    text = 'Глава 1\n\n— Привет.\n— Ответ.'
    # Reset the fixture between runs, then corrupt one paragraph as a bad Boosty UI might.
    chrome_page.evaluate("""() => {
        const root=document.querySelector('.codex-editor__redactor');
        root.innerHTML='<div class="ce-block"><div class="ce-paragraph" contenteditable="true"></div></div>';
    }""")
    client.set_body(text)
    chrome_page.evaluate("""() => {
        const blocks=document.querySelectorAll('.ce-block');
        blocks[1].remove();
    }""")
    with pytest.raises(BoostyDomError, match="переносы строк"):
        client.validate_form(title="Полная книга(1)", body=text)


def test_html_source_keeps_inline_formatting_while_separating_paragraphs():
    html = '<p>Сначала <em>важное</em> слово!</p><p>Затем <strong>следующее</strong>.</p>'
    assert _html_to_plain_text(html) == 'Сначала важное слово!\n\nЗатем следующее.'
    assert _html_to_plain_text('<p>Один<br>Два</p>') == 'Один\nДва'


def test_whitespace_only_signature_no_longer_hides_lost_paragraphs():
    expected = normalized_boosty_lines('А\n\nБ')
    assert not editor_lines_match(expected, ['АБ'])
    assert not editor_lines_match(expected, ['А', 'Б'])
    assert editor_lines_match(expected, ['А', '', 'Б'])


def test_builder_recovers_paragraphs_from_html_when_plain_text_mirror_is_flat():
    from full_cycle_app.boosty.builder import build_chapter_block
    source = {
        "chapter_index": 1,
        "translated_text": "Глава 1. Начало\nПервая строка. Вторая строка.",
        "translated_html": "<h2>Глава 1. Начало</h2><p>Первая строка.</p><p>Вторая строка.</p>",
    }
    block = build_chapter_block(source, project_source_id=1)
    assert block.body == "Первая строка.\n\nВторая строка."
