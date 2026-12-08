"""Offline export of a Rulate account's book and chapter catalogue.

Only explicit metadata columns are read from SQLite. Neither downloaded chapter
HTML, translation/source texts, cover content, nor credentials are accessed.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


def _source_info(url: str, domain: str, *, kind: str, primary: bool = False) -> dict:
    clean_url = str(url or "").strip()
    host = str(domain or "").strip()
    if not host and clean_url:
        host = str(urlparse(clean_url).netloc or "").strip().lower()
    return {
        "url": clean_url,
        "domain": host,
        "primary": bool(primary),
        "kind": kind,
    }


def build_account_metadata_export(project_store, account_id: int) -> dict:
    """Read ALL books for one account, regardless of UI filters/selection.

    A single read transaction gives a consistent snapshot if a worker updates
    TOCs concurrently. Queries select titles/URLs/counts only, never text/BLOBs.
    """
    aid = int(account_id or 0)
    if aid <= 0:
        raise ValueError("Для экспорта выберите Rulate-аккаунт")

    with project_store._read_connection() as conn:
        conn.execute("BEGIN")
        try:
            account = conn.execute(
                "SELECT id, login, site_user_id, account_url "
                "FROM rulate_accounts WHERE id = ?",
                (aid,),
            ).fetchone()
            if account is None:
                raise ValueError("Выбранный Rulate-аккаунт не найден")

            projects = conn.execute(
                """
                SELECT id, rulate_book_id, title_ru, rulate_url, rulate_chapter_count,
                       rulate_bookmark_count, rulate_bookmark_checked_at
                FROM projects
                WHERE account_id = ?
                ORDER BY rulate_book_id ASC, id ASC
                """,
                (aid,),
            ).fetchall()
            source_rows = conn.execute(
                """
                SELECT ps.project_id, ps.source_url, ps.domain, ps.is_primary
                FROM project_sources ps
                JOIN projects p ON p.id = ps.project_id
                WHERE p.account_id = ?
                ORDER BY ps.project_id, ps.is_primary DESC, ps.id ASC
                """,
                (aid,),
            ).fetchall()
            discovery_rows = conn.execute(
                """
                SELECT p.id AS project_id, d.source_url, d.source_domain
                FROM projects p
                JOIN rulate_source_discovery d
                  ON d.account_id = p.account_id AND d.rulate_book_id = p.rulate_book_id
                WHERE p.account_id = ? AND d.scan_status = 'found'
                """,
                (aid,),
            ).fetchall()
            chapter_rows = conn.execute(
                """
                SELECT rc.project_id, rc.toc_order, rc.rulate_chapter_id,
                       rc.chapter_number, rc.chapter_title, rc.chapter_url
                FROM rulate_chapters rc
                JOIN projects p ON p.id = rc.project_id
                WHERE p.account_id = ?
                ORDER BY rc.project_id, rc.toc_order, rc.rulate_chapter_id
                """,
                (aid,),
            ).fetchall()
        finally:
            # Return the pooled read-only connection without an open transaction.
            conn.rollback()

    sources_by_project: dict[int, list[dict]] = {}
    source_urls_by_project: dict[int, set[str]] = {}
    for row in source_rows:
        pid = int(row["project_id"])
        url = str(row["source_url"] or "").strip()
        if not url:
            continue
        key = url.rstrip("/").casefold()
        if key in source_urls_by_project.setdefault(pid, set()):
            continue
        source_urls_by_project[pid].add(key)
        sources_by_project.setdefault(pid, []).append(
            _source_info(url, row["domain"], kind="linked", primary=bool(row["is_primary"]))
        )
    for row in discovery_rows:
        pid = int(row["project_id"])
        url = str(row["source_url"] or "").strip()
        if not url:
            continue
        key = url.rstrip("/").casefold()
        if key in source_urls_by_project.setdefault(pid, set()):
            continue
        source_urls_by_project[pid].add(key)
        sources_by_project.setdefault(pid, []).append(
            _source_info(url, row["source_domain"], kind="discovered")
        )

    chapters_by_project: dict[int, list[dict]] = {}
    # Avoid returning any column that might contain chapter text or HTML.
    book_ids_by_project = {int(p["id"]): int(p["rulate_book_id"]) for p in projects}
    for row in chapter_rows:
        pid = int(row["project_id"])
        book_id = book_ids_by_project[pid]
        chapter_id = int(row["rulate_chapter_id"] or 0)
        url = str(row["chapter_url"] or "").strip()
        if not url and book_id > 0 and chapter_id > 0:
            url = f"https://tl.rulate.ru/book/{book_id}/{chapter_id}"
        number = row["chapter_number"]
        chapters_by_project.setdefault(pid, []).append({
            "order": int(row["toc_order"] or 0),
            "rulate_chapter_id": chapter_id,
            "number": int(number) if number is not None else None,
            "title": str(row["chapter_title"] or ""),
            "url": url,
        })

    books: list[dict] = []
    exported_chapter_count = 0
    incomplete_books = 0
    for row in projects:
        pid = int(row["id"])
        book_id = int(row["rulate_book_id"] or 0)
        chapters = chapters_by_project.get(pid, [])
        count = max(0, int(row["rulate_chapter_count"] or 0))
        count_in_export = len(chapters)
        exported_chapter_count += count_in_export
        toc_complete = count > 0 and count_in_export == count
        # If there are zero known chapters and no saved TOC rows we cannot
        # distinguish a genuinely empty book from one never synchronized.
        # Treat that case as unknown, not as a verified complete catalogue.
        if not toc_complete:
            incomplete_books += 1
        book_sources = sources_by_project.get(pid, [])
        primary = next((item for item in book_sources if item["primary"]), None)
        primary = primary or (book_sources[0] if book_sources else None)
        books.append({
            "rulate_book_id": book_id,
            "title": str(row["title_ru"] or ""),
            "url": str(row["rulate_url"] or "").strip() or f"https://tl.rulate.ru/book/{book_id}",
            "source": primary["url"] if primary else None,
            "sources": book_sources,
            "chapter_count": count,
            "bookmark_count": (int(row["rulate_bookmark_count"])
                               if row["rulate_bookmark_count"] is not None else None),
            "bookmark_checked_at": str(row["rulate_bookmark_checked_at"] or ""),
            "exported_chapter_count": count_in_export,
            "toc_complete": toc_complete,
            "chapters": chapters,
        })

    return {
        "format": "rulate_account_metadata",
        "schema_version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "account": {
            "login": str(account["login"] or ""),
            "rulate_user_id": int(account["site_user_id"] or 0),
            "url": str(account["account_url"] or ""),
        },
        "book_count": len(books),
        "exported_chapter_count": exported_chapter_count,
        "books_with_incomplete_toc": incomplete_books,
        "books": books,
    }


def write_account_metadata_json(payload: dict, destination: str | Path) -> Path:
    """Safely save UTF-8 JSON; failures preserve the previous destination file."""
    target = Path(destination)
    if not target.name:
        raise ValueError("Не выбран файл для экспорта")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=target.parent,
            prefix=".rulate-metadata-", suffix=".tmp", delete=False,
        ) as file:
            temp_path = Path(file.name)
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, target)
        return target
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
