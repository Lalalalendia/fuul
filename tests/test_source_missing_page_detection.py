from full_cycle_app.sources.china.service import page_looks_missing, parse_book_page


def test_numeric_book_id_containing_404_is_not_a_missing_page() -> None:
    html = """
    <html><head><title>测试小说</title></head><body>
      <h1>测试小说</h1>
      <a href="/2404580687/1.html">第1章</a>
      <a href="/0404595507/2.html">第2章</a>
    </body></html>
    """

    assert page_looks_missing(html) is False
    parsed = parse_book_page(
        url="https://www.timotxt.com/2404580687",
        html_text=html,
        final_url="https://www.timotxt.com/2404580687",
    )
    assert parsed.exists is True
    assert parsed.cn_title == "测试小说"
    assert parsed.external_book_id == "2404580687"


def test_standalone_404_status_is_still_missing() -> None:
    assert page_looks_missing("<html><title>404 Not Found</title></html>") is True
    assert page_looks_missing("<html><body>Error 404</body></html>") is True
