from __future__ import annotations

import zipfile
from pathlib import Path

from full_cycle_app.sources.importers.files import (
    document_chapter_url,
    document_source_identity,
    remap_generated_epub_chapters_to_document,
)
from full_cycle_app.sources.importers.n21_documents import (
    convert_document_to_text,
    docx_bytes_to_text_fast,
    normalize_n21_full_translation_text,
    prepare_document_txt_for_wizard,
)


def _minimal_docx_bytes() -> bytes:
    import io

    document_xml = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>Глава 1</w:t></w:r></w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Ячейка A</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Ячейка B</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    <w:p><w:r><w:t>Текст главы.</w:t></w:r></w:p>
  </w:body>
</w:document>'''.encode('utf-8')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
    return out.getvalue()


def test_docx_fast_reader_keeps_paragraph_table_order() -> None:
    text = docx_bytes_to_text_fast(_minimal_docx_bytes())
    assert text.splitlines() == ["Глава 1", "Ячейка A\tЯчейка B", "Текст главы."]


def test_zip_docx_and_html_fb2_are_supported(tmp_path: Path) -> None:
    zip_path = tmp_path / "book.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("nested/book.docx", _minimal_docx_bytes())
    converted_zip = convert_document_to_text(zip_path)
    assert converted_zip.source_format == "ZIP/DOCX"
    assert converted_zip.embedded_name == "nested/book.docx"
    assert "Глава 1" in converted_zip.text

    html_path = tmp_path / "book.html"
    html_path.write_text("<h1>Глава 2</h1><script>trash()</script><p>Нормальный текст</p>", encoding="utf-8")
    converted_html = convert_document_to_text(html_path)
    assert "trash" not in converted_html.text
    assert "Глава 2" in converted_html.text
    assert "Нормальный текст" in converted_html.text

    fb2_path = tmp_path / "book.fb2"
    fb2_path.write_text(
        "<?xml version='1.0'?><FictionBook><body><section><title><p>Глава 3</p></title><p>FB2 текст</p></section></body><binary>junk</binary></FictionBook>",
        encoding="utf-8",
    )
    converted_fb2 = convert_document_to_text(fb2_path)
    assert "Глава 3" in converted_fb2.text
    assert "FB2 текст" in converted_fb2.text
    assert "junk" not in converted_fb2.text


def test_n21_full_translation_headers_are_normalized() -> None:
    source = """
==============================
ГЛАВА 1: Глава 416. Блуждающая Земля
Первый абзац.

==============================
ГЛАВА 2: Глава 417: Продолжение
Второй абзац.
"""
    normalized, changed = normalize_n21_full_translation_text(source)
    assert changed is True
    assert "ГЛАВА 1:" not in normalized
    assert "================" not in normalized
    assert "Глава 416. Блуждающая Земля" in normalized
    assert "Глава 417: Продолжение" in normalized


def test_prepare_txt_only_materializes_when_n21_normalization_is_needed(tmp_path: Path) -> None:
    plain = tmp_path / "plain.txt"
    plain.write_text("Глава 1\nТекст", encoding="utf-8")
    prepared, _converted, materialized = prepare_document_txt_for_wizard(plain, tmp_path / "out1")
    assert prepared == plain
    assert materialized is False

    legacy = tmp_path / "legacy.txt"
    legacy.write_text("==============================\nГЛАВА 1: Глава 99. Старый N21\nТекст", encoding="utf-8")
    prepared, _converted, materialized = prepare_document_txt_for_wizard(legacy, tmp_path / "out2")
    assert prepared != legacy
    assert materialized is True
    assert "Глава 99. Старый N21" in prepared.read_text(encoding="utf-8")


def test_document_identity_and_remap_bind_to_original_file(tmp_path: Path) -> None:
    source = tmp_path / "book.docx"
    source.write_bytes(_minimal_docx_bytes())
    identity = document_source_identity(source)
    assert identity["source_url"] == source.resolve().as_uri()
    assert identity["domain"] == "file"
    assert len(identity["external_book_id"]) == 20

    chapters = [{"chapter_index": 1, "chapter_url": "epub://temp/x", "internal_path": "OEBPS/ch1.xhtml"}]
    remapped = remap_generated_epub_chapters_to_document(chapters, source)
    assert remapped[0]["chapter_url"] == document_chapter_url(source, 1)
    assert remapped[0]["internal_path"] == ""
