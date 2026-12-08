"""Position-based Rulate chapter replacement using parsed user files.

No GUI/database/network dependencies: decisions are validated before any upload.
File numbers are labels, never a matching key.
"""
from __future__ import annotations

from typing import Any, Sequence

from full_cycle_app.publishing.content import text_to_html


def build_file_reupload_pairs(
    rulate_chapters: list[dict[str, Any]],
    file_chapters: list[dict[str, Any]],
    assignments: Sequence[int | None] | None = None,
) -> list[dict[str, Any]]:
    """Map each target to a 0-based file position, or None to skip.

    By default map the first selected target to the first chosen source, etc.
    The positions are independent of chapter title, numbers and remote IDs.
    """
    if assignments is None:
        assignments = [index if index < len(file_chapters) else None for index in range(len(rulate_chapters))]
    if len(assignments) != len(rulate_chapters):
        raise ValueError("Число строк сопоставления не совпадает с числом Rulate-глав")
    used_remote: set[int] = set()
    used_files: set[int] = set()
    pairs: list[dict[str, Any]] = []
    for target, source_index in zip(rulate_chapters, assignments):
        if source_index is None:
            continue
        rid = int(target.get("rulate_chapter_id") or 0)
        if rid <= 0 or rid in used_remote:
            raise ValueError("Rulate-глава отсутствует либо назначена дважды")
        if isinstance(source_index, bool) or not isinstance(source_index, int) or not (0 <= source_index < len(file_chapters)):
            raise ValueError(f"Для главы Rulate ID {rid} указан несуществующий файл")
        if source_index in used_files:
            raise ValueError("Одна глава файла не может перезаписывать несколько Rulate-глав")
        source = file_chapters[source_index]
        title = str(source.get("chapter_title") or "").strip()
        body = str(source.get("translated_text") or "").strip()
        if not title:
            raise ValueError(f"Пустое название в строке файла {source_index + 1}")
        if not body:
            raise ValueError(f"Пустой текст главы файла {source_index + 1}")
        used_remote.add(rid)
        used_files.add(source_index)
        pairs.append({
            "rulate_chapter_id": rid,
            "old_title": str(target.get("chapter_title") or ""),
            "new_title": title,
            "chapter_html": text_to_html(body),
            "origin": str(source.get("origin") or ""),
            "file_position": source_index + 1,
        })
    if not pairs:
        raise ValueError("Не сопоставлена ни одна глава для перевыкладки")
    return pairs



def trailing_unmatched_file_positions(file_count: int, assignments: Sequence[int | None]) -> list[int]:
    """Only the continuous *tail after the last mapped chapter* is added by default.

    Missing file chapters in the middle must be selected explicitly; otherwise
    a user who skipped one replacement could accidentally create a duplicate.
    """
    used = {index for index in assignments if type(index) is int and 0 <= index < file_count}
    if not used:
        return []
    return [index for index in range(max(used) + 1, file_count) if index not in used]


def build_file_new_publish_rows(
    file_chapters: list[dict[str, Any]],
    assignments: Sequence[int | None],
    positions: Sequence[int],
    *,
    options: dict[int, tuple[bool, bool]] | None = None,
) -> list[dict[str, Any]]:
    """Validate disjoint file rows that will be *created* after replacements.

    Does not choose local source_chapter indexes: those are reserved atomically
    after confirmation and are independent of the source's own chapter numbers.
    """
    used = {index for index in assignments if type(index) is int}
    if any(type(index) is not int or not (0 <= index < len(file_chapters)) for index in positions):
        raise ValueError("Для новой выкладки выбрана несуществующая глава файла")
    if len(set(positions)) != len(positions):
        raise ValueError("Одна глава файла не может быть выложена дважды")
    if used.intersection(positions):
        raise ValueError("Нельзя одновременно заменить Rulate-главу и создать новую из одной главы файла")
    configured = options or {}
    new_chapters: list[dict[str, Any]] = []
    for index in sorted(positions):
        source = file_chapters[index]
        title = str(source.get("chapter_title") or "").strip()
        body = str(source.get("translated_text") or "").strip()
        if not title:
            raise ValueError(f"Пустое название новой главы из файла, строка {index + 1}")
        if not body:
            raise ValueError(f"Пустой текст новой главы из файла, строка {index + 1}")
        paid, delayed = configured.get(index, (True, True))
        new_chapters.append({
            "file_position": index + 1,
            "new_title": title,
            "translated_text": body,
            "chapter_html": text_to_html(body),
            "origin": str(source.get("origin") or ""),
            "is_paid": bool(paid),
            "is_delayed": bool(delayed),
        })
    return new_chapters


def prepare_new_file_publish_import(new_chapters: list[dict[str, Any]], *, start_index: int) -> list[dict[str, Any]]:
    """Keep the real title in h2, while using collision-free internal source IDs."""
    import html

    if start_index <= 0:
        raise ValueError("Первый внутренний номер новой главы должен быть положительным")
    prepared = []
    for offset, item in enumerate(new_chapters):
        title = str(item.get("new_title") or "").strip()
        body = str(item.get("translated_text") or "").strip()
        if not title or not body:
            raise ValueError("Новая глава должна иметь название и текст")
        prepared.append({
            "chapter_index": start_index + offset,
            "chapter_title": title,
            "translated_text": body,
            "translated_html": f"<h2>{html.escape(title)}</h2>\n{text_to_html(body)}",
            "on_conflict": "skip",
        })
    return prepared

def validate_file_reupload_targets(payloads: list[dict[str, Any]]) -> None:
    """Refuse a stale/cross-book link before touching Rulate in the file mode."""
    from urllib.parse import urlsplit

    from full_cycle_app.rulate.constants import BASE_URL

    host = urlsplit(BASE_URL).hostname
    for target in payloads:
        rid = int(target.get("rulate_chapter_id") or 0)
        book_id = int(target.get("rulate_book_id") or 0)
        url = urlsplit(str(target.get("chapter_url") or ""))
        if (
            rid <= 0 or book_id <= 0 or url.scheme != "https" or url.hostname != host
            or url.port not in (None, 443)
            or url.path.rstrip("/") != f"/book/{book_id}/{rid}"
        ):
            raise ValueError(f"Глава ID {rid}: ссылка Rulate не совпадает с книгой и ID")


def save_reupload_backup(directory, project_id: int, payloads: list[dict[str, Any]]):
    """Persist available pre-edit remote snapshots before the first browser mutation.

    A missing old chapter body is intentionally represented as missing. It is not
    fabricated or silently described as a restorable backup.
    """
    import json
    import os
    from datetime import datetime, timezone
    from pathlib import Path
    from uuid import uuid4

    location = Path(directory)
    location.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = location / f"rulate_reupload_project_{int(project_id)}_{stamp}_{uuid4().hex[:8]}.json"
    tmp = location / f".{target.name}.tmp"
    record = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "project_id": int(project_id),
        "note": "Only locally stored old Rulate text is backed up; missing text cannot be restored from this file.",
        "chapters": [
            {
                "rulate_chapter_id": int(row.get("rulate_chapter_id") or 0),
                "rulate_book_id": int(row.get("rulate_book_id") or 0),
                "chapter_url": str(row.get("chapter_url") or ""),
                "old_title": str(row.get("chapter_title") or ""),
                "old_html": str(row.get("chapter_html") or ""),
                "old_body_available": bool(str(row.get("chapter_html") or "").strip()),
                "chapter_status": str(row.get("chapter_status") or ""),
                "is_paid": int(row.get("is_paid") or 0),
                "is_delayed": int(row.get("is_delayed") or 0),
            }
            for row in payloads
        ],
    }
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return target


def prepare_file_reupload_chapters(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Avoid publishing a repeated heading as body text; recover TXT first-line titles.

    This is deliberately independent of the numeric position-based mapping.
    """
    from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart

    result: list[dict[str, Any]] = []
    for original in chapters:
        item = dict(original)
        title = str(item.get("chapter_title") or "").strip()
        body = str(item.get("translated_text") or "").replace("\r\n", "\n").strip()
        lines = body.splitlines()
        if len(lines) > 1:
            first = lines[0].lstrip("# ").strip()
            remaining = "\n".join(lines[1:]).strip()
            first_number = extract_chapter_number_smart(first)
            title_number = extract_chapter_number_smart(title)
            same_title = first.casefold() == title.casefold()
            same_number = first_number is not None and first_number == title_number
            inferred_title = first_number is not None and title_number is None
            if remaining and len(first) <= 220 and (same_title or same_number or inferred_title):
                title = first
                body = remaining
                item["chapter_title"] = title
                item["translated_text"] = body
                item["translated_html"] = text_to_html(body)
                item["chars"] = len(body)
                if first_number is not None:
                    item["chapter_index"] = first_number
        result.append(item)
    return result
