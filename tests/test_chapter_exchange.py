from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from full_cycle_app.projects.chapter_exchange import (
    KIND_SOURCE,
    KIND_TRANSLATION,
    archive_matches_source,
    export_source_archive,
    export_translation_archive,
    import_archive,
    inspect_archive,
)
from full_cycle_app.storage.store import ProjectStore


def _make_store(tmp_path: Path, *, rulate_book_id: int = 9001, external_id: str = "8011") -> tuple[ProjectStore, int, int]:
    store = ProjectStore(tmp_path / f"projects-{rulate_book_id}.sqlite3")
    account_id = store.add_account(login=f"owner-{rulate_book_id}", site_user_id=rulate_book_id)
    project_id = store.add_project(
        rulate_book_id=rulate_book_id,
        rulate_url=f"https://tl.rulate.ru/book/{rulate_book_id}",
        title_ru="Книга обмена",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=rulate_book_id,
        source_url=f"https://101kks.com/book/{external_id}.html",
        domain="101kks.com",
        external_book_id=external_id,
        toc_count=2,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://101kks.com/txt/1.html",
                "source_text": "原文一",
                "parse_status": "saved",
            },
            {
                "chapter_index": 2,
                "chapter_title": "第二章",
                "chapter_url": "https://101kks.com/txt/2.html",
                "source_text": "原文二",
                "parse_status": "saved",
            },
        ],
    )
    store.save_source_chapter_edit(project_source_id=source_id, chapter_index=2, edited_text="手工第二章")
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {
                "chapter_index": 1,
                "translated_html": "<p>Глава 1</p><p>Перевод один</p>",
                "translated_text": "Глава 1\nПеревод один",
                "translation_status": "translated",
                "translation_source_hash": "h1",
            },
            {
                "chapter_index": 2,
                "translated_html": "<p>Глава 2</p><p>Перевод два</p>",
                "translated_text": "Глава 2\nПеревод два",
                "translation_status": "translated",
                "translation_source_hash": "h2",
            },
        ],
    )
    return store, project_id, source_id


def _rewrite_zip_text(path: Path, member: str, text: str) -> None:
    with ZipFile(path, "r") as source:
        files = {name: source.read(name) for name in source.namelist()}
    files[member] = text.encode("utf-8")
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as target:
        for name, data in files.items():
            target.writestr(name, data)


def test_source_archive_roundtrip_preserves_original_and_edited_copy(tmp_path: Path) -> None:
    store, _, source_id = _make_store(tmp_path)
    archive_path = tmp_path / "source.zip"
    try:
        manifest = export_source_archive(store, source_id, archive_path)
        assert manifest["kind"] == KIND_SOURCE
        assert manifest["chapter_count"] == 2
        with ZipFile(archive_path, "r") as archive:
            assert archive.read("chapters/000001.txt").decode("utf-8") == "原文一"
            assert archive.read("original/000002.txt").decode("utf-8") == "原文二"
            assert archive.read("chapters/000002.txt").decode("utf-8") == "手工第二章"

        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://101kks.com/txt/1.html",
                "source_text": "сломанный исходник",
                "parse_status": "saved",
            }],
        )
        result = import_archive(store, source_id, archive_path)
        assert result["imported"] == 2
        chapter1 = store.get_source_chapter(source_id, 1)
        chapter2 = store.get_source_chapter(source_id, 2)
        assert chapter1["source_text"] == "原文一"
        assert chapter1["edited_source_text"] == ""
        assert chapter1["translation_status"] == "stale"
        assert chapter2["source_text"] == "原文二"
        assert chapter2["edited_source_text"] == "手工第二章"
    finally:
        store.close()


def test_source_archive_external_txt_edit_becomes_edited_copy(tmp_path: Path) -> None:
    store, _, source_id = _make_store(tmp_path)
    archive_path = tmp_path / "source-edit.zip"
    try:
        export_source_archive(store, source_id, archive_path)
        _rewrite_zip_text(archive_path, "chapters/000001.txt", "外部修正版")
        result = import_archive(store, source_id, archive_path)
        assert result["imported"] == 2
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["source_text"] == "原文一"
        assert chapter["edited_source_text"] == "外部修正版"
        assert chapter["translation_status"] == "stale"
    finally:
        store.close()


def test_translation_archive_reimports_after_translation_was_cleared(tmp_path: Path) -> None:
    store, _, source_id = _make_store(tmp_path)
    archive_path = tmp_path / "translations.zip"
    try:
        manifest = export_translation_archive(store, source_id, archive_path)
        assert manifest["kind"] == KIND_TRANSLATION
        assert manifest["chapter_count"] == 2
        store.clear_chapter_translation(project_source_id=source_id, chapter_index=1)
        result = import_archive(store, source_id, archive_path)
        assert result["imported"] == 2
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["translated_text"] == "Глава 1\nПеревод один"
        assert chapter["translated_html"] == "<p>Глава 1</p><p>Перевод один</p>"
        assert chapter["translation_status"] == "translated"
        assert chapter["translation_source_hash"] == "h1"
        assert not str(chapter["translation_edited_at"] or "").strip()
        assert int(chapter["translation_revision_id"] or 0) == 0
    finally:
        store.close()


def test_translation_external_txt_edit_regenerates_html_instead_of_using_stale_html(tmp_path: Path) -> None:
    store, _, source_id = _make_store(tmp_path)
    archive_path = tmp_path / "translations-edit.zip"
    try:
        export_translation_archive(store, source_id, archive_path)
        _rewrite_zip_text(archive_path, "chapters/000001.txt", "Глава 1\nНовый внешний перевод")
        import_archive(store, source_id, archive_path)
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["translated_text"] == "Глава 1\nНовый внешний перевод"
        assert "Новый внешний перевод" in chapter["translated_html"]
        assert "Перевод один" not in chapter["translated_html"]
        assert chapter["translation_status"] == "edited"
        assert chapter["translation_source_hash"] == ""
        assert str(chapter["translation_edited_at"] or "").strip()
    finally:
        store.close()


def test_archive_manifest_detects_source_mismatch(tmp_path: Path) -> None:
    store, _, source_id = _make_store(tmp_path)
    archive_path = tmp_path / "source.zip"
    try:
        export_source_archive(store, source_id, archive_path)
        manifest = inspect_archive(archive_path)
        assert archive_matches_source(manifest, store.get_project_source(source_id)) is True
        other = dict(store.get_project_source(source_id))
        other["external_book_id"] = "9999"
        assert archive_matches_source(manifest, other) is False
        with ZipFile(archive_path, "r") as archive:
            raw_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        assert raw_manifest["format"] == "full_cycle_app.chapter_exchange"
    finally:
        store.close()


def test_project_card_exposes_bulk_exchange_controls() -> None:
    shell = Path("src/full_cycle_app/projects/ui/card/shell.py").read_text(encoding="utf-8")
    dialogs = Path("src/full_cycle_app/projects/ui/dialogs.py").read_text(encoding="utf-8")
    assert "Экспорт исходников" in shell
    assert "Экспорт переводов" in shell
    assert "Реимпорт" in shell
    assert "ChapterExchangeProjectCardActions" in dialogs


def _rewrite_docx_text(path: Path, old: str, new: str) -> None:
    from xml.etree import ElementTree as ET

    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with ZipFile(path, "r") as source:
        files = {name: source.read(name) for name in source.namelist()}
    root = ET.fromstring(files["word/document.xml"])
    changed = False
    for node in root.iter(f"{{{w_ns}}}t"):
        if str(node.text or "") == old:
            node.text = new
            changed = True
    assert changed, f"DOCX text not found: {old!r}"
    files["word/document.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as target:
        for name, data in files.items():
            target.writestr(name, data)


def test_source_docx_is_word_friendly_and_reimports_as_edited_copy(tmp_path: Path) -> None:
    from full_cycle_app.projects.chapter_docx import (
        KIND_SOURCE as DOCX_SOURCE,
        document_matches_source,
        export_source_document,
        import_document,
        inspect_document,
    )

    store, _, source_id = _make_store(tmp_path)
    docx_path = tmp_path / "source.docx"
    try:
        result = export_source_document(store, source_id, docx_path)
        assert result["kind"] == DOCX_SOURCE
        assert result["chapter_count"] == 2
        info = inspect_document(docx_path)
        assert info["chapter_count"] == 2
        assert [item["chapter_index"] for item in info["chapters"]] == [1, 2]
        assert document_matches_source(info, store.get_project_source(source_id)) is True
        with ZipFile(docx_path, "r") as archive:
            xml = archive.read("word/document.xml").decode("utf-8")
        assert "FCA_CHAPTER_000001" in xml
        assert "FCA_CHAPTER_000002" in xml
        assert "原文一" in xml
        assert "手工第二章" in xml

        _rewrite_docx_text(docx_path, "原文一", "外部修正版")
        imported = import_document(store, source_id, docx_path)
        assert imported["imported"] == 2
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["source_text"] == "原文一"
        assert chapter["edited_source_text"] == "外部修正版"
        assert chapter["translation_status"] == "stale"
    finally:
        store.close()


def test_translation_docx_edit_reimports_as_edited_and_rebuilds_html(tmp_path: Path) -> None:
    from full_cycle_app.projects.chapter_docx import export_translation_document, import_document

    store, _, source_id = _make_store(tmp_path)
    docx_path = tmp_path / "translation.docx"
    try:
        export_translation_document(store, source_id, docx_path)
        _rewrite_docx_text(docx_path, "Перевод один", "Новый перевод из Word")
        imported = import_document(store, source_id, docx_path)
        assert imported["imported"] == 2
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["translated_text"] == "Глава 1\nНовый перевод из Word"
        assert "Новый перевод из Word" in chapter["translated_html"]
        assert "Перевод один" not in chapter["translated_html"]
        assert chapter["translation_status"] == "edited"
        assert chapter["translation_source_hash"] == ""
        assert str(chapter["translation_edited_at"] or "").strip()
    finally:
        store.close()


def test_unchanged_translation_docx_preserves_translation_metadata(tmp_path: Path) -> None:
    from full_cycle_app.projects.chapter_docx import export_translation_document, import_document

    store, _, source_id = _make_store(tmp_path)
    docx_path = tmp_path / "translation-unchanged.docx"
    try:
        export_translation_document(store, source_id, docx_path)
        imported = import_document(store, source_id, docx_path)
        assert imported["imported"] == 2
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter["translation_status"] == "translated"
        assert chapter["translation_source_hash"] == "h1"
    finally:
        store.close()


def test_docx_source_fingerprint_detects_wrong_selected_book(tmp_path: Path) -> None:
    from full_cycle_app.projects.chapter_docx import document_matches_source, export_source_document, inspect_document

    store, _, source_id = _make_store(tmp_path)
    docx_path = tmp_path / "source.docx"
    try:
        export_source_document(store, source_id, docx_path)
        info = inspect_document(docx_path)
        other = dict(store.get_project_source(source_id))
        other["external_book_id"] = "other-book"
        assert document_matches_source(info, other) is False
    finally:
        store.close()


def test_project_card_prefers_docx_but_keeps_zip_backup_and_reimport() -> None:
    shell = Path("src/full_cycle_app/projects/ui/card/shell.py").read_text(encoding="utf-8")
    exchange = Path("src/full_cycle_app/projects/ui/card/exchange.py").read_text(encoding="utf-8")
    assert "Экспорт исходников" in shell
    assert "Экспорт переводов" in shell
    assert "Реимпорт" in shell
    assert "Word/LibreOffice" in shell
    assert "*.docx" in exchange
    assert "*.zip" in exchange
    assert "export_source_document" in exchange
    assert "import_document" in exchange
