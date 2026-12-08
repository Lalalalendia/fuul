from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from full_cycle_app.publishing.content import text_to_html


DOCX_FORMAT = "full_cycle_app.chapter_exchange.docx"
DOCX_VERSION = 1
KIND_SOURCE = "source"
KIND_TRANSLATION = "translation"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DC = "http://purl.org/dc/elements/1.1/"
_DCTERMS = "http://purl.org/dc/terms/"
_XSI = "http://www.w3.org/2001/XMLSchema-instance"
_EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
_XML = "http://www.w3.org/XML/1998/namespace"

for prefix, uri in (("w", _W), ("r", _R), ("cp", _CP), ("dc", _DC), ("dcterms", _DCTERMS), ("xsi", _XSI)):
    ET.register_namespace(prefix, uri)


class ChapterDocumentError(ValueError):
    pass


def _q(namespace: str, tag: str) -> str:
    return f"{{{namespace}}}{tag}"


def _safe_name(value: str, fallback: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(value or "")).strip(" ._")
    return clean[:120] or fallback


def suggested_document_name(*, project_title: str, source_domain: str, kind: str) -> str:
    label = "исходники" if str(kind) == KIND_SOURCE else "переводы"
    project = _safe_name(project_title, "project")
    domain = _safe_name(source_domain, "source")
    return f"{project} - {domain} - {label}.docx"


def _normalized_identity(source: dict[str, Any]) -> str:
    domain = str(source.get("domain") or source.get("source_domain") or "").strip().lower()
    domain = domain.removeprefix("www.")
    external = str(source.get("external_book_id") or "").strip()
    return f"{domain}\n{external}"


def source_identity_hash(source: dict[str, Any]) -> str:
    return hashlib.sha256(_normalized_identity(source).encode("utf-8")).hexdigest()[:20]


def document_matches_source(info: dict[str, Any], source: dict[str, Any]) -> bool:
    expected = str(info.get("source_identity_hash") or "").strip().lower()
    if not expected:
        return True
    return expected == source_identity_hash(source).lower()


def _project_source_metadata(store, project_source_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    source = store.get_project_source(int(project_source_id or 0))
    if not source:
        raise ChapterDocumentError("Источник проекта не найден")
    project = store.get_project(int(source.get("project_id") or 0))
    if not project:
        raise ChapterDocumentError("Проект источника не найден")
    return dict(project), dict(source)


def _set_run_text(run: ET.Element, text: str, *, bold: bool = False, color: str = "", size: int = 0) -> None:
    if bold or color or size:
        rpr = ET.SubElement(run, _q(_W, "rPr"))
        if bold:
            ET.SubElement(rpr, _q(_W, "b"))
        if color:
            color_el = ET.SubElement(rpr, _q(_W, "color"))
            color_el.set(_q(_W, "val"), color)
        if size > 0:
            sz = ET.SubElement(rpr, _q(_W, "sz"))
            sz.set(_q(_W, "val"), str(size))
            sz_cs = ET.SubElement(rpr, _q(_W, "szCs"))
            sz_cs.set(_q(_W, "val"), str(size))
    text_el = ET.SubElement(run, _q(_W, "t"))
    if text.startswith(" ") or text.endswith(" ") or "  " in text:
        text_el.set(_q(_XML, "space"), "preserve")
    text_el.text = text


def _add_paragraph(
    body: ET.Element,
    text: str,
    *,
    style: str = "Normal",
    bookmark_name: str = "",
    bookmark_id: int = 0,
) -> ET.Element:
    paragraph = ET.SubElement(body, _q(_W, "p"))
    ppr = ET.SubElement(paragraph, _q(_W, "pPr"))
    style_el = ET.SubElement(ppr, _q(_W, "pStyle"))
    style_el.set(_q(_W, "val"), style)
    if bookmark_name:
        start = ET.SubElement(paragraph, _q(_W, "bookmarkStart"))
        start.set(_q(_W, "id"), str(bookmark_id))
        start.set(_q(_W, "name"), bookmark_name)
    if text:
        run = ET.SubElement(paragraph, _q(_W, "r"))
        _set_run_text(run, text)
    if bookmark_name:
        end = ET.SubElement(paragraph, _q(_W, "bookmarkEnd"))
        end.set(_q(_W, "id"), str(bookmark_id))
    return paragraph


def _build_styles_xml() -> bytes:
    styles = ET.Element(_q(_W, "styles"))

    defaults = ET.SubElement(styles, _q(_W, "docDefaults"))
    rpr_default = ET.SubElement(ET.SubElement(defaults, _q(_W, "rPrDefault")), _q(_W, "rPr"))
    fonts = ET.SubElement(rpr_default, _q(_W, "rFonts"))
    fonts.set(_q(_W, "ascii"), "Calibri")
    fonts.set(_q(_W, "hAnsi"), "Calibri")
    fonts.set(_q(_W, "eastAsia"), "Microsoft YaHei")
    sz = ET.SubElement(rpr_default, _q(_W, "sz"))
    sz.set(_q(_W, "val"), "22")
    szcs = ET.SubElement(rpr_default, _q(_W, "szCs"))
    szcs.set(_q(_W, "val"), "22")

    ppr_default = ET.SubElement(ET.SubElement(defaults, _q(_W, "pPrDefault")), _q(_W, "pPr"))
    spacing = ET.SubElement(ppr_default, _q(_W, "spacing"))
    spacing.set(_q(_W, "after"), "120")
    spacing.set(_q(_W, "line"), "276")
    spacing.set(_q(_W, "lineRule"), "auto")

    def style(style_id: str, name: str, *, based_on: str = "", size: int = 0, bold: bool = False,
              color: str = "", center: bool = False, page_break_before: bool = False,
              keep_next: bool = False, before: int = 0, after: int = 0) -> ET.Element:
        node = ET.SubElement(styles, _q(_W, "style"))
        node.set(_q(_W, "type"), "paragraph")
        node.set(_q(_W, "styleId"), style_id)
        name_el = ET.SubElement(node, _q(_W, "name"))
        name_el.set(_q(_W, "val"), name)
        if based_on:
            based = ET.SubElement(node, _q(_W, "basedOn"))
            based.set(_q(_W, "val"), based_on)
        ppr = ET.SubElement(node, _q(_W, "pPr"))
        if center:
            jc = ET.SubElement(ppr, _q(_W, "jc"))
            jc.set(_q(_W, "val"), "center")
        if page_break_before:
            ET.SubElement(ppr, _q(_W, "pageBreakBefore"))
        if keep_next:
            ET.SubElement(ppr, _q(_W, "keepNext"))
        if before or after:
            sp = ET.SubElement(ppr, _q(_W, "spacing"))
            if before:
                sp.set(_q(_W, "before"), str(before))
            if after:
                sp.set(_q(_W, "after"), str(after))
        rpr = ET.SubElement(node, _q(_W, "rPr"))
        if size:
            el = ET.SubElement(rpr, _q(_W, "sz"))
            el.set(_q(_W, "val"), str(size))
            el2 = ET.SubElement(rpr, _q(_W, "szCs"))
            el2.set(_q(_W, "val"), str(size))
        if bold:
            ET.SubElement(rpr, _q(_W, "b"))
        if color:
            el = ET.SubElement(rpr, _q(_W, "color"))
            el.set(_q(_W, "val"), color)
        return node

    normal = style("Normal", "Normal")
    normal.set(_q(_W, "default"), "1")
    style("Title", "Title", based_on="Normal", size=36, bold=True, center=True, after=180)
    style("Subtitle", "Subtitle", based_on="Normal", size=24, color="666666", center=True, after=120)
    style("Meta", "Meta", based_on="Normal", size=18, color="777777", center=True, after=60)
    style(
        "Heading1", "heading 1", based_on="Normal", size=28, bold=True,
        page_break_before=True, keep_next=True, before=0, after=180,
    )
    return ET.tostring(styles, encoding="utf-8", xml_declaration=True)


def _build_document_xml(*, project: dict[str, Any], source: dict[str, Any], kind: str, rows: list[dict[str, Any]]) -> bytes:
    document = ET.Element(_q(_W, "document"))
    body = ET.SubElement(document, _q(_W, "body"))

    title = str(project.get("title_ru") or "").strip() or "Экспорт глав"
    label = "Собранные исходники" if kind == KIND_SOURCE else "Переводы"
    domain = str(source.get("domain") or source.get("source_domain") or "").strip() or "—"
    external_id = str(source.get("external_book_id") or "").strip() or "—"

    bookmark_id = 1
    _add_paragraph(body, title, style="Title", bookmark_name=f"FCA_VERSION_{DOCX_VERSION}", bookmark_id=bookmark_id)
    bookmark_id += 1
    _add_paragraph(body, label, style="Subtitle", bookmark_name=f"FCA_KIND_{kind.upper()}", bookmark_id=bookmark_id)
    bookmark_id += 1
    _add_paragraph(
        body,
        f"Источник: {domain} / {external_id}",
        style="Meta",
        bookmark_name=f"FCA_SOURCE_{source_identity_hash(source)}",
        bookmark_id=bookmark_id,
    )
    bookmark_id += 1
    _add_paragraph(body, f"Глав в документе: {len(rows)}", style="Meta")
    _add_paragraph(
        body,
        "Документ можно редактировать в Microsoft Word или LibreOffice. "
        "Не удаляйте целиком заголовки глав: по ним приложение сохраняет привязку при реимпорте.",
        style="Meta",
    )

    for row in rows:
        index = int(row.get("chapter_index") or 0)
        if index <= 0:
            continue
        chapter_title = str(row.get("chapter_title") or "").strip()
        heading = f"{index}. {chapter_title}" if chapter_title else f"Глава {index}"
        _add_paragraph(
            body,
            heading,
            style="Heading1",
            bookmark_name=f"FCA_CHAPTER_{index:06d}",
            bookmark_id=bookmark_id,
        )
        bookmark_id += 1
        if kind == KIND_SOURCE:
            original = str(row.get("source_text") or "")
            normalized = str(row.get("normalized_source_text") or "")
            edited = str(row.get("edited_source_text") or "")
            has_edited = bool(str(row.get("edited_at") or "").strip())
            text = edited if has_edited else (normalized if normalized.strip() else original)
        else:
            text = str(row.get("translated_text") or "")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        for line in text.split("\n"):
            _add_paragraph(body, line, style="Normal")

    sect = ET.SubElement(body, _q(_W, "sectPr"))
    pg_sz = ET.SubElement(sect, _q(_W, "pgSz"))
    pg_sz.set(_q(_W, "w"), "11906")
    pg_sz.set(_q(_W, "h"), "16838")
    margins = ET.SubElement(sect, _q(_W, "pgMar"))
    for key, value in (("top", "1134"), ("right", "1134"), ("bottom", "1134"), ("left", "1134"), ("header", "567"), ("footer", "567"), ("gutter", "0")):
        margins.set(_q(_W, key), value)
    return ET.tostring(document, encoding="utf-8", xml_declaration=True)


def _content_types_xml() -> bytes:
    return b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
  <Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>'''


def _root_rels_xml() -> bytes:
    return b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>'''


def _document_rels_xml() -> bytes:
    return b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''


def _core_xml(title: str) -> bytes:
    root = ET.Element(_q(_CP, "coreProperties"))
    ET.SubElement(root, _q(_DC, "title")).text = title
    ET.SubElement(root, _q(_DC, "creator")).text = "full_cycle_app"
    ET.SubElement(root, _q(_CP, "lastModifiedBy")).text = "full_cycle_app"
    created = ET.SubElement(root, _q(_DCTERMS, "created"))
    created.set(_q(_XSI, "type"), "dcterms:W3CDTF")
    created.text = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _app_xml() -> bytes:
    root = ET.Element(_q(_EP, "Properties"))
    ET.SubElement(root, _q(_EP, "Application")).text = "full_cycle_app"
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_document(output_path: str | Path, *, project: dict[str, Any], source: dict[str, Any], kind: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        label = "собранных глав" if kind == KIND_SOURCE else "переведённых глав"
        raise ChapterDocumentError(f"У выбранного источника нет {label} для экспорта")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("[Content_Types].xml", _content_types_xml())
        archive.writestr("_rels/.rels", _root_rels_xml())
        archive.writestr("docProps/core.xml", _core_xml(str(project.get("title_ru") or "Экспорт глав")))
        archive.writestr("docProps/app.xml", _app_xml())
        archive.writestr("word/document.xml", _build_document_xml(project=project, source=source, kind=kind, rows=rows))
        archive.writestr("word/styles.xml", _build_styles_xml())
        archive.writestr("word/_rels/document.xml.rels", _document_rels_xml())
    return {
        "format": DOCX_FORMAT,
        "version": DOCX_VERSION,
        "kind": kind,
        "chapter_count": len(rows),
        "source_identity_hash": source_identity_hash(source),
        "path": str(out),
    }


def export_source_document(store, project_source_id: int, output_path: str | Path) -> dict[str, Any]:
    project, source = _project_source_metadata(store, project_source_id)
    rows = store.list_source_chapters_for_exchange(int(project_source_id or 0))
    rows = [
        row for row in rows
        if str(row.get("source_text") or "").strip()
        or str(row.get("normalized_source_text") or "").strip()
        or str(row.get("edited_source_text") or "").strip()
    ]
    return _write_document(output_path, project=project, source=source, kind=KIND_SOURCE, rows=rows)


def export_translation_document(store, project_source_id: int, output_path: str | Path) -> dict[str, Any]:
    project, source = _project_source_metadata(store, project_source_id)
    rows = store.list_translation_chapters_for_exchange(int(project_source_id or 0))
    rows = [row for row in rows if str(row.get("translated_text") or "").strip()]
    return _write_document(output_path, project=project, source=source, kind=KIND_TRANSLATION, rows=rows)


def _read_document_root(path: str | Path) -> ET.Element:
    try:
        with ZipFile(Path(path), "r") as archive:
            raw = archive.read("word/document.xml")
    except BadZipFile as exc:
        raise ChapterDocumentError("Выбранный файл не является корректным DOCX") from exc
    except KeyError as exc:
        raise ChapterDocumentError("В DOCX отсутствует word/document.xml") from exc
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ChapterDocumentError("word/document.xml повреждён") from exc


def _bookmark_names(root: ET.Element) -> list[str]:
    result: list[str] = []
    for node in root.iter(_q(_W, "bookmarkStart")):
        name = str(node.get(_q(_W, "name")) or "").strip()
        if name:
            result.append(name)
    return result


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == _q(_W, "t"):
            parts.append(str(node.text or ""))
        elif node.tag == _q(_W, "tab"):
            parts.append("\t")
        elif node.tag in {_q(_W, "br"), _q(_W, "cr")}:
            parts.append("\n")
        elif node.tag == _q(_W, "noBreakHyphen"):
            parts.append("-")
    return "".join(parts)


def _chapter_bookmark(paragraph: ET.Element) -> int:
    for node in paragraph.iter(_q(_W, "bookmarkStart")):
        name = str(node.get(_q(_W, "name")) or "")
        match = re.fullmatch(r"FCA_CHAPTER_(\d{6})", name)
        if match:
            return int(match.group(1))
    return 0


def _strip_heading_prefix(text: str, index: int) -> str:
    value = str(text or "").strip()
    value = re.sub(rf"^{int(index)}\.\s*", "", value)
    if value == f"Глава {int(index)}":
        return ""
    return value


def _parse_document(path: str | Path) -> dict[str, Any]:
    root = _read_document_root(path)
    names = _bookmark_names(root)
    version = 0
    kind = ""
    source_hash = ""
    for name in names:
        if name.startswith("FCA_VERSION_"):
            try:
                version = int(name.rsplit("_", 1)[-1])
            except ValueError:
                version = 0
        elif name == "FCA_KIND_SOURCE":
            kind = KIND_SOURCE
        elif name == "FCA_KIND_TRANSLATION":
            kind = KIND_TRANSLATION
        elif name.startswith("FCA_SOURCE_"):
            source_hash = name.removeprefix("FCA_SOURCE_").strip().lower()
    if version != DOCX_VERSION:
        raise ChapterDocumentError(f"Неподдерживаемая версия DOCX-обмена: {version or 'не определена'}")
    if kind not in {KIND_SOURCE, KIND_TRANSLATION}:
        raise ChapterDocumentError("DOCX не содержит метку типа source/translation")

    body = root.find(_q(_W, "body"))
    if body is None:
        raise ChapterDocumentError("В DOCX отсутствует тело документа")
    chapters: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for paragraph in body.findall(_q(_W, "p")):
        index = _chapter_bookmark(paragraph)
        if index > 0:
            if current is not None:
                while current["paragraphs"] and current["paragraphs"][-1] == "":
                    current["paragraphs"].pop()
                current["text"] = "\n".join(current.pop("paragraphs"))
                chapters.append(current)
            current = {
                "chapter_index": index,
                "chapter_title": _strip_heading_prefix(_paragraph_text(paragraph), index),
                "paragraphs": [],
            }
            continue
        if current is not None:
            current["paragraphs"].append(_paragraph_text(paragraph))
    if current is not None:
        while current["paragraphs"] and current["paragraphs"][-1] == "":
            current["paragraphs"].pop()
        current["text"] = "\n".join(current.pop("paragraphs"))
        chapters.append(current)

    seen: set[int] = set()
    for item in chapters:
        index = int(item.get("chapter_index") or 0)
        if index <= 0 or index in seen:
            raise ChapterDocumentError("В DOCX обнаружены повторяющиеся или некорректные метки глав")
        seen.add(index)
        if not str(item.get("text") or "").strip():
            raise ChapterDocumentError(f"Глава #{index} в DOCX пуста")
    if not chapters:
        raise ChapterDocumentError("В DOCX не найдено ни одной главы с метками full_cycle_app")
    return {
        "format": DOCX_FORMAT,
        "version": version,
        "kind": kind,
        "chapter_count": len(chapters),
        "source_identity_hash": source_hash,
        "chapters": chapters,
    }


def inspect_document(path: str | Path) -> dict[str, Any]:
    parsed = _parse_document(path)
    return {
        key: value
        for key, value in parsed.items()
        if key != "chapters"
    } | {
        "chapters": [
            {"chapter_index": int(item["chapter_index"]), "chapter_title": str(item.get("chapter_title") or "")}
            for item in parsed["chapters"]
        ]
    }


def import_document(store, project_source_id: int, path: str | Path) -> dict[str, Any]:
    parsed = _parse_document(path)
    kind = str(parsed.get("kind") or "")
    current_source = dict(store.get_project_source(int(project_source_id or 0)) or {})
    if not current_source:
        raise ChapterDocumentError("Источник проекта не найден")
    same_source = document_matches_source(parsed, current_source)
    payload: list[dict[str, Any]] = []

    if kind == KIND_SOURCE:
        for item in parsed["chapters"]:
            index = int(item["chapter_index"])
            imported_text = str(item.get("text") or "")
            current = dict(store.get_source_chapter(int(project_source_id or 0), index) or {})
            original = str(current.get("source_text") or "")
            normalized = str(current.get("normalized_source_text") or "")
            if not original.strip():
                raise ChapterDocumentError(
                    f"Глава #{index}: DOCX-реимпорт исходников требует существующий parser-original в БД. "
                    "Для полного восстановления используйте ZIP-архив."
                )
            edited_at = str(current.get("edited_at") or "").strip()
            existing_edited = str(current.get("edited_source_text") or "") if edited_at else ""
            baseline = existing_edited or normalized or original
            edited = existing_edited if imported_text == existing_edited and existing_edited else ("" if imported_text == baseline else imported_text)
            payload.append({
                "chapter_index": index,
                "chapter_title": str(current.get("chapter_title") or item.get("chapter_title") or ""),
                "chapter_url": str(current.get("chapter_url") or ""),
                "source_text": original,
                "normalized_source_text": normalized,
                "normalization_status": str(current.get("normalization_status") or ""),
                "normalization_meta_json": str(current.get("normalization_meta_json") or "{}"),
                "normalized_at": str(current.get("normalized_at") or ""),
                "edited_source_text": edited,
            })
        result = store.import_source_chapter_snapshots(project_source_id=int(project_source_id or 0), chapters=payload)
    else:
        for item in parsed["chapters"]:
            index = int(item["chapter_index"])
            imported_text = str(item.get("text") or "")
            current = dict(store.get_source_chapter(int(project_source_id or 0), index) or {})
            old_text = str(current.get("translated_text") or "")
            unchanged = bool(old_text and old_text == imported_text)
            if unchanged:
                html = str(current.get("translated_html") or "") or text_to_html(imported_text)
                status = str(current.get("translation_status") or "translated")
                source_hash = str(current.get("translation_source_hash") or "") if same_source else ""
                edited_at = str(current.get("translation_edited_at") or "") if status == "edited" else ""
            else:
                html = text_to_html(imported_text)
                status = "edited"
                source_hash = ""
                edited_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            payload.append({
                "chapter_index": index,
                "chapter_title": str(current.get("chapter_title") or item.get("chapter_title") or ""),
                "chapter_url": str(current.get("chapter_url") or ""),
                "translated_text": imported_text,
                "translated_html": html,
                "translation_status": status,
                "translation_source_hash": source_hash,
                "translation_edited_at": edited_at,
            })
        result = store.import_translation_chapter_snapshots(
            project_source_id=int(project_source_id or 0), translations=payload
        )

    return {
        "kind": kind,
        "chapter_count": len(payload),
        "chapter_indexes": [int(item["chapter_index"]) for item in payload],
        "same_source": same_source,
        **(dict(result) if isinstance(result, dict) else {}),
    }
