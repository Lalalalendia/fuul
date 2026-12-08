"""Safe, catalog-aware source links without importing a second book database.

Only project_sources and a small mapping in projects.sqlite3 are writable.
Full Cycle's local source parser retains the original ID space; a linked China
Manager chapter list is snapshotted read-only before a text parse begins.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

from full_cycle_app.books.activation import (
    _backup_before_first_link, _safe_catalog_data, _source_from_book,
)
from full_cycle_app.books.portfolio import _open_existing_read_only
from full_cycle_app.sources.urls import source_url_identity


@dataclass(frozen=True)
class SourceAttachment:
    project_source_id: int
    created: bool
    chapter_count: int
    backup_path: str
    updated: bool = False


def _toc_hash(entries: list[dict]) -> str:
    stable = [
        (int(item["chapter_index"]), str(item["chapter_title"]), str(item["chapter_url"]))
        for item in entries
    ]
    return hashlib.sha256(json.dumps(stable, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _read_external_toc(
    path: Path, book_id: int, *, created_at: str, cn_title: str,
    source_url: str,
) -> list[dict[str, Any]]:
    """Read a verified book's exact source TOC; never write the catalog."""
    if not path.is_file():
        raise ValueError(f"База China Manager не найдена: {path}")
    with _open_existing_read_only(path) as db:
        if db is None:
            raise ValueError("Внешняя база недоступна")
        for table in ("books", "book_sources", "book_toc_entries"):
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                raise ValueError(f"Внешняя база не содержит {table}")
        book = db.execute(
            "SELECT created_at,cn_title FROM books WHERE id=?", (int(book_id),)
        ).fetchone()
        if (book is None or str(book["created_at"]) != str(created_at)
                or str(book["cn_title"] or "") != str(cn_title or "")):
            raise ValueError("Книга во внешнем каталоге заменена или изменена; связь нужно проверить")
        identity = source_url_identity(source_url)
        if not identity:
            raise ValueError("У книги некорректный адрес первоисточника")
        owned_source = db.execute(
            "SELECT book_url FROM book_sources WHERE book_id=?", (int(book_id),)
        ).fetchall()
        if not any(source_url_identity(r["book_url"]) == identity for r in owned_source):
            raise ValueError("Источник больше не принадлежит привязанной книге")
        rows = db.execute(
            "SELECT id,book_id,source_url,chapter_index,chapter_title,chapter_url,"
            "created_at,updated_at FROM book_toc_entries WHERE book_id=? "
            "ORDER BY chapter_index,id", (int(book_id),)
        ).fetchall()
    result: list[dict[str, Any]] = []
    seen_index: set[int] = set()
    seen_urls: set[str] = set()
    for row in rows:
        d = dict(row)
        if source_url_identity(d["source_url"]) != identity:
            continue
        index = int(d["chapter_index"] or 0)
        url = str(d["chapter_url"] or "").strip()
        if index <= 0 or not url or index in seen_index or url in seen_urls:
            raise ValueError("В оглавлении встречаются пустые или повторяющиеся главы; сбор остановлен")
        seen_index.add(index)
        seen_urls.add(url)
        result.append(d)
    if not result:
        raise ValueError("В выбранном первоисточнике нет оглавления; сначала соберите его в China Manager")
    return result


def source_toc_entries(source: dict, internal_db_path: Path | str) -> list[dict]:
    """Return TOC in the correct namespace, without trusting a numeric ID alone."""
    source_id = int(source.get("source_book_id") or 0)
    if source_id <= 0:
        return []
    catalog_kind = str(source.get("catalog_kind") or "")
    if catalog_kind:
        if catalog_kind not in ("standalone", "external"):
            raise ValueError("Неизвестный тип связанного каталога")
        db_path = (
            Path(internal_db_path).parent.parent / "china_projects.sqlite3"
            if catalog_kind == "standalone"
            else Path(source["catalog_db_path"])
        )
        if not db_path.is_absolute():
            raise ValueError("Для внешнего каталога нужен абсолютный путь")
        if int(source.get("catalog_book_id") or 0) != source_id:
            raise ValueError("Идентификатор источника не совпадает со связью каталога")
        toc = _read_external_toc(
            db_path, source_id,
            created_at=str(source.get("catalog_created_at") or ""),
            cn_title=str(source.get("catalog_cn_title") or ""),
            source_url=str(source.get("source_url") or ""),
        )
        anchor_count = int(source.get("toc_anchor_count") or 0)
        if (anchor_count < 1 or len(toc) < anchor_count
                or _toc_hash(toc[:anchor_count]) != str(source.get("toc_anchor_hash") or "")):
            raise ValueError("Оглавление внешнего каталога изменилось не только в конце; нужна ручная сверка глав")
        return toc
    from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
    db = ChineseProjectsDatabase(internal_db_path)
    try:
        return db.get_book_toc_entries(source_id)
    finally:
        db.close()


def attach_catalog_source(
    store, *, data_dir: str | Path, project_id: int, catalog: str,
    book_id: int, external_china_db: str | Path | None = None,
) -> SourceAttachment:
    """Attach a single source only after an explicit, verified book-project link.

    Never reassign an existing source with chapters; never populate an internal
    China book row. External catalog files are always opened in read-only mode.
    """
    root = Path(data_dir)
    kind, stored_path, book = _safe_catalog_data(root, catalog, int(book_id), external_china_db)
    if kind not in ("standalone", "external"):
        raise ValueError("Встроенный каталог уже работает со штатным сборщиком")
    info = _source_from_book(book)
    if info is None:
        raise ValueError("У книги нет пригодного источника с ID сайта")
    db_path = (root / "china_projects.sqlite3") if kind == "standalone" else Path(stored_path)
    toc = _read_external_toc(
        db_path, int(book_id), created_at=str(book["created_at"]),
        cn_title=str(book.get("cn_title") or ""), source_url=str(info["url"]),
    )
    pid = int(project_id)
    bid = int(book_id)
    if pid <= 0 or bid <= 0:
        raise ValueError("Некорректные идентификаторы книги и проекта")
    with store._lock:
        db = store._conn
        mapping = db.execute(
            "SELECT catalog_created_at,catalog_cn_title FROM book_catalog_links "
            "WHERE project_id=? AND catalog_kind=? AND catalog_path=? AND catalog_book_id=?",
            (pid, kind, stored_path, bid),
        ).fetchone()
        if mapping is None:
            raise ValueError("Сначала свяжите именно эту книгу с проектом Rulate")
        if (str(mapping["catalog_created_at"]) != str(book["created_at"])
                or str(mapping["catalog_cn_title"] or "") != str(book.get("cn_title") or "")):
            raise ValueError("Книга каталога заменена или изменена; подтверждённая связь более не действует")
        sources = db.execute(
            "SELECT ps.id,ps.source_book_id,ps.source_url,ps.is_primary,"
            "ps.toc_count,l.catalog_kind,l.catalog_path,l.catalog_book_id,"
            "l.catalog_created_at,l.catalog_cn_title,l.toc_anchor_count,l.toc_anchor_hash "
            "FROM project_sources ps LEFT JOIN project_source_catalog_links l "
            "ON l.project_source_id=ps.id WHERE ps.project_id=? ORDER BY ps.id", (pid,),
        ).fetchall()
        identity = source_url_identity(info["url"])
        same = [r for r in sources if source_url_identity(r["source_url"]) == identity]
        if same:
            row = same[0]
            if (row["catalog_kind"] == kind and row["catalog_path"] == stored_path
                    and int(row["catalog_book_id"] or 0) == bid):
                raw = dict(row)
                raw["catalog_db_path"] = stored_path
                source_toc_entries(raw, root / "source_parser" / "china_projects.db")
                if len(toc) > int(row["toc_anchor_count"]):
                    backup = _backup_before_first_link(store)
                    try:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute("UPDATE project_source_catalog_links SET toc_anchor_count=?,toc_anchor_hash=? "
                                   "WHERE project_source_id=?", (len(toc), _toc_hash(toc), int(row["id"])))
                        db.execute("UPDATE project_sources SET toc_count=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                   (len(toc), int(row["id"])))
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise
                    return SourceAttachment(int(row["id"]), False, len(toc), backup, updated=True)
                return SourceAttachment(int(row["id"]), False, len(toc), "")
            raise ValueError("У проекта уже есть источник по этому адресу. Его данные нельзя перепривязать автоматически")
        # Legacy dialog selects a source by source_book_id, not source-row ID.
        # For now allow the adapter only for projects with no other sources;
        # this prevents accidental chapter/translation attribution by ID.
        if sources:
            raise ValueError("У проекта уже есть другой источник. Автодобавление отключено, чтобы не смешать главы")
        backup = _backup_before_first_link(store)
        try:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,"
                "external_book_id,toc_count,is_primary,auto_check) "
                "VALUES (?,?,?,?,?,?,1,0)",
                (pid,bid,info["url"],info["domain"],info["external_id"],len(toc)),
            )
            source_id = int(cur.lastrowid)
            db.execute(
                "INSERT INTO project_source_catalog_links("
                "project_source_id,catalog_kind,catalog_path,catalog_book_id,"
                "catalog_created_at,catalog_cn_title,toc_anchor_count,toc_anchor_hash) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (source_id,kind,stored_path,bid,str(book["created_at"]),
                 str(book.get("cn_title") or ""),len(toc),_toc_hash(toc)),
            )
            db.execute("UPDATE projects SET stage='source',status='toc_ready' WHERE id=?", (pid,))
            db.commit()
        except Exception:
            db.rollback()
            raise
    return SourceAttachment(source_id, True, len(toc), backup)
