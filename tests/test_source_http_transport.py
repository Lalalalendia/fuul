from full_cycle_app.sources.parsers import http_transport
from full_cycle_app.sources.parsers.http_transport import (
    BROWSER_FETCH,
    HTTP_DIRECT,
    SourceHttpTransport,
    browser_context_fetch,
    parse_chapter_html,
)


class _Response:
    status_code = 200
    url = "https://example.test/final"
    text = "<html><body>ok</body></html>"

    def raise_for_status(self) -> None:
        # Имитирует успешный requests response.
        return None


class _Session:
    def __init__(self):
        # Хранит headers как requests-compatible mutable mapping.
        self.headers = {}

    def get(self, url, **kwargs):
        # Возвращает deterministic HTTP response без сети.
        return _Response()

    def close(self) -> None:
        # Совместим с SourceHttpTransport.close().
        return None


class _BrowserResponse:
    status = 200
    url = "https://example.test/browser"

    def text(self):
        # Возвращает browser-context body.
        return "<html><body>browser</body></html>"


class _BrowserRequest:
    def get(self, url, **kwargs):
        # Имитирует Playwright BrowserContext.request.get().
        return _BrowserResponse()


class _BrowserSession:
    class _Context:
        request = _BrowserRequest()

    _ctx = _Context()


def test_http_direct_and_browser_fetch_have_distinct_transport_modes() -> None:
    # Защищает transport cascade identity без реального Chrome/Internet.
    direct = SourceHttpTransport(_Session()).fetch("https://example.test")
    browser = browser_context_fetch(_BrowserSession(), "https://example.test")
    assert direct.mode == HTTP_DIRECT
    assert browser.mode == BROWSER_FETCH
    assert direct.final_url.endswith("/final")
    assert browser.final_url.endswith("/browser")


def test_http_chapter_parser_reuses_content_and_remove_selectors() -> None:
    # Проверяет parity CSS extraction с donor: remove nodes удаляются, br превращается в newline.
    parsed = parse_chapter_html(
        '<div id="content">Первая строка<br>Вторая строка<div class="ad">РЕКЛАМА</div>' + "текст" * 10 + "</div>",
        title="Глава 1",
        url="https://example.test/1",
        selectors={"content_css": "#content", "remove_css": [".ad"]},
    )
    assert "РЕКЛАМА" not in parsed["text"]
    assert "Первая строка\nВторая строка" in parsed["text"]
    assert parsed["block"].startswith("=== Глава 1 ===")


def test_http_chapter_path_treats_min_length_as_warning_and_keeps_multipage_gate() -> None:
    # A short non-empty chapter is valid; min_text_len is only a quality warning threshold.
    selectors = {"content_css": "#content", "remove_css": [], "min_text_len": 120, "next_css": ["a.next"], "max_pages": 2}
    assert http_transport.chapter_requires_navigation(selectors) is True
    parsed = http_transport.parse_chapter_html(
        '<div id="content">short</div>',
        title="1",
        url="https://x/1",
        selectors={**selectors, "next_css": [], "max_pages": 1},
    )
    assert parsed["text"] == "short"
    assert parsed["warning"]


def test_http_chapter_path_still_rejects_empty_body() -> None:
    try:
        http_transport.parse_chapter_html(
            '<div id="content">   </div>',
            title="1",
            url="https://x/1",
            selectors={"content_css": "#content", "remove_css": [], "min_text_len": 600},
        )
    except ValueError:
        pass
    else:
        raise AssertionError("empty chapter body must still be rejected")
