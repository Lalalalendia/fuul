"""Local, offline-exportable backups of account-owned Rulate books.
The existing Rulate chapter synchronization owns the network text-fetch flow.
This module never bypasses access controls or re-fetches paid chapters; it only
packages text already downloaded by the authenticated project sync.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zipfile import ZIP_DEFLATED, ZipFile
from bs4 import BeautifulSoup
from full_cycle_app.rulate.book_snapshot import rulate_cover_identity
class BookRescueError(RuntimeError):
    """A book archive operation could not be completed safely."""
def _clean_terms(value: str) -> list[str]:
    return [term for term in (part.strip(" \t\r\n:;\u00a0") for part in re.split(r"[,;\n]+", value)) if term]
def _terms_in(element) -> list[str]:
    links = element.select("a")
    terms = [anchor.get_text(" ", strip=True) for anchor in links]
    if not terms:
        terms = _clean_terms(element.get_text(" ", strip=True))
    result: list[str] = []
    seen: set[str] = set()
    for term in terms:
        clean = re.sub(r"\s+", " ", str(term or "")).strip(" ,;:\n\t")
        folded = clean.casefold()
        if clean and folded not in seen:
            seen.add(folded)
            result.append(clean)
    return result
def extract_book_taxonomy(html: str | BeautifulSoup) -> dict[str, list[str] | None]:
    """Read only the active book info area, not recommendation cards.
    None means the field wasn't found on the page; [] means a real empty field.
    Both the 'теги' and 'тэги' spelling are supported.
    """
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(str(html or ""), "html.parser")
    root = soup.select_one("#Info") or soup.select_one(".book-info") or soup.select_one("dl.info")
    result: dict[str, list[str] | None] = {"genres": None, "tags": None}
    if root is None:
        return result
    def kind(text: str) -> str | None:
        label = re.sub(r"\s+", " ", text).strip(" :\u00a0").casefold().replace("ё", "е")
        if label in {"жанр", "жанры", "genres", "genre"}:
            return "genres"
        if label in {"теги", "тэги", "тег", "тэг", "tags", "tag"}:
            return "tags"
        return None
    for dt in root.select("dt"):
        category = kind(dt.get_text(" ", strip=True))
        if category is None:
            continue
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            result[category] = _terms_in(dd)
    # Live Rulate book cards also use <p><strong>Жанры:</strong>
    # <em><a ...>...</a></em></p>. The old dt/dd-only extractor silently
    # missed both fields on that layout, even when every term was visible.
    for paragraph in root.select("p"):
        heading = paragraph.find("strong")
        if heading is None:
            continue
        category = kind(heading.get_text(" ", strip=True))
        if category is None or result[category] is not None:
            continue
        value = heading.find_next_sibling("em") or paragraph.find("em")
        # An explicitly present empty field is [] rather than None.
        result[category] = _terms_in(value if value is not None else paragraph)
    # Some site revisions place taxonomy in .genres/.tags instead of dl.info.
    for category, selectors in {
        "genres": (".book-genres", ".genres", "[data-field='genres']"),
        "tags": (".book-tags", ".tags", "[data-field='tags']"),
    }.items():
        if result[category] is not None:
            continue
        for selector in selectors:
            element = root.select_one(selector)
            if element is not None:
                result[category] = _terms_in(element)
                break
    return result
def _safe_cover_url(url: str) -> str:
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme != "https" or parsed.hostname not in {"tl.rulate.ru", "rulate.ru"}:
        return ""
    if not parsed.path.startswith("/i/book/"):
        return ""
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
def _cover_extension(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    return ""
def store_book_cover_from_page(
    store, project_id: int, page, cover_url: str, *, max_bytes: int = 12 * 1024 * 1024,
    rate_pacer=None, check_stop=None,
) -> bool:
    """Download an allowed Rulate cover using this book's authenticated browser.
    A failed image request does not erase a previously downloaded image.
    """
    url = _safe_cover_url(cover_url)
    if not url:
        return False
    cached = store.get_rulate_book_cover(project_id, include_bytes=False)
    if cached and rulate_cover_identity(str(cached.get("source_url") or "")) == rulate_cover_identity(url):
        return True
    parsed = urlsplit(url)
    original_path = re.sub(r"-\d+(?=\.[A-Za-z0-9]+$)", "", parsed.path)
    candidates = [urlunsplit((parsed.scheme, parsed.netloc, original_path, "", ""))]
    if url not in candidates:
        candidates.append(url)
    for candidate in candidates:
        if rate_pacer is not None:
            rate_pacer.before_request(check_stop=check_stop)
        try:
            response = page.context.request.get(candidate, timeout=20_000)
        except Exception:
            # CDN/original-size request may fail while the rendered variant works.
            continue
        if rate_pacer is not None:
            # 429/503 is site-wide pressure; do not try a second cover URL.
            rate_pacer.observe_response(response)
        if not bool(response.ok) or not _safe_cover_url(str(getattr(response, "url", candidate))):
            continue
        declared_length = response.headers.get("content-length", "").strip()
        if declared_length.isdigit() and int(declared_length) > max_bytes:
            continue
        payload = response.body()
        if not payload or len(payload) > max_bytes:
            continue
        ext = _cover_extension(payload)
        if not ext:
            continue
        store.save_rulate_book_cover(project_id, url, payload, ext)
        return True
    return False
def _json_list(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(v) for v in raw if str(v).strip()]
    try:
        result = json.loads(str(raw or "[]"))
    except (ValueError, TypeError):
        return []
    return [str(v) for v in result if str(v).strip()] if isinstance(result, list) else []
def export_rulate_book_archive(store, project_id: int, target: str | Path) -> dict[str, object]:
    """Export previously fetched chapters + cached original cover and taxonomy.
    Incomplete books are explicitly reported rather than silently represented as
    full backups. Removed chapters preserved in the rescue table are included.
    """
    project = store.get_project(int(project_id))
    if not project:
        raise BookRescueError("Проект Rulate не найден")
    current = store.list_rulate_chapters(project_id)
    recovered = store.list_rulate_rescued_chapters(project_id)
    by_id = {int(item["rulate_chapter_id"]): dict(item) for item in recovered}
    for item in current:
        chapter_id = int(item["rulate_chapter_id"])
        existing = by_id.get(chapter_id)
        merged = dict(item)
        if existing and not str(merged.get("chapter_html") or "").strip():
            if str(existing.get("chapter_html") or "").strip():
                merged["chapter_html"] = existing["chapter_html"]
                merged["text_len"] = len(existing["chapter_html"])
                merged["sync_status"] = "rescued"
        by_id[chapter_id] = merged
    chapters = sorted(by_id.values(), key=lambda ch: (int(ch.get("toc_order") or 0), int(ch["rulate_chapter_id"])))
    cover = store.get_rulate_book_cover(project_id)
    cover_name = f"cover.{cover['extension']}" if cover else ""
    manifest = {
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "book": {
            "rulate_book_id": int(project.get("rulate_book_id") or 0),
            "title": str(project.get("title_ru") or ""),
            "url": str(project.get("rulate_url") or ""),
            "genres": _json_list(project.get("rulate_genres_json")),
            "tags": _json_list(project.get("rulate_tags_json")),
            "genres_verified": bool(project.get("rulate_genres_seen")),
            "tags_verified": bool(project.get("rulate_tags_seen")),
            "metadata_checked_at": str(project.get("rulate_metadata_checked_at") or ""),
            "bookmark_count": (int(project["rulate_bookmark_count"])
                               if project.get("rulate_bookmark_count") is not None else None),
            "bookmark_checked_at": str(project.get("rulate_bookmark_checked_at") or ""),
            "cover_url": str(project.get("cover_url") or ""),
            "cover_file": cover_name,
            "cover_sha256": str(cover.get("sha256") or "") if cover else "",
            "site_status": str(project.get("rulate_site_status") or ""),
        },
        "current_chapter_count": len(current),
        "chapter_count_with_history": len(chapters),
        "chapters_saved": 0,
        "chapters_missing": 0,
        "texts_complete": False,
        "metadata_complete": False,
        "cover_complete": bool(cover_name),
        "complete": False,
        "chapters": [],
    }
    destination = Path(target)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".rulate-book-", suffix=".zip", dir=destination.parent)
    os.close(fd)
    try:
        with ZipFile(temp_path, mode="w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            if cover_name:
                archive.writestr(cover_name, cover["content"])
            for chapter in chapters:
                chapter_id = int(chapter["rulate_chapter_id"])
                html = str(chapter.get("chapter_html") or "")
                safe_name = f"chapters/{int(chapter.get('toc_order') or 0):05d}-{chapter_id}"
                has_text = bool(html.strip())
                item = {
                    "rulate_chapter_id": chapter_id,
                    "toc_order": int(chapter.get("toc_order") or 0),
                    "number": chapter.get("chapter_number"),
                    "title": str(chapter.get("chapter_title") or ""),
                    "url": str(chapter.get("chapter_url") or ""),
                    "is_paid": bool(chapter.get("is_paid")),
                    "is_delayed": bool(chapter.get("is_delayed")),
                    "sync_status": str(chapter.get("sync_status") or ""),
                    "fetched_at": str(chapter.get("fetched_at") or ""),
                    "saved": has_text,
                    "html_file": f"{safe_name}.html" if has_text else "",
                    "text_file": f"{safe_name}.txt" if has_text else "",
                    "html_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest() if has_text else "",
                }
                if has_text:
                    archive.writestr(item["html_file"], html)
                    soup = BeautifulSoup(html, "html.parser")
                    for tag in soup(["script", "style"]):
                        tag.decompose()
                    archive.writestr(item["text_file"], soup.get_text("\n", strip=True))
                    manifest["chapters_saved"] += 1
                else:
                    manifest["chapters_missing"] += 1
                manifest["chapters"].append(item)
            # No false "full backup" status if the book disappeared or the
            # site never exposed genres, tags or a verified cover image.
            manifest["texts_complete"] = bool(current) and manifest["chapters_missing"] == 0
            manifest["metadata_complete"] = bool(manifest["book"]["genres_verified"] and manifest["book"]["tags_verified"])
            manifest["complete"] = bool(manifest["texts_complete"] and manifest["metadata_complete"] and manifest["cover_complete"])
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(temp_path, destination)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return {"path": str(destination), "chapters_saved": manifest["chapters_saved"],
            "chapters_missing": manifest["chapters_missing"], "cover_saved": bool(cover_name),
            "genres": len(manifest["book"]["genres"]), "tags": len(manifest["book"]["tags"]),
            "complete": manifest["complete"], "texts_complete": manifest["texts_complete"],
            "metadata_complete": manifest["metadata_complete"]}
