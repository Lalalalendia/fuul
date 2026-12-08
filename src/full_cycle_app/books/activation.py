"""Explicit, conservative bridge from a catalog book to a legacy Rulate project.

Full Cycle's project IDs and its Chinese catalog IDs remain independent.  A
link is a separate relation, never a rewrite of chapter, translation or
account rows.  User-supplied Rulate ownership is *not* verified on the site.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from full_cycle_app.books.portfolio import _rulate_id, load_china_book_details
from full_cycle_app.sources.urls import source_url_identity, normalize_source_url


@dataclass(frozen=True)
class ActivationResult:
    project_id: int
    created_project: bool
    catalog_link_created: bool
    attached_source: bool
    backup_path: str
    message: str


def catalog_location(data_dir: Path, catalog: str, external_china_db: str | Path | None) -> tuple[str, str, Path]:
    root = Path(data_dir).resolve()
    if catalog == "full":
        return catalog, "", root / "source_parser" / "china_projects.db"
    if catalog == "standalone":
        return catalog, "", root / "china_projects.sqlite3"
    if catalog == "external" and external_china_db:
        path = Path(external_china_db).expanduser().resolve()
        return catalog, os.path.normcase(str(path)), path
    raise ValueError("Неверно выбран каталог книги")


def _safe_catalog_data(data_dir: Path, catalog: str, book_id: int, external_china_db: str | Path | None):
    kind, catalog_path, db_path = catalog_location(data_dir, catalog, external_china_db)
    if not db_path.is_file():
        raise ValueError(f"База каталога не найдена: {db_path}")
    details = load_china_book_details(
        data_dir, book_id, catalog=kind, external_china_db=external_china_db,
    )
    if details is None:
        raise ValueError("Книга отсутствует в выбранном каталоге")
    if not str(details.get("created_at") or "").strip():
        raise ValueError("Нельзя связать книгу: в её карточке отсутствует время создания")
    return kind, catalog_path, details


def _source_from_book(details: dict) -> dict | None:
    """Return only verified, parsable source references from the *internal* DB.

    Do not insert foreign book IDs into project_sources: old parsing code
    always interprets source_book_id in its own internal china_projects.db.
    """
    for src in details.get("sources") or []:
        url = normalize_source_url(str(src.get("book_url") or ""))
        if not url or not source_url_identity(url):
            continue
        parsed = urlsplit(url)
        domain = (parsed.hostname or "").lower()
        if not domain:
            continue
        external_id = str(src.get("external_book_id") or "").strip()
        if not external_id:
            # Only use metadata already supplied by the catalog; never invent
            # a site's book identifier from a URL structure we do not know.
            continue
        return {
            "url": url, "domain": domain, "external_id": external_id,
            "toc_count": max(0, int(src.get("chapter_count") or details.get("chapter_count") or 0)),
        }
    return None


def _backup_before_first_link(store) -> str:
    """Create a verified, private daily SQLite snapshot before the first write.

    sqlite3.backup includes live WAL content.  A backup made before the first
    link in a day is retained; the original database is never replaced.
    """
    source_path = Path(store.db_path)
    destination = source_path.parent / "book_link_backups"
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    backup_file = destination / f"projects_before_book_links_{day}.sqlite3"
    if backup_file.is_file():
        with sqlite3.connect(backup_file.resolve().as_uri() + "?mode=ro", uri=True) as check:
            if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Резервная копия повреждена; новая привязка отменена")
        return str(backup_file)
    partial = destination / f".{backup_file.name}.{os.getpid()}.partial"
    out = None
    try:
        fd = os.open(str(partial), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        out = sqlite3.connect(str(partial))
        store._conn.backup(out)
        if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Не удалось проверить резервную копию SQLite")
        out.close()
        out = None
        os.replace(partial, backup_file)
        return str(backup_file)
    finally:
        if out is not None:
            out.close()
        if partial.exists():
            partial.unlink()


def activate_catalog_book(
    store,
    *,
    data_dir: Path | str,
    catalog: str,
    book_id: int,
    rulate_url: str,
    account_id: int,
    external_china_db: str | Path | None = None,
) -> ActivationResult:
    """Create or reuse a Rulate project, preserving every legacy user row.

    A human explicitly chooses account and verified /book/<id> URL.  The only
    permitted writes are a new project, an explicit catalog-project link and
    (for the internal catalog only) a new project_sources reference if needed.
    No remote request, deletion, source text copy or translation update occurs.
    """
    root = Path(data_dir)
    bid = int(book_id or 0)
    aid = int(account_id or 0)
    if bid <= 0 or aid <= 0:
        raise ValueError("Выберите книгу и существующий аккаунт Rulate")
    kind, catalog_path, book = _safe_catalog_data(root, catalog, bid, external_china_db)
    if str(book.get("rulate_status") or "").strip().lower() == "taken":
        raise ValueError("Книга отмечена как чужая. Уточните статус в каталоге до привязки")
    remote_id = _rulate_id(rulate_url)
    if remote_id <= 0:
        raise ValueError("Укажите точную ссылку вида https://tl.rulate.ru/book/123")
    catalog_remote = _rulate_id(str(book.get("rulate_url") or ""))
    if catalog_remote and catalog_remote != remote_id:
        raise ValueError("Rulate ID отличается от ссылки в каталоге; привязка отменена")
    if str(book.get("rulate_url") or "").strip() and not catalog_remote:
        raise ValueError("В каталоге указана некорректная ссылка Rulate; исправьте её сначала")
    title = str(book.get("ru_title") or book.get("cn_title") or book.get("en_title") or "").strip()
    if not title:
        raise ValueError("Книга без названия не может стать проектом")
    # External catalogs remain untouched; their numeric IDs are NOT internal.
    source = _source_from_book(book) if kind == "full" else None
    canonical_url = f"https://tl.rulate.ru/book/{remote_id}"
    backup_file = ""
    with store._lock:
        db = store._conn
        account = db.execute("SELECT id FROM rulate_accounts WHERE id=?", (aid,)).fetchone()
        if account is None:
            raise ValueError("Выбранный Rulate-аккаунт отсутствует в Full Cycle App")
        existing = db.execute(
            "SELECT id,account_id FROM projects WHERE rulate_book_id=?", (remote_id,)
        ).fetchone()
        if existing is not None and int(existing["account_id"] or 0) != aid:
            raise ValueError("Книга привязана к другому аккаунту. Смена владельца — отдельная операция")
        # Explicit mapping is unique on both sides. Never attach a catalog book
        # to a second project or replace an earlier verified link silently.
        pair = db.execute(
            "SELECT project_id,catalog_created_at,catalog_cn_title FROM book_catalog_links "
            "WHERE catalog_kind=? AND catalog_path=? AND catalog_book_id=?",
            (kind, catalog_path, bid),
        ).fetchone()
        if pair is not None:
            if (str(pair["catalog_created_at"]) != str(book["created_at"])
                    or str(pair["catalog_cn_title"] or "") != str(book.get("cn_title") or "")):
                raise ValueError("Каталог изменён или заменён. Требуется ручная проверка связи")
            if existing is None or int(pair["project_id"]) != int(existing["id"]):
                raise ValueError("Книга каталога уже привязана к другому Rulate-проекту")
        if existing is not None:
            another = db.execute(
                "SELECT catalog_kind,catalog_book_id FROM book_catalog_links WHERE project_id=?", (int(existing["id"]),)
            ).fetchone()
            if another is not None and pair is None:
                raise ValueError("У проекта уже есть подтверждённая связь с другой книгой каталога")
        backup_file = _backup_before_first_link(store) if pair is None else ""
        created_project = False
        created_link = False
        added_source = False
        try:
            db.execute("BEGIN IMMEDIATE")
            if existing is None:
                # Do not mutate the project of some other account or create an
                # accidental duplicate when the external URL was entered differently.
                clash = db.execute("SELECT id FROM projects WHERE rulate_url=?", (canonical_url,)).fetchone()
                if clash is not None:
                    raise ValueError("Rulate URL уже используется другим проектом")
                cur = db.execute(
                    "INSERT INTO projects(rulate_book_id,rulate_url,title_ru,rulate_chapter_count,account_id) "
                    "VALUES (?,?,?,?,?)",
                    (remote_id, canonical_url, title, max(0, int(book.get("chapter_count") or 0)), aid),
                )
                pid = int(cur.lastrowid)
                created_project = True
            else:
                pid = int(existing["id"])
            if pair is None:
                db.execute(
                    "INSERT INTO book_catalog_links(catalog_kind,catalog_path,catalog_book_id,"
                    "catalog_created_at,catalog_cn_title,project_id) VALUES (?,?,?,?,?,?)",
                    (kind, catalog_path, bid, str(book["created_at"]), str(book.get("cn_title") or ""), pid),
                )
                created_link = True
            if source is not None:
                existing_sources = db.execute(
                    "SELECT id,source_url,source_book_id FROM project_sources WHERE project_id=? ORDER BY id", (pid,)
                ).fetchall()
                identity = source_url_identity(source["url"])
                same = next((row for row in existing_sources if source_url_identity(row["source_url"]) == identity), None)
                if same is not None:
                    # Existing source chapters/translations belong to that row;
                    # NEVER replace its source_book_id, even when it differs.
                    if int(same["source_book_id"] or 0) != bid:
                        raise ValueError("У существующего источника другой ID: требуется ручная сверка")
                elif not existing_sources:
                    db.execute(
                        "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,"
                        "external_book_id,toc_count,is_primary) VALUES (?,?,?,?,?,?,1)",
                        (pid,bid,source["url"],source["domain"],source["external_id"],source["toc_count"]),
                    )
                    added_source = True
                    if created_project:
                        db.execute(
                            "UPDATE projects SET stage='source',status='toc_ready' WHERE id=?", (pid,)
                        )
                # A book with existing sources is never silently reconfigured.
            db.commit()
        except Exception:
            db.rollback()
            raise
    if created_project:
        message = "Проект создан; книга привязана к Rulate"
    elif created_link:
        message = "К существующему проекту добавлена связь с книгой каталога"
    else:
        message = "Книга уже связана: повторное действие ничего не изменило"
    if kind != "full":
        message += ". Внешний каталог остаётся только для чтения; источник подключается отдельным подтверждением из вкладки «Книги»"
    return ActivationResult(pid, created_project, created_link, added_source, backup_file, message)
