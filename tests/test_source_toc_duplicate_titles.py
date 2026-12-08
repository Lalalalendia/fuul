from full_cycle_app.sources.parsers.toc_quality import analyze_source_toc_titles, normalize_source_toc_title


def test_source_toc_duplicate_titles_are_detected_without_dropping_rows() -> None:
    # Проверяет, что одинаковые названия помечаются, но обе реальные главы остаются в TOC.
    entries = [
        {"chapter_index": 25, "chapter_title": "第25章 同一个标题", "chapter_url": "https://example/p25.html"},
        {"chapter_index": 26, "chapter_title": "第25章 同一个标题", "chapter_url": "https://example/p26.html"},
        {"chapter_index": 27, "chapter_title": "第27章 Другой заголовок", "chapter_url": "https://example/p27.html"},
    ]

    result = analyze_source_toc_titles(entries)

    assert len(result["entries"]) == 3
    assert result["issue_count"] == 1
    assert result["affected_rows"] == 2
    assert result["issues"][0]["chapter_indexes"] == [25, 26]
    assert result["entries"][0]["duplicate_title_group"] == [25, 26]
    assert result["entries"][1]["duplicate_title_group"] == [25, 26]
    assert "duplicate_title_issue" not in result["entries"][2]


def test_source_toc_duplicate_title_normalization_ignores_unicode_case_and_spacing_noise() -> None:
    # Проверяет устойчивость точной проверки дублей к Unicode, регистру и лишним пробелам.
    assert normalize_source_toc_title("  Chapter   10： Test  ") == normalize_source_toc_title("chapter 10: test")

    result = analyze_source_toc_titles([
        {"chapter_index": 10, "chapter_title": "  Chapter   10： Test  "},
        {"chapter_index": 11, "chapter_title": "chapter 10: test"},
    ])

    assert result["issue_count"] == 1
    assert result["affected_rows"] == 2


def test_source_toc_similar_titles_with_different_chapter_numbers_are_not_duplicates() -> None:
    # Проверяет, что нормальные разные номера глав не склеиваются по похожему текстовому хвосту.
    result = analyze_source_toc_titles([
        {"chapter_index": 3, "chapter_title": "第3章 珞珈：我怎么成鼓励他的了？"},
        {"chapter_index": 7, "chapter_title": "第7章 珞珈：我怎么成鼓励他的了？"},
    ])

    assert result["issue_count"] == 0
    assert result["affected_rows"] == 0


def test_replace_book_toc_entries_clears_old_source_urls(tmp_path):
    from full_cycle_app.sources.china.repository import ChineseProjectsDatabase

    db = ChineseProjectsDatabase(tmp_path / "test.db")
    try:
        book_id, _created = db.upsert_book_with_source(
            cn_title="Test Book",
            title_normalized="testbook",
            domain="101kks.com",
            book_url="https://101kks.com/book/2873.html",
            external_book_id="2873",
            chapter_count=2,
        )

        # First scan stored TOC entries using main book page as source_url
        db.replace_book_toc_entries(
            book_id=book_id,
            source_url="https://101kks.com/book/2873.html",
            entries=[
                {"title": "第1章", "url": "https://101kks.com/txt/2873/1.html"},
                {"title": "第2章", "url": "https://101kks.com/txt/2873/2.html"},
            ],
        )
        assert len(db.get_book_toc_entries(book_id)) == 2

        # Second scan stored TOC entries using AJAX URL as source_url
        db.replace_book_toc_entries(
            book_id=book_id,
            source_url="https://101kks.com/ajax_novels/chapterlist/2873.html",
            entries=[
                {"title": "第1章", "url": "https://101kks.com/txt/2873/1.html"},
                {"title": "第2章", "url": "https://101kks.com/txt/2873/2.html"},
            ],
        )

        # Must return exactly 2 chapters without duplicating rows
        toc = db.get_book_toc_entries(book_id)
        assert len(toc) == 2
        assert [e["chapter_url"] for e in toc] == [
            "https://101kks.com/txt/2873/1.html",
            "https://101kks.com/txt/2873/2.html",
        ]
    finally:
        db.close()

