from pathlib import Path
import zipfile

from full_cycle_app.translation.epub_bridge import build_source_epub, validate_source_epub, working_source_text


def test_epub_bridge_prefers_saved_edited_source_copy(tmp_path: Path) -> None:
    # Проверяет правило translator input: saved edited copy имеет приоритет над parser original.
    chapter = {
        "chapter_index": 1,
        "chapter_title": "第一章",
        "source_text": "原文",
        "edited_source_text": "人工修正版",
        "edited_at": "2026-08-13 10:00:00",
    }
    assert working_source_text(chapter) == "人工修正版"

    result = build_source_epub(project_title="测试", chapters=[chapter], output_path=tmp_path / "source.epub")
    assert result["chapter_paths"] == ["OEBPS/chapters/chapter_000001.xhtml"]
    with zipfile.ZipFile(result["epub_path"], "r") as archive:
        html = archive.read("OEBPS/chapters/chapter_000001.xhtml").decode("utf-8")
    assert "人工修正版" in html
    assert "原文" not in html


def test_epub_bridge_keeps_stable_db_chapter_identity(tmp_path: Path) -> None:
    # Проверяет deterministic internal paths и обратную карту chapter_index/source_hash для DB-import.
    chapters = [
        {"chapter_index": 7, "chapter_title": "七", "source_text": "文本七", "edited_at": ""},
        {"chapter_index": 8, "chapter_title": "八", "source_text": "文本八", "edited_at": ""},
    ]
    result = build_source_epub(project_title="测试", chapters=chapters, output_path=tmp_path / "source.epub")
    assert result["chapter_paths"] == [
        "OEBPS/chapters/chapter_000007.xhtml",
        "OEBPS/chapters/chapter_000008.xhtml",
    ]
    assert result["mapping"]["OEBPS/chapters/chapter_000007.xhtml"]["chapter_index"] == 7
    assert len(result["mapping"]["OEBPS/chapters/chapter_000007.xhtml"]["source_hash"]) == 64


def test_recovery_bridge_reuses_exact_epub_and_rejects_changed_source(tmp_path: Path) -> None:
    # Проверяет fail-closed source identity: recovery разрешён только пока DB-текст совпадает с checkpoint EPUB.
    chapters = [{"chapter_index": 1, "chapter_title": "一", "source_text": "原文", "edited_at": ""}]
    epub_path = tmp_path / "source.epub"
    built = build_source_epub(project_title="测试", chapters=chapters, output_path=epub_path)
    restored = validate_source_epub(epub_path=epub_path, chapters=chapters)
    assert restored["chapter_paths"] == built["chapter_paths"]
    assert restored["mapping"] == built["mapping"]

    changed = [{"chapter_index": 1, "chapter_title": "一", "source_text": "已修改", "edited_at": ""}]
    try:
        validate_source_epub(epub_path=epub_path, chapters=changed)
    except ValueError as exc:
        assert "Source-текст изменился после checkpoint" in str(exc)
    else:
        raise AssertionError("changed DB source was accepted for recovery")
