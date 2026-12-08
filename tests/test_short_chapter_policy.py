import pytest

from full_cycle_app.sources.china import continuous
from full_cycle_app.sources.parsers.browser import page_has_nonempty_content
from full_cycle_app.sources.parsers.http_transport import parse_chapter_html
from full_cycle_app.sources.parsers.text_policy import configured_short_text_warning_len


@pytest.mark.parametrize("length", [1, 10, 40, 50])
def test_nonempty_short_http_chapters_are_accepted(length: int) -> None:
    text = "x" * length
    parsed = parse_chapter_html(
        f'<div id="content">{text}</div>',
        title="chapter",
        url="https://example.test/chapter",
        selectors={"content_css": "#content", "remove_css": [], "min_text_len": 600},
    )
    assert parsed["text"] == text
    assert parsed["warning"]


def test_explicit_zero_disables_short_text_warning_threshold() -> None:
    assert configured_short_text_warning_len({"min_text_len": 0}, default=200) == 0
    parsed = parse_chapter_html(
        '<div id="content">x</div>',
        title="chapter",
        url="https://example.test/chapter",
        selectors={"content_css": "#content", "remove_css": [], "min_text_len": 0},
    )
    assert parsed["warning"] == ""


class _Element:
    def __init__(self, text: str):
        self._text = text

    def inner_text(self) -> str:
        return self._text


class _ReadyPage:
    def __init__(self, text: str):
        self._element = _Element(text)

    def query_selector(self, css: str):
        return self._element if css == "#content" else None


def test_browser_ready_check_accepts_even_one_character() -> None:
    assert page_has_nonempty_content(_ReadyPage("x"), ["#content"]) is True
    assert page_has_nonempty_content(_ReadyPage("   "), ["#content"]) is False


class _ContinuousPage:
    def __init__(self, text: str):
        self._text = text

    def goto(self, url: str, **kwargs) -> None:
        return None

    def wait_for_selector(self, css: str, **kwargs) -> None:
        return None

    def content(self) -> str:
        return f'<html><body><div id="content">{self._text}</div></body></html>'


class _ExternalSession:
    def __init__(self, text: str):
        self.page = _ContinuousPage(text)


def test_browser_navigation_accepts_short_chapter_without_error(monkeypatch) -> None:
    logs: list[str] = []
    monkeypatch.setattr(continuous.time, "sleep", lambda _seconds: None)
    result = continuous.parse_china_text_continuous(
        entries=[{"chapter_title": "chapter", "chapter_url": "https://example.test/1"}],
        selectors={"content_css": "#content", "remove_css": [], "min_text_len": 600},
        external_session=_ExternalSession("x" * 40),
        stop_flag=lambda: False,
        log_fn=logs.append,
        progress_fn=None,
    )
    assert result["error_count"] == 0
    assert len(result["pages"]) == 1
    assert "x" * 40 in result["pages"][0]
    assert any("SHORT" in line or "short" in line.lower() for line in logs)


class _ShortTransport:
    def fetch(self, url: str, *, timeout_sec: int = 20):
        from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, SourceFetchResult

        text = "x" * 40
        return SourceFetchResult(
            html=f'<div id="content">{text}</div>',
            final_url=url,
            mode=HTTP_DIRECT,
        )


def test_http_first_chunk_keeps_short_chapter_and_logs_warning() -> None:
    from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, fetch_chunk_without_navigation

    logs: list[str] = []
    pages, removed = fetch_chunk_without_navigation(
        [{"chapter_title": "chapter", "chapter_url": "https://example.test/1"}],
        selectors={"content_css": "#content", "remove_css": [], "min_text_len": 600},
        mode=HTTP_DIRECT,
        http_transport=_ShortTransport(),
        log_fn=logs.append,
    )
    assert len(pages) == 1
    assert removed == 0
    assert "x" * 40 in pages[0]
    assert any("short chapter accepted" in line.lower() for line in logs)
