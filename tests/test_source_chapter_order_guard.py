from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.chapter_order import (
    analyze_numbered_chapter_sequence,
    canonicalize_numbered_chapter_sequence,
    source_sequence_error,
)
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.importers.files import inspect_epub_chapters, load_epub_chapters
from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart
from full_cycle_app.translation.gemini.utils.epub_tools import EpubCreator


def _titles(numbers: list[int]) -> list[dict]:
    return [
        {"chapter_index": position, "chapter_title": f"第{number}章 标题{number}"}
        for position, number in enumerate(numbers, start=1)
    ]


def test_screenshot_style_permutation_is_high_confidence_and_canonicalized() -> None:
    rows = [
        {"title": f"第{number}章 标题{number}", "url": f"https://example.test/{number}"}
        for number in [53, 54, 55, 56, 57, 58, 61, 62, 63, 64, 59, 60, 65]
    ]

    ordered, analysis = canonicalize_numbered_chapter_sequence(rows)

    assert analysis.has_high_confidence_order_violation is True
    assert analysis.safe_reorder is True
    assert [extract_chapter_number_smart(item["title"]) for item in ordered] == list(range(53, 66))


def test_translation_preflight_blocks_unique_inversion_even_for_gapped_saved_subset() -> None:
    rows = _titles([58, 61, 62, 63, 64, 59, 60, 65])

    analysis = analyze_numbered_chapter_sequence(rows)
    message = source_sequence_error(rows)

    assert analysis.has_high_confidence_order_violation is True
    assert analysis.is_contiguous is True
    assert message
    assert "#2->глава 61" in message
    assert "Перевод остановлен" in message


def test_ambiguous_volume_reset_duplicate_and_mixed_titles_are_never_reordered_or_blocked() -> None:
    cases = [
        [
            {"title": "第1章 A"},
            {"title": "第2章 B"},
            {"title": "第1章 C"},
            {"title": "第2章 D"},
        ],
        [
            {"title": "第1章 A"},
            {"title": "番外篇"},
            {"title": "第2章 B"},
        ],
        [
            {"title": "第1章 A"},
            {"title": "第4章 D"},
            {"title": "第2章 B"},
        ],
    ]

    # Duplicate/reset and mixed numbering are ambiguous. A unique gapped inversion is safe to block
    # at translation preflight, but not safe to auto-reorder at ingestion.
    duplicate_rows, mixed_rows, gapped_rows = cases
    for rows in (duplicate_rows, mixed_rows):
        ordered, analysis = canonicalize_numbered_chapter_sequence(rows)
        assert ordered == rows
        assert analysis.safe_reorder is False
        assert source_sequence_error(rows) == ""

    ordered, analysis = canonicalize_numbered_chapter_sequence(gapped_rows)
    assert ordered == gapped_rows
    assert analysis.safe_reorder is False
    assert analysis.has_high_confidence_order_violation is True
    assert source_sequence_error(gapped_rows)


def test_web_toc_persistence_repairs_only_provable_contiguous_permutation(tmp_path: Path) -> None:
    db = ChineseProjectsDatabase(tmp_path / "source.sqlite3")
    try:
        book_id, _created = db.upsert_book_with_source(
            cn_title="测试书",
            title_normalized="测试书",
            domain="example.test",
            book_url="https://example.test/book/1",
            external_book_id="1",
            chapter_count=6,
        )
        db.replace_book_toc_entries(
            book_id=book_id,
            source_url="https://example.test/book/1",
            entries=[
                {"title": f"第{number}章 标题{number}", "url": f"https://example.test/{number}"}
                for number in [1, 2, 5, 6, 3, 4]
            ],
        )

        stored = db.get_book_toc_entries(book_id)
        assert [int(item["chapter_index"]) for item in stored] == [1, 2, 3, 4, 5, 6]
        assert [extract_chapter_number_smart(item["chapter_title"]) for item in stored] == [1, 2, 3, 4, 5, 6]
        assert [item["chapter_url"] for item in stored] == [f"https://example.test/{number}" for number in range(1, 7)]
    finally:
        db.close()


def test_epub_import_repairs_misordered_spine_before_assigning_internal_indexes(tmp_path: Path) -> None:
    epub_path = tmp_path / "misordered.epub"
    creator = EpubCreator("测试书", language="zh")
    for number in [1, 3, 4, 2]:
        creator.add_chapter(
            f"Text/ch{number}.xhtml",
            (
                "<?xml version='1.0' encoding='utf-8'?>"
                "<html xmlns='http://www.w3.org/1999/xhtml'><head>"
                f"<title>第{number}章 标题{number}</title></head><body>"
                f"<h1>第{number}章 标题{number}</h1><p>正文{number}</p></body></html>"
            ),
            f"第{number}章 标题{number}",
        )
    creator.create_epub(str(epub_path))

    candidates = inspect_epub_chapters(epub_path)
    assert [extract_chapter_number_smart(item.title) for item in candidates] == [1, 2, 3, 4]

    chapters = load_epub_chapters(epub_path, [item.internal_path for item in candidates])
    assert [item["chapter_index"] for item in chapters] == [1, 2, 3, 4]
    assert [extract_chapter_number_smart(item["chapter_title"]) for item in chapters] == [1, 2, 3, 4]
    assert [item["source_text"] for item in chapters] == ["正文1", "正文2", "正文3", "正文4"]


def test_translation_lifecycle_blocks_bad_source_order_before_building_session_epub() -> None:
    from source_contracts import read_feature_source

    lifecycle = read_feature_source(Path("src/full_cycle_app/translation/lifecycle.py"))
    prepare = lifecycle.split("def _prepare_source_epub", 1)[1].split("def _translation_progress_snapshot", 1)[0]
    assert "list_source_chapter_summaries" in prepare
    assert "source_sequence_error(book_chapters)" in prepare
    assert prepare.index("source_sequence_error(book_chapters)") < prepare.index("build_source_epub(")
