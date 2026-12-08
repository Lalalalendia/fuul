"""Export exactly the locally prepared Boosty post text to safe, separate TXT files.

This module never contacts Boosty or changes publication status in SQLite.
The export is staged in a temporary directory and only exposed after all
selected posts have been written successfully.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, Iterable


# Manual-export defaults do not include an uncertain submission: the remote post
# could already exist. A user may still explicitly export it for inspection.
DEFAULT_TXT_EXPORT_STATUSES = frozenset({"ready", "failed"})


@dataclass(frozen=True)
class BoostyTxtExportResult:
    directory: Path
    part_count: int
    char_count: int


def _field(post: Any, key: str, default: Any = None) -> Any:
    if isinstance(post, dict):
        return post.get(key, default)
    return getattr(post, key, default)


def _safe_filename(value: str, *, limit: int = 65) -> str:
    """Windows-safe, short enough to use under a deep user project directory."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" .")[:limit].strip(" .")
    if not text:
        return "Книга"
    if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", text, flags=re.I):
        text = "_" + text
    return text


def _format_scheduled(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value or "").replace("T", " ")[:19]


def export_boosty_parts_txt(
    posts: Iterable[Any],
    destination: str | Path,
    *,
    book_title: str,
    rulate_book_id: int = 0,
    creator_slug: str = "",
    project_id: int | None = None,
    account_id: int | None = None,
    level_names: dict[int, str] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> BoostyTxtExportResult:
    """Write one plain-text file per prepared post, plus a copy-friendly index.

    ``posts`` can be DB dictionaries or unsaved BoostyPlannedPost instances.
    The body in each TXT is byte-for-byte identical to the saved Unicode body
    after decoding UTF-8 BOM; no heading or metadata is prepended to the body.
    """
    batch = list(posts)
    if not batch:
        raise ValueError("Нет частей для выгрузки в TXT")
    if not str(book_title or "").strip():
        raise ValueError("Не указано название книги")
    prepared = []
    numbers: set[int] = set()
    for post in batch:
        part = int(_field(post, "part_number") or 0)
        start = int(_field(post, "first_chapter_index") or 0)
        end = int(_field(post, "last_chapter_index") or 0)
        if part < 1 or start < 1 or end < start:
            raise ValueError(f"Неверный номер части или диапазон глав: {part}, {start}–{end}")
        if part in numbers:
            raise ValueError(f"Часть {part} присутствует дважды: выгрузка остановлена")
        numbers.add(part)
        if project_id is not None and int(_field(post, "project_id") or 0) != int(project_id):
            raise ValueError(f"Часть {part} принадлежит другой книге")
        if account_id is not None and int(_field(post, "account_id") or 0) != int(account_id):
            raise ValueError(f"Часть {part} принадлежит другому Boosty-аккаунту")
        title = str(_field(post, "title") or "").strip()
        body = _field(post, "body_text")
        if not title or not isinstance(body, str) or not body.strip():
            raise ValueError(f"Часть {part} не содержит заголовка или подготовленного текста")
        prepared.append((part, start, end, title, body, post))
    prepared.sort(key=lambda p: (p[0], p[1]))

    target_root = Path(destination).expanduser()
    target_root.mkdir(parents=True, exist_ok=True)
    if not target_root.is_dir():
        raise ValueError("Выберите папку для выгрузки")
    suffix = f"_R{int(rulate_book_id)}" if int(rulate_book_id or 0) > 0 else ""
    folder_stem = f"Boosty_TXT_{_safe_filename(book_title, limit=40)}{suffix}_{datetime.now():%Y%m%d_%H%M%S}"
    folder_stem = _safe_filename(folder_stem, limit=105)
    final = target_root / folder_stem
    serial = 2
    while final.exists():
        final = target_root / f"{folder_stem}_{serial}"
        serial += 1

    staging = Path(tempfile.mkdtemp(prefix="._boosty_txt_", dir=target_root))
    total_chars = 0
    index_lines = [
        f"Книга: {book_title}",
        f"Rulate ID: {int(rulate_book_id or 0) or 'не задан'}",
        f"Boosty: {creator_slug or 'не задан'}",
        f"Количество частей: {len(prepared)}",
        "",
        "В файлах частей находится ТОЛЬКО текст поста с заголовками глав, без заголовка Boosty.",
        "Заголовок поста и плановые дата/доступ указаны ниже отдельно.",
        "Экспорт TXT не публикует посты и не изменяет их статусы в программе.",
        "Статус 'uncertain' означает: сначала проверьте Boosty, чтобы не создать дубль.",
        "",
    ]
    column_names = ["Часть", "Файл TXT", "Заголовок для Boosty", "Главы", "Символов", "Статус в программе",
                    "Плановая дата", "Доступ", "Уровень подписки"]
    try:
        with (staging / "00_ПЛАН_ЧАСТЕЙ.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(column_names)
            for position, (part, start, end, title, body, post) in enumerate(prepared, start=1):
                filename = f"Часть_{part:04d}_Главы_{start:05d}-{end:05d}.txt"
                # newline='' preserves exactly the original body paragraph breaks
                # on Windows as well as on Linux. BOM is for Windows Notepad.
                with (staging / filename).open("w", encoding="utf-8-sig", newline="") as out:
                    out.write(body)
                total_chars += len(body)
                status = str(_field(post, "status") or "preview")
                level = str(_field(post, "subscription_level_name") or "")
                level_id = int(_field(post, "subscription_level_id") or 0)
                if not level and level_names and level_id:
                    level = str(level_names.get(level_id) or "")
                scheduled = _format_scheduled(_field(post, "scheduled_at"))
                access = str(_field(post, "access_mode") or "")
                index_lines.extend([
                    f"Часть {part} — главы {start}–{end}",
                    f"Заголовок Boosty: {title}",
                    f"Файл TXT: {filename}",
                    f"Статус в программе: {status}",
                    f"Плановая дата: {scheduled}",
                    f"Доступ: {access}" + (f" / {level}" if level else ""),
                    "",
                ])
                writer.writerow([part, filename, title, f"{start}–{end}", len(body), status,
                                 scheduled, access, level])
                if progress is not None:
                    progress(position, len(prepared))
        with (staging / "00_ЗАГОЛОВКИ_И_ДАТЫ.txt").open("w", encoding="utf-8-sig", newline="") as out:
            out.write("\n".join(index_lines))
        # The destination is committed only when all files were successfully written.
        os.rename(staging, final)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return BoostyTxtExportResult(directory=final, part_count=len(prepared), char_count=total_chars)


def export_saved_boosty_parts_txt(
    store: Any,
    destination: str | Path,
    *,
    project_id: int,
    account_id: int,
    post_ids: Iterable[int],
    book_title: str,
    rulate_book_id: int = 0,
    creator_slug: str = "",
    progress: Callable[[int, int], None] | None = None,
) -> BoostyTxtExportResult:
    """Export selected DB posts without rebuilding or editing chapter text."""
    ids = [int(value) for value in post_ids]
    if not ids:
        raise ValueError("Нет выбранных частей для экспорта")
    if len(ids) != len(set(ids)):
        raise ValueError("Одна часть выбрана несколько раз")
    # Fetch one at a time (not all books' multi-megabyte translated bodies).
    posts = (store.get_boosty_post(post_id) for post_id in ids)
    return export_boosty_parts_txt(
        posts, destination, book_title=book_title, rulate_book_id=rulate_book_id,
        creator_slug=creator_slug, project_id=project_id, account_id=account_id,
        progress=progress,
    )
