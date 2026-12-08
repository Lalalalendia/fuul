from __future__ import annotations

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup


_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_N21_OUTER_HEADER_RE = re.compile(r"^\s*ГЛАВА\s+\d+\s*:\s*(.+?)\s*$", re.IGNORECASE)
_N21_INNER_HEADER_RE = re.compile(r"(?i)^\s*(?:#{1,6}\s*)?(глава|chapter|episode|часть|том|第)\b")
_N21_SEPARATOR_RE = re.compile(r"^\s*={10,}\s*$")
_ZERO_WIDTH_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060]")


@dataclass(frozen=True, slots=True)
class ConvertedDocument:
    text: str
    source_format: str
    embedded_name: str = ""


def _word_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.iter(_WORD_NS + "t")).strip()


def _word_table_lines(table: ET.Element, *, keep_empty_lines: bool) -> list[str]:
    result: list[str] = []
    for row in table.iter(_WORD_NS + "tr"):
        cells: list[str] = []
        for cell in row.iter(_WORD_NS + "tc"):
            lines: list[str] = []
            for paragraph in cell.iter(_WORD_NS + "p"):
                value = _word_text(paragraph)
                if value or keep_empty_lines:
                    lines.append(value)
            cells.append("\n".join(lines).strip())
        line = "\t".join(cells).rstrip()
        if line or keep_empty_lines:
            result.append(line)
    return result


def _word_textboxes(root: ET.Element, *, keep_empty_lines: bool) -> list[str]:
    result: list[str] = []
    for textbox in root.iter(_WORD_NS + "txbxContent"):
        for paragraph in textbox.iter(_WORD_NS + "p"):
            value = _word_text(paragraph)
            if value or keep_empty_lines:
                result.append(value)
    return result


def docx_bytes_to_text_fast(
    docx_bytes: bytes,
    *,
    keep_empty_lines: bool = False,
    include_textboxes: bool = False,
) -> str:
    """Extract Word text in document order, including tables, without python-docx."""
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as archive:
            xml = archive.read("word/document.xml")
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        raise RuntimeError(f"DOCX не содержит word/document.xml: {exc}") from exc

    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise RuntimeError(f"Поврежден word/document.xml: {exc}") from exc

    body = root.find(_WORD_NS + "body")
    if body is None:
        return ""

    lines: list[str] = []
    for child in list(body):
        if child.tag == _WORD_NS + "p":
            value = _word_text(child)
            if value or keep_empty_lines:
                lines.append(value)
        elif child.tag == _WORD_NS + "tbl":
            lines.extend(_word_table_lines(child, keep_empty_lines=keep_empty_lines))

    if include_textboxes:
        textbox_lines = _word_textboxes(root, keep_empty_lines=keep_empty_lines)
        if textbox_lines:
            lines.extend(("", "[[TEXTBOXES]]"))
            lines.extend(textbox_lines)

    return "\n".join(lines).strip()


def convert_docx_to_text_fast(path: str | Path, *, include_textboxes: bool = False) -> str:
    source = Path(path)
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"Не удалось прочитать DOCX: {exc}") from exc
    return docx_bytes_to_text_fast(raw, include_textboxes=include_textboxes)


def convert_zip_docx_to_text_fast(
    zip_path: str | Path,
    *,
    docx_filename: str | None = None,
    include_textboxes: bool = False,
) -> tuple[str, str]:
    """Read the first normal DOCX from a ZIP, matching the legacy N21 behavior."""
    source = Path(zip_path)
    try:
        with zipfile.ZipFile(source, "r") as archive:
            names = archive.namelist()
            candidates = sorted(
                name
                for name in names
                if name.lower().endswith(".docx")
                and not name.startswith("__MACOSX/")
                and not name.split("/")[-1].startswith("._")
            )
            if not candidates:
                raise RuntimeError("В ZIP не найден .docx")
            target = str(docx_filename or candidates[0])
            if target not in names:
                raise RuntimeError(f"В ZIP нет файла: {target}")
            raw = archive.read(target)
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"Поврежден ZIP: {exc}") from exc
    except OSError as exc:
        raise RuntimeError(f"Не удалось прочитать ZIP: {exc}") from exc
    return docx_bytes_to_text_fast(raw, include_textboxes=include_textboxes), target


def convert_html_to_text(path: str | Path) -> str:
    source = Path(path)
    try:
        raw = source.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        raise RuntimeError(f"Не удалось прочитать HTML: {exc}") from exc
    soup = BeautifulSoup(raw, "html.parser")
    for node in soup.find_all(["script", "style", "noscript", "template"]):
        node.decompose()
    text = soup.get_text("\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", text).strip()


def convert_fb2_to_text(path: str | Path) -> str:
    source = Path(path)
    try:
        raw = source.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        raise RuntimeError(f"Не удалось прочитать FB2: {exc}") from exc
    # Prefer stdlib XML: no python-docx/lxml dependency is introduced by the N21 compatibility layer.
    try:
        root = ET.fromstring(raw)
        body = next(
            (node for node in root.iter() if str(node.tag).split("}")[-1].casefold() == "body"),
            root,
        )
        lines: list[str] = []
        for node in body.iter():
            local_name = str(node.tag).split("}")[-1].casefold()
            if local_name not in {"p", "subtitle", "text-author", "v"}:
                continue
            value = "".join(node.itertext()).replace("\xa0", " ").strip()
            if value:
                lines.append(value)
        text = "\n".join(lines)
    except ET.ParseError:
        # Broken legacy FB2 files are common; BeautifulSoup's built-in parser is the permissive fallback.
        soup = BeautifulSoup(raw, "html.parser")
        for node in soup.find_all(["binary", "stylesheet"]):
            node.decompose()
        body = soup.find("body") or soup
        text = body.get_text("\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", text).strip()


def normalize_n21_full_translation_text(text: str) -> tuple[str, bool]:
    """Normalize N21 full_translation.txt outer headers to their real chapter titles."""
    value = _ZERO_WIDTH_RE.sub("", str(text or ""))
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    changed = False
    lines: list[str] = []
    for raw_line in value.split("\n"):
        if _N21_SEPARATOR_RE.match(raw_line):
            changed = True
            continue
        match = _N21_OUTER_HEADER_RE.match(raw_line)
        if match:
            tail = (match.group(1) or "").strip()
            if tail and _N21_INNER_HEADER_RE.match(tail):
                lines.append(tail)
                changed = True
                continue
        lines.append(raw_line)

    normalized = "\n".join(lines)
    normalized = re.sub(r"\n{4,}", "\n\n\n", normalized).strip()
    if not changed:
        return value.strip(), False
    return normalized, True


def convert_document_to_text(path: str | Path) -> ConvertedDocument:
    source = Path(path)
    suffix = source.suffix.lower()
    embedded_name = ""
    if suffix in {".txt", ".text"}:
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise RuntimeError(f"Не удалось прочитать TXT: {exc}") from exc
        source_format = "TXT"
    elif suffix == ".docx":
        text = convert_docx_to_text_fast(source)
        source_format = "DOCX"
    elif suffix == ".zip":
        text, embedded_name = convert_zip_docx_to_text_fast(source)
        source_format = "ZIP/DOCX"
    elif suffix in {".html", ".htm"}:
        text = convert_html_to_text(source)
        source_format = "HTML"
    elif suffix == ".fb2":
        text = convert_fb2_to_text(source)
        source_format = "FB2"
    elif suffix == ".pdf":
        raise RuntimeError("PDF пока не поддержан: для него нужен отдельный текстовый/OCR-конвертер")
    else:
        raise RuntimeError(f"Неподдерживаемый формат файла: {suffix or '(без расширения)'}")

    text, _ = normalize_n21_full_translation_text(text)
    text = str(text or "").strip()
    if not text:
        raise RuntimeError(f"После конвертации {source.name} текст пуст")
    return ConvertedDocument(text=text, source_format=source_format, embedded_name=embedded_name)


def prepare_document_txt_for_wizard(source_path: str | Path, output_dir: str | Path) -> tuple[Path, ConvertedDocument, bool]:
    """Return a TXT suitable for the existing chapter wizard, preserving original-file identity outside it."""
    source = Path(source_path)
    converted = convert_document_to_text(source)

    original_text = ""
    if source.suffix.lower() in {".txt", ".text"}:
        try:
            original_text = source.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            original_text = ""
        # Keep the existing direct TXT path unless N21 compatibility normalization changed it.
        if converted.text == original_text:
            return source, converted, False

    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^0-9A-Za-zА-Яа-я_. -]+", "_", source.stem).strip(" ._") or "document"
    target = target_dir / f"{safe_stem}__n21_import.txt"
    target.write_text(converted.text, encoding="utf-8")
    return target, converted, True
