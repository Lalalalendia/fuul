from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.rulate.book_snapshot import extract_rulate_cover_from_html


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)


def _refresh_one(project: dict[str, Any], timeout: float) -> dict[str, Any]:
    item = dict(project or {})
    project_id = int(item.get("id") or 0)
    book_id = int(item.get("rulate_book_id") or 0)
    url = str(item.get("rulate_url") or "").strip()
    if not url and book_id > 0:
        url = f"{BASE_URL}/book/{book_id}"
    if project_id <= 0 or book_id <= 0 or not url:
        return {"project": item, "verified": False, "changed": False, "error": "invalid project"}
    old_cover = str(item.get("cover_url") or "").strip()
    try:
        response = requests.get(
            url,
            timeout=max(2.0, float(timeout or 8.0)),
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ru,en;q=0.9",
                "Cache-Control": "no-cache",
            },
        )
        response.raise_for_status()
        detected, cover = extract_rulate_cover_from_html(response.text or "")
        if not detected:
            return {
                "project": item,
                "verified": False,
                "changed": False,
                "error": "book page not detected",
            }
        # Public book HTML was downloaded for the cover: harvest bookmarks too.
        from full_cycle_app.rulate.bookmark_monitor import record_bookmark_from_html
        verified_url = str(getattr(response, "url", "") or url)
        from full_cycle_app.rulate.bookmark_monitor import main_rulate_book_id
        if main_rulate_book_id(verified_url) == book_id:
            count = record_bookmark_from_html(verified_url, response.text or "")
            if count is not None:
                item["rulate_bookmark_count"] = count
        item["cover_url"] = str(cover or "").strip()
        return {
            "project": item,
            "verified": True,
            "changed": old_cover != item["cover_url"],
            "project_id": project_id,
            "cover_url": item["cover_url"],
            "old_cover_url": old_cover,
            "error": "",
        }
    except Exception as exc:
        return {
            "project": item,
            "verified": False,
            "changed": False,
            "error": str(exc),
        }


def refresh_ad_pool_covers(
    projects: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    timeout: float = 8.0,
    max_workers: int = 6,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Refresh advertising covers from each project's own public Rulate page.

    The advertising pool historically trusted the cached ``projects.cover_url``.
    A single bad opportunistic snapshot could therefore show another book's cover
    under the correct title for months.  This preflight re-validates every pool
    candidate against its own ``/book/<id>`` page.  Failed HTTP checks keep the
    cached value for this run; successful checks are authoritative, including an
    empty cover (meaning the project must not be advertised with an image).
    """
    source = [dict(item) for item in projects or [] if isinstance(item, dict)]
    if not source:
        return [], [], 0
    results_by_id: dict[int, dict[str, Any]] = {}
    failures = 0
    workers = min(max(1, int(max_workers or 1)), len(source))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rulate-cover") as executor:
        futures = {executor.submit(_refresh_one, item, timeout): int(item.get("id") or 0) for item in source}
        for future in as_completed(futures):
            pid = futures[future]
            try:
                result = dict(future.result() or {})
            except Exception as exc:  # pragma: no cover - defensive executor boundary
                result = {"project": {}, "verified": False, "changed": False, "error": str(exc)}
            if not bool(result.get("verified")):
                failures += 1
            if pid > 0:
                results_by_id[pid] = result

    refreshed: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    for original in source:
        pid = int(original.get("id") or 0)
        result = results_by_id.get(pid) or {}
        project = dict(result.get("project") or original)
        refreshed.append(project)
        if bool(result.get("verified")) and bool(result.get("changed")):
            updates.append(
                {
                    "project_id": pid,
                    "cover_url": str(result.get("cover_url") or "").strip(),
                    "old_cover_url": str(result.get("old_cover_url") or "").strip(),
                }
            )
    return refreshed, updates, failures
