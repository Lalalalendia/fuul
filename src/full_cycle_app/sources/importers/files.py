from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from bs4 import BeautifulSoup

from full_cycle_app.translation.gemini.utils.epub_tools import get_epub_chapter_order
from full_cycle_app.sources.chapter_order import canonicalize_numbered_chapter_sequence


_WS_LINES_RE = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


@dataclass(frozen=True, slots=True)
class EpubChapterCandidate:
    internal_path: str
    title: str
    estimated_chars: int


def _decode_html(raw: bytes) -> str:
    if not raw:
        return ""
    # EPUB XHTML is overwhelmingly UTF-8. BeautifulSoup will handle malformed
    # markup after a permissive decode, while replacement keeps import durable.
    return raw.decode("utf-8", errors="replace")


def _extract_title_from_html(html_text: str, fallback: str) -> str:
    if not html_text:
        return fallback
    soup = BeautifulSoup(html_text, "html.parser")
    root = soup.body or soup
    heading = root.find(["h1", "h2", "h3"])
    if heading is not None:
        value = heading.get_text(" ", strip=True)
        if value:
            return value
    if soup.title is not None:
        value = soup.title.get_text(" ", strip=True)
        if value:
            return value
    return fallback


def _extract_body_text(html_text: str, *, title: str = "") -> str:
    if not html_text:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    for node in soup.find_all(["script", "style", "noscript", "template"]):
        node.decompose()
    root = soup.body or soup

    # source_chapters stores title separately, just like the web parser existing.
    heading = root.find(["h1", "h2", "h3"])
    if heading is not None:
        heading_text = heading.get_text(" ", strip=True)
        if heading_text and (not title or heading_text == title):
            heading.extract()

    text = root.get_text("\n", strip=True)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = _WS_LINES_RE.sub("\n\n", text)
    return text.strip()


def inspect_epub_chapters(epub_path: str | Path) -> list[EpubChapterCandidate]:
    """Return canonical chapter candidates using the proven old Gemini EPUB order logic."""
    path = str(Path(epub_path))
    ordered = get_epub_chapter_order(path)
    if not ordered:
        return []

    raw_candidates: list[dict] = []
    with zipfile.ZipFile(path, "r") as zf:
        for internal_path in ordered:
            try:
                info = zf.getinfo(internal_path)
                # A small preview is enough for h1/title in normal EPUB chapters.
                with zf.open(internal_path, "r") as member:
                    raw = member.read(65536)
            except (KeyError, OSError, zipfile.BadZipFile):
                continue
            fallback = Path(internal_path).stem
            title = _extract_title_from_html(_decode_html(raw), fallback)
            raw_candidates.append({
                "internal_path": internal_path,
                "title": title,
                "estimated_chars": max(0, int(info.file_size or 0)),
            })
    ordered_candidates, _order_analysis = canonicalize_numbered_chapter_sequence(raw_candidates)
    return [EpubChapterCandidate(**item) for item in ordered_candidates]


def epub_chapter_url(epub_path: str | Path, internal_path: str) -> str:
    path = Path(epub_path).resolve()
    file_token = hashlib.sha1(str(path).encode("utf-8", "ignore")).hexdigest()[:16]
    return f"epub://{file_token}/{quote(str(internal_path), safe='/')}"


def load_epub_chapters(
    epub_path: str | Path,
    selected_internal_paths: list[str] | tuple[str, ...],
) -> list[dict]:
    """Materialize selected EPUB members as source_chapters payloads in canonical order."""
    path = Path(epub_path)
    wanted = {str(value) for value in selected_internal_paths if str(value)}
    if not wanted:
        return []
    canonical_candidates = inspect_epub_chapters(path)
    full_order = [item.internal_path for item in canonical_candidates]
    ordered = [(position, name) for position, name in enumerate(full_order, start=1) if name in wanted]
    if not ordered:
        return []

    chapters: list[dict] = []
    with zipfile.ZipFile(str(path), "r") as zf:
        for index, internal_path in ordered:
            raw = zf.read(internal_path)
            html_text = _decode_html(raw)
            fallback = Path(internal_path).stem or f"Глава {index}"
            title = _extract_title_from_html(html_text, fallback)
            body = _extract_body_text(html_text, title=title)
            chapter_url = epub_chapter_url(path, internal_path)
            chapters.append(
                {
                    "chapter_index": index,
                    "chapter_title": title,
                    "chapter_url": chapter_url,
                    "source_text": body,
                    "parse_status": "saved" if body else "error",
                    "parse_error": "" if body else "Пустой текст EPUB-главы",
                    "internal_path": internal_path,
                }
            )
    return chapters


def epub_source_identity(epub_path: str | Path) -> dict[str, str]:
    path = Path(epub_path).resolve()
    try:
        stat = path.stat()
        fingerprint_seed = f"{path}|{stat.st_size}|{stat.st_mtime_ns}"
    except OSError:
        fingerprint_seed = str(path)
    external_id = hashlib.sha1(fingerprint_seed.encode("utf-8", "ignore")).hexdigest()[:20]
    return {
        "source_url": path.as_uri(),
        "domain": "file",
        "external_book_id": external_id,
        "display_title": path.stem or "EPUB",
    }



def txt_chapter_url(txt_path: str | Path, chapter_index: int) -> str:
    path = Path(txt_path).resolve()
    file_token = hashlib.sha1(str(path).encode("utf-8", "ignore")).hexdigest()[:16]
    return f"txt://{file_token}/chapter/{max(1, int(chapter_index or 1)):06d}"


def txt_source_identity(txt_path: str | Path) -> dict[str, str]:
    path = Path(txt_path).resolve()
    try:
        stat = path.stat()
        fingerprint_seed = f"txt|{path}|{stat.st_size}|{stat.st_mtime_ns}"
    except OSError:
        fingerprint_seed = f"txt|{path}"
    external_id = hashlib.sha1(fingerprint_seed.encode("utf-8", "ignore")).hexdigest()[:20]
    return {
        "source_url": path.as_uri(),
        "domain": "file",
        "external_book_id": external_id,
        "display_title": path.stem or "TXT",
    }


def remap_generated_epub_chapters_to_txt(
    chapters: list[dict],
    txt_path: str | Path,
) -> list[dict]:
    """Detach materialized TXT chapters from the temporary EPUB used by the legacy wizard."""
    result: list[dict] = []
    for item in chapters or []:
        row = dict(item)
        index = int(row.get("chapter_index") or 0)
        if index <= 0:
            continue
        row["chapter_url"] = txt_chapter_url(txt_path, index)
        row["internal_path"] = ""
        result.append(row)
    return result


def document_chapter_url(file_path: str | Path, chapter_index: int) -> str:
    """Stable synthetic chapter URL for DOCX/HTML/FB2/ZIP file sources."""
    path = Path(file_path).resolve()
    file_token = hashlib.sha1(str(path).encode("utf-8", "ignore")).hexdigest()[:16]
    return f"document://{file_token}/chapter/{max(1, int(chapter_index or 1)):06d}"


def document_source_identity(file_path: str | Path) -> dict[str, str]:
    path = Path(file_path).resolve()
    suffix = path.suffix.lower().lstrip(".") or "document"
    try:
        stat = path.stat()
        fingerprint_seed = f"{suffix}|{path}|{stat.st_size}|{stat.st_mtime_ns}"
    except OSError:
        fingerprint_seed = f"{suffix}|{path}"
    external_id = hashlib.sha1(fingerprint_seed.encode("utf-8", "ignore")).hexdigest()[:20]
    return {
        "source_url": path.as_uri(),
        "domain": "file",
        "external_book_id": external_id,
        "display_title": path.stem or suffix.upper(),
    }


def remap_generated_epub_chapters_to_document(
    chapters: list[dict],
    file_path: str | Path,
) -> list[dict]:
    """Detach chapters materialized by the TXT wizard from its temporary EPUB and bind them to the original document."""
    result: list[dict] = []
    for item in chapters or []:
        row = dict(item)
        index = int(row.get("chapter_index") or 0)
        if index <= 0:
            continue
        row["chapter_url"] = document_chapter_url(file_path, index)
        row["internal_path"] = ""
        result.append(row)
    return result
