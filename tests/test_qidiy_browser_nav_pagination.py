from full_cycle_app.sources.china.continuous import parse_china_text_continuous


class _FakePage:
    def __init__(self) -> None:
        self.current_url = ""
        self.visited: list[str] = []

    def goto(self, url: str, *, timeout: int, wait_until: str) -> None:
        assert timeout == 30000
        assert wait_until == "commit"
        self.current_url = url
        self.visited.append(url)

    def wait_for_selector(self, selector: str, *, timeout: int) -> None:
        assert selector == "#content"
        assert timeout == 5000

    def content(self) -> str:
        if self.current_url == "https://www.qidiy.com/book/110839/52058864.html":
            return """
            <html><body>
              <div id="content">
                第456章 人之长子（三） (第1/2页)<br>
                第一页正文<br>
                （本章未完，请点击下一页继续阅读）
              </div>
              <div class="section-opt">
                <a href="/book/110839/52058863.html">上一章</a>
                <a href="/book/110839/">章节列表</a>
                <a href="/book/110839/52058864/2.html">下一页</a>
              </div>
            </body></html>
            """
        if self.current_url == "https://www.qidiy.com/book/110839/52058864/2.html":
            return """
            <html><body>
              <div id="content">
                第456章 人之长子（三） (第2/2页)<br>
                第二页正文
              </div>
              <div class="section-opt">
                <a href="/book/110839/52058863.html">上一章</a>
                <a href="/book/110839/">章节列表</a>
                <a href="/book/110839/52084016.html">下一章</a>
              </div>
            </body></html>
            """
        raise AssertionError(f"unexpected page: {self.current_url}")


class _FakeExternalSession:
    def __init__(self) -> None:
        self.page = _FakePage()


def test_qidiy_browser_nav_fallback_joins_fractional_pages(monkeypatch) -> None:
    monkeypatch.setattr("full_cycle_app.sources.china.continuous.time.sleep", lambda _seconds: None)
    session = _FakeExternalSession()

    result = parse_china_text_continuous(
        entries=[
            {
                "chapter_index": 456,
                "chapter_title": "第456章 人之长子（三）",
                "chapter_url": "https://www.qidiy.com/book/110839/52058864.html",
            }
        ],
        selectors={
            "content_css": ["#content"],
            "remove_css": ["script", "style", "noscript"],
            "min_text_len": 0,
            "max_pages": 20,
        },
        external_session=session,
        stop_flag=lambda: False,
        log_fn=lambda _message: None,
    )

    assert result["error_count"] == 0
    assert len(result["pages"]) == 1
    block = result["pages"][0]
    assert "第一页正文" in block
    assert "第二页正文" in block
    assert "第1/2页" not in block
    assert "第2/2页" not in block
    assert "本章未完" not in block
    assert "下一章" not in block
    assert session.page.visited == [
        "https://www.qidiy.com/book/110839/52058864.html",
        "https://www.qidiy.com/book/110839/52058864/2.html",
    ]
