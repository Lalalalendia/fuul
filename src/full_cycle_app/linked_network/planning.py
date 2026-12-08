"""Pure background planning/finalization inputs for the linked-books Qt tab.

The caller must never invoke these potentially expensive functions from a Qt
selection-change callback or the GUI event loop.  No Qt object is accessed here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .core import build_plan, build_selected_plan


@dataclass(frozen=True)
class PlanRequest:
    token: int
    site: str
    scope_id: int
    books: tuple[dict, ...]
    mode: str
    scan_id: str
    scan_members: frozenset[int]
    snapshot_complete: bool
    observed: Mapping[int, frozenset[int]]
    optional: bool = False
    auto_apply: bool = False


@dataclass(frozen=True)
class PlanResult:
    request: PlanRequest
    plan: object
    verified: bool
    observed: dict[int, set[int]]
    metadata: dict | None = None


def compute_plan(store, request: PlanRequest) -> PlanResult:
    """Read a consistent completed snapshot and calculate off the GUI thread."""
    ids = {int(book['book_id']) for book in request.books}
    if not ids:
        raise ValueError('Нет книг для построения сети')
    if request.mode == 'selected':
        metadata, observed = store.group_snapshot(request.site, request.scope_id, ids)
        if (request.scan_id and request.scan_members == ids and
                metadata['scan_id'] != request.scan_id):
            raise ValueError('Первый проход относится к другой проверке')
        available_books = [book for book in request.books
                           if int(book['book_id']) in observed]
        if len(available_books) < 2:
            raise ValueError('После пропуска недоступных книг осталось меньше двух для сети')
        rows = store.group_row_multiplicities(
            request.site, request.scope_id, set(observed), metadata['scan_id'],
            group_key=metadata['group_key'])
        plan = build_selected_plan(
            available_books, observed=observed,
            occupied_rows={source: sum(counts.values()) for source, counts in rows.items()},
        )
        return PlanResult(request, plan, True, observed, metadata)
    if request.mode != 'all':
        raise ValueError('Неизвестный режим расчёта сети')
    verified = request.snapshot_complete and request.scan_members == ids
    if verified:
        observed = store.verified_snapshot(request.site, request.scope_id, ids, request.scan_id)
        books = [book for book in request.books if int(book['book_id']) in observed]
        if len(books) < 2:
            raise ValueError('После пропуска недоступных книг осталось меньше двух для сети')
    else:
        # The whole-catalog preview is explicitly offline/add-only until the
        # browser itself checks each book. No missing row is a verified empty.
        observed = {bid: set(request.observed.get(bid, ())) for bid in ids}
        books = request.books
    plan = build_plan(
        books, observed=observed,
        managed=store.managed(request.site, request.scope_id) if verified else {},
        prefer_incremental=verified,
        previous_members=store.members(request.site, request.scope_id) if verified else (),
    )
    return PlanResult(request, plan, verified, observed)
