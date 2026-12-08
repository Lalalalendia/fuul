from full_cycle_app.sources.parsers.chapter_storage import unpack_page


def test_parser_removes_exact_title_repeated_as_first_body_line() -> None:
    # Проверяет удаление заголовка, который сайт продублировал внутри текста главы.
    parsed = unpack_page("=== 第25章 测试 ===\n\n第25章 测试\n正文第一段\n正文第二段\n")

    assert parsed["title"] == "第25章 测试"
    assert parsed["text"] == "正文第一段\n正文第二段"


def test_parser_title_dedup_normalizes_unicode_case_and_whitespace() -> None:
    # Проверяет безопасную NFKC/space нормализацию exact-заголовка перед удалением.
    parsed = unpack_page("=== Chapter １２ Test ===\n\n  chapter 12   test  \nBody\n")

    assert parsed["text"] == "Body"


def test_parser_does_not_remove_similar_first_sentence() -> None:
    # Проверяет, что похожее начало обычного текста не удаляется по substring/fuzzy совпадению.
    parsed = unpack_page("=== 第25章 测试 ===\n\n第25章 测试之后发生了很多事。\n正文\n")

    assert parsed["text"].startswith("第25章 测试之后")
