"""Unified book view without migrating or writing either legacy SQLite database.

The existing identifiers and tables remain authoritative.  Only a *proven*
one-to-one relationship is joined: an existing project_sources.source_book_id
or an exact numeric Rulate book ID in the Chinese catalog's rulate_url.
Titles, fuzzy matching, and positional guesses never merge records.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import re
import sqlite3
from typing import Any, Iterator
from urllib.parse import urlsplit


CatalogKey = tuple[str, int]  # ("full"|"standalone", book ID from that file)


@dataclass(frozen=True)
class BookPortfolioSnapshot:
    books: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    china_count: int
    project_count: int
    linked_count: int
    ambiguous_count: int


@contextmanager
def _open_existing_read_only(path: Path) -> Iterator[sqlite3.Connection | None]:
    """Never create an absent database or run implicit schema migrations."""
    if not path.is_file():
        yield None
        return
    # In WAL mode, immutable=1 would ignore uncheckpointed writes; never use it.
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")  # stable read snapshot; no write transaction
        yield connection
    finally:
        connection.close()


def _rulate_id(url: str) -> int:
    """A verified Rulate URL; never infer ownership from book titles."""
    value = str(url or "").strip()
    if not value:
        return 0
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme.lower() not in {"http", "https"} or host not in {
            "rulate.ru", "www.rulate.ru", "tl.rulate.ru", "www.tl.rulate.ru"
        }:
            return 0
        matched = re.fullmatch(r"/book/(\d+)/?", parsed.path)
        return int(matched.group(1)) if matched and int(matched.group(1)) > 0 else 0
    except (ValueError, OverflowError):
        return 0


def _ensure_table(conn: sqlite3.Connection, name: str, database: Path) -> None:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is None:
        raise ValueError(f"Неверная структура базы {database.name}: нет таблицы {name}")


def _read_china_catalog(path: Path, catalog: str) -> tuple[dict[CatalogKey, dict[str, Any]], str | None]:
    with _open_existing_read_only(path) as conn:
        if conn is None:
            return {}, "База китайского каталога пока отсутствует; существующие проекты Rulate доступны."
        for name in ("books", "book_toc_entries", "book_sources"):
            _ensure_table(conn, name, path)
        rows = conn.execute(
            """SELECT id, cn_title, ru_title, en_title, chapter_count,
                      rulate_url, rulate_status, notes, created_at
                 FROM books ORDER BY id"""
        ).fetchall()
        toc_counts = {
            int(row["book_id"]): int(row["total"])
            for row in conn.execute(
                "SELECT book_id, COUNT(*) AS total FROM book_toc_entries GROUP BY book_id"
            )
        }
        first_source: dict[int, str] = {}
        known_sources: dict[int, set[str]] = {}
        for row in conn.execute(
            """SELECT book_id, book_url FROM book_sources
               ORDER BY book_id, is_primary DESC, id"""
        ):
            bid = int(row["book_id"])
            url = str(row["book_url"] or "")
            first_source.setdefault(bid, url)
            known_sources.setdefault(bid, set()).add(_source_identity(url))
    books: dict[CatalogKey, dict[str, Any]] = {}
    for row in rows:
        book = dict(row)
        bid = int(book["id"])
        book["toc_count"] = toc_counts.get(bid, 0)
        book["source_url"] = first_source.get(bid, "")
        book["source_identities"] = known_sources.get(bid, set())
        book["catalog"] = catalog
        book["catalog_db_path"] = os.path.normcase(str(path.expanduser().resolve())) if catalog == "external" else ""
        books[(catalog, bid)] = book
    return books, None


def _china_books(
    data_dir: Path, external_china_db: Path | None = None,
) -> tuple[dict[CatalogKey, dict[str, Any]], list[str]]:
    # These are independently created catalogs. Their numeric IDs can overlap;
    # never treat a standalone China Manager ID as the Full Cycle source_book_id.
    internal, warning = _read_china_catalog(
        data_dir / "source_parser" / "china_projects.db", "full"
    )
    standalone_path = data_dir / "china_projects.sqlite3"
    standalone, _ignored_optional_warning = _read_china_catalog(
        standalone_path, "standalone"
    )
    external: dict[CatalogKey, dict[str, Any]] = {}
    warnings: list[str] = []
    if external_china_db is not None:
        external_path = Path(external_china_db).expanduser().resolve()
        standard_paths = {
            (data_dir / "source_parser" / "china_projects.db").resolve(),
            standalone_path.resolve(),
        }
        if external_path not in standard_paths:
            external, external_warning = _read_china_catalog(external_path, "external")
            if external_warning:
                warnings.append(f"Выбранная внешняя БД не найдена: {external_path}")
    # A standalone China Manager database is optional, unlike the regular
    # internal catalog path used by Full Cycle's parser.
    if warning and not (standalone or external):
        warnings.append(warning)
    return {**internal, **standalone, **external}, warnings


def _projects(data_dir: Path) -> tuple[dict[int, dict[str, Any]], str | None]:
    path = data_dir / "projects.sqlite3"
    with _open_existing_read_only(path) as conn:
        if conn is None:
            return {}, "База Full Cycle App пока отсутствует; каталог первоисточников доступен."
        for name in ("projects", "project_sources", "source_chapters", "rulate_chapters"):
            _ensure_table(conn, name, path)
        projects = {
            int(row["id"]): dict(row)
            for row in conn.execute(
                """SELECT p.id, p.title_ru, p.rulate_book_id, p.rulate_url,
                          p.account_id, p.lifecycle_status, p.stage, p.status,
                          p.rulate_chapter_count, COALESCE(a.login, '') AS account_login
                   FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id
                   ORDER BY p.id"""
            )
        }
        # All existing source->book links; do NOT silently pick a single match
        # from distinct Chinese book IDs for one project.
        preferred_source: dict[int, int] = {}
        source_query = (
            "SELECT ps.id,ps.project_id,ps.source_book_id,ps.source_url,ps.is_primary,"
            "scl.catalog_kind FROM project_sources ps "
            "LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id "
            "ORDER BY ps.project_id,ps.is_primary DESC,ps.id"
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_source_catalog_links'").fetchone()
            else "SELECT id,project_id,source_book_id,source_url,is_primary,NULL AS catalog_kind "
                 "FROM project_sources ORDER BY project_id,is_primary DESC,id"
        )
        for row in conn.execute(source_query):
            pid = int(row["project_id"])
            if pid not in projects:
                continue
            sid = int(row["source_book_id"] or 0)
            if sid > 0 and not row["catalog_kind"]:
                projects[pid].setdefault("source_refs", []).append((sid, str(row["source_url"] or "")))
            projects[pid]["source_count"] = int(projects[pid].get("source_count") or 0) + 1
            preferred_source.setdefault(pid, int(row["id"]))
        # The main source determines counts, preventing duplicate chapter totals
        # when several source sites contain the same chapters.
        by_source = {source_id: pid for pid, source_id in preferred_source.items()}
        for row in conn.execute(
            """SELECT project_source_id,
                      SUM(CASE WHEN text_len>0 THEN 1 ELSE 0 END) AS collected,
                      SUM(CASE WHEN translated_text_len>0 AND
                             translation_status IN ('translated','edited')
                          THEN 1 ELSE 0 END) AS translated
               FROM source_chapters GROUP BY project_source_id"""
        ):
            source_id = int(row["project_source_id"])
            # Avoid one SQL round trip per book.
            pid = by_source.get(source_id)
            if pid is not None:
                projects[pid]["collected"] = int(row["collected"] or 0)
                projects[pid]["translated"] = int(row["translated"] or 0)
        for row in conn.execute(
            "SELECT project_id, COUNT(*) AS total FROM rulate_chapters GROUP BY project_id"
        ):
            pid = int(row["project_id"])
            if pid in projects:
                projects[pid]["rulate_in_db"] = int(row["total"] or 0)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='boosty_project_settings'").fetchone():
            for row in conn.execute(
                """SELECT s.project_id, a.creator_slug FROM boosty_project_settings s
                   JOIN boosty_accounts a ON a.id = s.account_id"""
            ):
                pid = int(row["project_id"])
                if pid in projects:
                    projects[pid]["boosty_account"] = str(row["creator_slug"] or "")
        # Optional additive mapping table is absent in old databases until the
        # first startup with this release; the read-only view stays compatible.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='book_catalog_links'").fetchone():
            for row in conn.execute(
                "SELECT project_id,catalog_kind,catalog_path,catalog_book_id,"
                "catalog_created_at,catalog_cn_title FROM book_catalog_links"
            ):
                pid = int(row["project_id"])
                if pid in projects:
                    projects[pid]["explicit_link"] = dict(row)
        # Boosty is optional on historical databases. Only confirmed publications
        # count as posted, not queued, scheduled, or uncertain attempts.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='boosty_posts'").fetchone():
            for row in conn.execute(
                """SELECT project_id, COUNT(*) AS total FROM boosty_posts
                   WHERE status='published' AND confirmation_method IN ('browser','manual')
                   GROUP BY project_id"""
            ):
                pid = int(row["project_id"])
                if pid in projects:
                    projects[pid]["boosty_posts"] = int(row["total"] or 0)
    return projects, None


def _source_identity(url: str) -> str:
    try:
        parsed = urlsplit(str(url or "").strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        host = parsed.hostname.casefold().removeprefix("www.")
        return f"{host}{parsed.path.rstrip('/') or '/'}?{parsed.query}"
    except (ValueError, OverflowError):
        return ""


def _candidate_links(
    china: dict[CatalogKey, dict[str, Any]], projects: dict[int, dict[str, Any]]
) -> tuple[dict[int, CatalogKey], set[int], set[CatalogKey]]:
    """Prefer verified explicit links over carefully checked legacy heuristics.

    File path, catalog record creation timestamp and original title guard
    against an external SQLite file being replaced with a different catalog
    whose integer book IDs happen to be identical.
    """
    by_rulate: dict[int, set[CatalogKey]] = {}
    for bid, book in china.items():
        rid = _rulate_id(str(book.get("rulate_url") or ""))
        if rid:
            by_rulate.setdefault(rid, set()).add(bid)

    explicit: dict[int, CatalogKey] = {}
    ambiguous_projects: set[int] = set()
    ambiguous_china: set[CatalogKey] = set()
    for pid, project in projects.items():
        link = project.get("explicit_link")
        if not link:
            continue
        key = (str(link["catalog_kind"]), int(link["catalog_book_id"]))
        book = china.get(key)
        if (
            book is not None
            and str(book.get("catalog_db_path") or "") == str(link["catalog_path"] or "")
            and str(book.get("created_at") or "") == str(link["catalog_created_at"])
            and str(book.get("cn_title") or "") == str(link["catalog_cn_title"] or "")
            and (
                not _rulate_id(str(book.get("rulate_url") or ""))
                or _rulate_id(str(book.get("rulate_url") or "")) == int(project.get("rulate_book_id") or 0)
            )
        ):
            explicit[pid] = key
        else:
            ambiguous_projects.add(pid)
            if book is not None:
                ambiguous_china.add(key)
    reserved = set(explicit.values())
    candidates_by_project: dict[int, set[CatalogKey]] = {}
    for pid, project in projects.items():
        source_ids: set[CatalogKey] = set()
        for source_id, source_url in project.get("source_refs") or ():
            book = china.get(("full", source_id))
            identity = _source_identity(source_url)
            if book and identity and identity in book.get("source_identities", set()):
                source_ids.add(("full", source_id))
            elif book and book.get("source_identities"):
                ambiguous_projects.add(pid)
                ambiguous_china.add(("full", source_id))
        remote_ids = by_rulate.get(int(project.get("rulate_book_id") or 0), set())
        candidates = source_ids | remote_ids
        if pid in explicit:
            # The operator has already confirmed this catalog identity.
            # Other records with the same Rulate URL are not auto-merged.
            ambiguous_china.update(candidates - {explicit[pid]})
            continue
        candidates_by_project[pid] = candidates
        if len(candidates) > 1 or candidates & reserved:
            ambiguous_projects.add(pid)
            ambiguous_china.update(candidates)
    reverse: dict[CatalogKey, set[int]] = {}
    for pid, candidates in candidates_by_project.items():
        for bid in candidates:
            reverse.setdefault(bid, set()).add(pid)
    links = dict(explicit)
    for pid, candidates in candidates_by_project.items():
        if len(candidates) != 1 or pid in ambiguous_projects:
            continue
        bid = next(iter(candidates))
        if len(reverse[bid]) != 1 or bid in reserved:
            ambiguous_projects.add(pid)
            ambiguous_china.add(bid)
            continue
        links[pid] = bid
    for pid in ambiguous_projects:
        ambiguous_china.update(candidates_by_project.get(pid, set()))
    return links, ambiguous_projects, ambiguous_china


def _load_funnel_choices(data_dir: Path) -> dict[tuple[str, str, int], dict[str, str]]:
    with _open_existing_read_only(data_dir / "projects.sqlite3") as conn:
        if conn is None or not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='book_funnel_choices'"
        ).fetchone():
            return {}
        return {
            (str(row["catalog_kind"]), str(row["catalog_path"]), int(row["catalog_book_id"])): dict(row)
            for row in conn.execute(
                "SELECT catalog_kind,catalog_path,catalog_book_id,catalog_created_at,"
                "catalog_cn_title,stage FROM book_funnel_choices"
            )
        }


def _set_book_funnel(row: dict[str, Any], choices: dict) -> None:
    pid = int(row["project_id"])
    key = (str(row.get("catalog") or ""), str(row.get("catalog_db_path") or ""),
           int(row.get("china_book_id") or 0))
    selection = choices.get(("project", "", pid)) if pid > 0 else None
    if selection is None and pid == 0 and key[0] and key[2] > 0:
        selection = choices.get(key)
        if selection is not None and (
            str(selection["catalog_created_at"]) != str(row.get("catalog_created_at") or "")
            or str(selection["catalog_cn_title"]) != str(row.get("catalog_cn_title") or "")
        ):
            row["needs_review"] = True
            selection = None
    explicit = str(selection["stage"]) if selection else ""
    if pid > 0:
        # Legacy lifecycle is authoritative for execution, even when another
        # tab has changed it since a book-first selection was saved.
        if row["lifecycle_status"] == "active":
            stage = "active"
        else:
            stage = explicit if explicit in ("found", "selected", "excluded", "paused") else "paused"
    elif explicit:
        stage = explicit
    elif row["rulate_status"] == "taken":
        stage = "excluded"
    elif row["rulate_status"] == "mine":
        stage = "selected"
    else:
        stage = "found"
    row["funnel_stage"] = stage
    row["funnel_explicit"] = explicit
    row["funnel_label"] = {
        "found": "\u041d\u0430\u0439\u0434\u0435\u043d\u0430",
        "selected": "\u041e\u0442\u043e\u0431\u0440\u0430\u043d\u0430",
        "active": "\u0410\u043a\u0442\u0438\u0432\u043d\u0430\u044f",
        "excluded": "\u041d\u0435 \u043d\u0430\u0448\u0430",
        "paused": "\u041e\u0442\u043b\u043e\u0436\u0435\u043d\u0430",
    }[stage]
    row["next_action"] = _next_action(row)
    row["state_label"] = _state_label(row)


def _next_action(book: dict[str, Any]) -> str:
    if book.get("funnel_stage") == "excluded":
        return "\u041d\u0435 \u043d\u0430\u0448\u0430"
    if book.get("funnel_stage") == "paused":
        return "\u041e\u0442\u043b\u043e\u0436\u0435\u043d\u0430"
    if book.get("funnel_stage") == "selected" and book["project_id"] > 0:
        return "\u041f\u0435\u0440\u0435\u0432\u0435\u0441\u0442\u0438 \u0432 \u0430\u043a\u0442\u0438\u0432\u043d\u044b\u0435"
    if book.get("funnel_stage") == "found" and book["project_id"] > 0:
        return "\u0412\u044b\u0431\u0440\u0430\u0442\u044c \u044d\u0442\u0430\u043f"
    if book["lifecycle_status"] == "archive":
        return "Архив"
    if book["needs_review"]:
        return "Сверить связи книг"
    if book["project_id"] == 0:
        status = book["rulate_status"]
        if status == "taken":
            return "Не наша — архив"
        if status == "unknown":
            return "Проверить регистрацию"
        return "Привязать к Rulate"
    if (book["project_id"] > 0 and book["catalog"] in ("standalone", "external")
            and not book.get("source_linked")):
        return "Подключить оглавление China Manager"
    if book["collected"] == 0:
        return "Собрать главы"
    if book["translated"] < book["collected"]:
        return "Перевести главы"
    return "Проверить публикацию"


def _state_label(book: dict[str, Any]) -> str:
    if book["needs_review"]:
        return "Спорные связи"
    if book["lifecycle_status"] == "archive":
        return "Архив"
    if book["lifecycle_status"] == "completed":
        return "Завершена"
    if book["project_id"] > 0:
        return "В работе"
    return {
        "mine": "Наша, без проекта",
        "free": "Свободна",
        "taken": "Не наша",
        "unknown": "Не проверена",
    }.get(book["rulate_status"], "Не проверена")


def load_book_portfolio(
    data_dir: Path | str, *, external_china_db: Path | str | None = None,
) -> BookPortfolioSnapshot:
    """Read existing databases; never change their schema or user rows."""
    root = Path(data_dir)
    china, china_warnings = _china_books(root, Path(external_china_db) if external_china_db else None)
    projects, project_warning = _projects(root)
    links, ambiguous_projects, ambiguous_china = _candidate_links(china, projects)
    merged: list[dict[str, Any]] = []
    linked_china = set(links.values())
    for pid, project in projects.items():
        bid = links.get(pid)
        book = china.get(bid, {}) if bid else {}
        row = {
            "key": f"project:{pid}",
            "china_book_id": bid[1] if bid else 0,
            "catalog": bid[0] if bid else "",
            "catalog_db_path": str(book.get("catalog_db_path") or ""),
            "catalog_created_at": str(book.get("created_at") or ""),
            "catalog_cn_title": str(book.get("cn_title") or ""),
            "project_id": pid,
            "title": str(book.get("ru_title") or project["title_ru"] or book.get("cn_title") or ""),
            "cn_title": str(book.get("cn_title") or ""),
            "rulate_id": int(project.get("rulate_book_id") or 0),
            "rulate_status": str(book.get("rulate_status") or "mine").lower(),
            "lifecycle_status": str(project.get("lifecycle_status") or "active").lower(),
            "account": str(project.get("account_login") or ""),
            "boosty_account": str(project.get("boosty_account") or ""),
            "toc_count": int(book.get("toc_count") or project.get("rulate_chapter_count") or 0),
            "collected": int(project.get("collected") or 0),
            "translated": int(project.get("translated") or 0),
            "rulate_in_db": int(project.get("rulate_in_db") or 0),
            "boosty_posts": int(project.get("boosty_posts") or 0),
            "source_url": str(book.get("source_url") or ""),
            "source_linked": bool(project.get("source_count")),
            "needs_review": pid in ambiguous_projects,
            "origin": "Full Cycle + China Manager" if bid and bid[0] != "full" else "Обе базы" if bid else "Full Cycle App",
        }
        row["next_action"] = _next_action(row)
        row["state_label"] = _state_label(row)
        merged.append(row)
    for bid, book in china.items():
        if bid in linked_china:
            continue
        row = {
            "key": f"{bid[0]}:{bid[1]}",
            "china_book_id": bid[1],
            "catalog": bid[0],
            "catalog_db_path": str(book.get("catalog_db_path") or ""),
            "catalog_created_at": str(book.get("created_at") or ""),
            "catalog_cn_title": str(book.get("cn_title") or ""),
            "project_id": 0,
            "title": str(book.get("ru_title") or book.get("cn_title") or book.get("en_title") or f"Книга {bid}"),
            "cn_title": str(book.get("cn_title") or ""),
            "rulate_id": _rulate_id(str(book.get("rulate_url") or "")),
            "rulate_status": str(book.get("rulate_status") or "unknown").lower(),
            "lifecycle_status": "candidate",
            "account": "",
            "boosty_account": "",
            "toc_count": int(book.get("toc_count") or book.get("chapter_count") or 0),
            "collected": 0,
            "translated": 0,
            "rulate_in_db": 0,
            "boosty_posts": 0,
            "source_url": str(book.get("source_url") or ""),
            "source_linked": False,
            "needs_review": bid in ambiguous_china,
            "origin": "Каталог Full Cycle" if bid[0] == "full" else "China Manager" if bid[0] == "standalone" else "Внешний China Manager",
        }
        row["next_action"] = _next_action(row)
        row["state_label"] = _state_label(row)
        merged.append(row)
    choices = _load_funnel_choices(root)
    for row in merged:
        _set_book_funnel(row, choices)
    merged.sort(key=lambda b: (b["title"].casefold(), b["key"]))
    warnings = tuple(w for w in (*china_warnings, project_warning) if w)
    return BookPortfolioSnapshot(
        books=tuple(merged),
        warnings=warnings,
        china_count=len(china),
        project_count=len(projects),
        linked_count=len(links),
        ambiguous_count=len(ambiguous_projects) + len(ambiguous_china),
    )


def load_china_book_details(
    data_dir: Path | str, book_id: int, *, catalog: str = "full",
    external_china_db: Path | str | None = None, max_toc: int = 300,
) -> dict[str, Any] | None:
    """Read-only source-only book details, without initializing ChinaProjectsDatabase."""
    if int(book_id) <= 0:
        return None
    if catalog == "full":
        path = Path(data_dir) / "source_parser" / "china_projects.db"
    elif catalog == "standalone":
        path = Path(data_dir) / "china_projects.sqlite3"
    elif catalog == "external" and external_china_db is not None:
        path = Path(external_china_db)
    else:
        raise ValueError("Неизвестный каталог исходников")
    with _open_existing_read_only(path) as conn:
        if conn is None:
            return None
        row = conn.execute("SELECT * FROM books WHERE id=?", (int(book_id),)).fetchone()
        if row is None:
            return None
        book = dict(row)
        book["sources"] = [dict(r) for r in conn.execute(
            "SELECT * FROM book_sources WHERE book_id=? ORDER BY is_primary DESC,id",
            (int(book_id),),
        )]
        book["toc"] = [dict(r) for r in conn.execute(
            """SELECT chapter_index,chapter_title,chapter_url,source_url FROM book_toc_entries
               WHERE book_id=? ORDER BY chapter_index,id LIMIT ?""",
            (int(book_id), max(1, int(max_toc))),
        )]
        book["tags"] = [dict(r) for r in conn.execute(
            """SELECT a.raw_value,a.lang,m.cn_value,m.en_value,m.ru_value
               FROM book_tag_links b JOIN tag_aliases a ON a.id=b.tag_alias_id
               LEFT JOIN main_tags m ON m.id=a.main_tag_id
               WHERE b.book_id=? ORDER BY a.raw_value""", (int(book_id),),
        )] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='book_tag_links'"
        ).fetchone() else []
        return book
