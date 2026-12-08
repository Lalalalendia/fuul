from __future__ import annotations

import hashlib
import html
import re
import zipfile
from pathlib import Path

from full_cycle_app.translation.gemini.utils.epub_tools import EpubCreator


def working_source_text(chapter: dict) -> str:
    # Authority order: explicit manual edit > deterministic normalized source > parser raw source.
    # normalized_source_text is derived and never overwrites source_text, so raw provenance remains inspectable.
    if str(chapter.get("edited_at") or "").strip():
        return str(chapter.get("edited_source_text") or "")
    normalized = str(chapter.get("normalized_source_text") or "")
    if normalized.strip():
        return normalized
    return str(chapter.get("source_text") or "")


def source_text_hash(text: str) -> str:
    # Строит стабильный SHA-256 для связи перевода с фактически использованной source-версией.
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def source_text_to_xhtml(title: str, text: str) -> str:
    # Превращает plain source-текст главы в минимальный валидный XHTML без изменения содержимого строк.
    clean_title = html.escape(str(title or ""), quote=False)
    paragraphs = []
    for block in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        escaped = html.escape(block, quote=False)
        paragraphs.append(f"<p>{escaped}</p>" if escaped else "<p><br/></p>")
    body = "\n".join(paragraphs)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml">\n'
        f"<head><title>{clean_title}</title></head>\n"
        f"<body><h1>{clean_title}</h1>\n{body}</body>\n"
        "</html>"
    )



def describe_source_chapters(chapters: list[dict]) -> dict[str, dict]:
    # Строит стабильную internal-path карту DB-глав без записи EPUB на диск.
    mapping: dict[str, dict] = {}
    for chapter in sorted(chapters, key=lambda item: int(item.get("chapter_index") or 0)):
        chapter_index = int(chapter.get("chapter_index") or 0)
        if chapter_index <= 0:
            raise ValueError("Некорректный chapter_index в source-главах")
        source_text = working_source_text(chapter)
        if not source_text.strip():
            raise ValueError(f"Глава #{chapter_index} не содержит сохранённого source-текста")
        relative_path = f"chapters/chapter_{chapter_index:06d}.xhtml"
        internal_path = f"OEBPS/{relative_path}"
        title = str(chapter.get("chapter_title") or f"Chapter {chapter_index}")
        mapping[internal_path] = {
            "chapter_index": chapter_index,
            "chapter_title": title,
            "source_hash": source_text_hash(source_text),
            "relative_path": relative_path,
            "xhtml": source_text_to_xhtml(title, source_text),
        }
    return mapping


def list_source_epub_chapter_indexes(epub_path: str | Path) -> list[int]:
    # Возвращает только стабильные DB chapter_index из translator bridge EPUB без чтения содержимого глав.
    path = Path(epub_path)
    if not path.exists():
        return []
    pattern = re.compile(r"^OEBPS/chapters/chapter_(\d{6})\.xhtml$")
    indexes: list[int] = []
    with zipfile.ZipFile(path, "r") as archive:
        for name in archive.namelist():
            match = pattern.match(str(name).replace("\\", "/"))
            if match:
                indexes.append(int(match.group(1)))
    return sorted(set(indexes))


def validate_source_epub(*, epub_path: str | Path, chapters: list[dict]) -> dict:
    # Проверяет, что recovery EPUB побайтно соответствует текущим сохранённым DB-главам.
    path = Path(epub_path)
    if not path.exists():
        raise ValueError("Recovery EPUB не найден")
    mapping = describe_source_chapters(chapters)
    with zipfile.ZipFile(path, "r") as archive:
        for internal_path, item in mapping.items():
            try:
                current = archive.read(internal_path).decode("utf-8")
            except KeyError as exc:
                raise ValueError(f"Recovery EPUB не содержит {internal_path}") from exc
            if current != str(item["xhtml"]):
                raise ValueError(f"Source-текст изменился после checkpoint: глава #{item['chapter_index']}")
    clean_mapping = {path: {key: value for key, value in item.items() if key not in {"relative_path", "xhtml"}} for path, item in mapping.items()}
    return {"epub_path": str(path), "chapter_paths": list(clean_mapping), "mapping": clean_mapping}

def build_source_epub(*, project_title: str, chapters: list[dict], output_path: str | Path) -> dict:
    # Собирает deterministic path-мост из сохранённых DB-глав и возвращает exact internal-path mapping назад в SQLite.
    if not chapters:
        raise ValueError("Нет source-глав для переводческого EPUB")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    creator = EpubCreator(str(project_title or "Project"), author="Full Cycle App", language="zh")
    described = describe_source_chapters(chapters)
    mapping: dict[str, dict] = {}
    for internal_path, item in described.items():
        creator.add_chapter(str(item["relative_path"]), str(item["xhtml"]), str(item["chapter_title"]))
        mapping[internal_path] = {key: value for key, value in item.items() if key not in {"relative_path", "xhtml"}}
    creator.create_epub(str(output))
    return {"epub_path": str(output), "chapter_paths": list(mapping), "mapping": mapping}
