"""Pure, deterministic and auditable directed related-book network planner.

Initial planning can run offline from an empty catalog; the add-only worker checks
only affected books before writing. Existing unmanaged relations are pinned.
Managed relations may be retired only after an explicit verified full snapshot.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Iterable, Mapping
from urllib.parse import urlsplit
import re

HOSTS = {'rulate': 'tl.rulate.ru', 'erolate': 'erolate.org'}
PATH = re.compile(r'^/book/([1-9][0-9]*)(?:/(?:connected)?)?/?$')


def book_url(site: str, book_id: int, *, connected: bool = False) -> str:
    if site not in HOSTS or int(book_id) <= 0:
        raise ValueError('Некорректный сайт или ID книги')
    return f'https://{HOSTS[site]}/book/{int(book_id)}/' + ('connected' if connected else '')


def parse_book_id(site: str, value: str) -> int:
    if site not in HOSTS:
        return 0
    parts = urlsplit(str(value or '').strip())
    if (parts.scheme and parts.scheme != 'https') or (parts.netloc and
         (parts.hostname != HOSTS[site] or parts.username or parts.password)):
        return 0
    matched = PATH.fullmatch(parts.path)
    return int(matched.group(1)) if matched else 0


def canonical_books(books: Iterable[dict]) -> list[dict]:
    result = {}
    for book in books:
        bid = int(book.get('book_id') or 0)
        title = str(book.get('title') or '').strip()
        if bid > 0 and title:
            result[bid] = {'book_id': bid, 'title': title}
    return [result[bid] for bid in sorted(result)]


def debruijn_links(book_ids: Iterable[int], degree: int = 6) -> dict[int, set[int]]:
    """Generalized de Bruijn digraph; replace useless self-loops.

    The mapping uses stable order of actual remote IDs. Whenever n > degree,
    the k-ary de Bruijn digraph has diameter <= ceil(log_k(n)). Removing loops
    does not remove paths between different nodes.
    """
    ids = sorted({int(x) for x in book_ids if int(x) > 0})
    n = len(ids)
    if degree < 2 or degree > 8:
        raise ValueError('Разрешено от 2 до 8 основных связей')
    result: dict[int, set[int]] = {bid: set() for bid in ids}
    for i, source in enumerate(ids):
        if n <= 1:
            continue
        if n <= degree:
            result[source] = set(ids) - {source}
            continue
        targets = {(degree * i + j) % n for j in range(degree)}
        result[source] = {ids[t] for t in targets if ids[t] != source}
        # One redundant self-loop may exist. Replace it without changing paths.
        if len(result[source]) < degree:
            for t in range(n):
                candidate = ids[(degree * i + degree + t) % n]
                if candidate != source and candidate not in result[source]:
                    result[source].add(candidate)
                    break
    return result


def select_run_operations(operations: Iterable[tuple[str, int, int]], *,
                          all_books: bool, batch_size: int) -> list[tuple[str, int, int]]:
    """Select a run without silently limiting a full-network operation.

    A full run goes through every pending directed edge across every book in one
    Chrome session; batch_size only applies to the explicit small-batch action.
    """
    pending = list(operations)
    return pending if all_books else pending[:max(1, int(batch_size))]


def distances(graph: Mapping[int, set[int]]) -> tuple[int | None, float, int]:
    """Return directed diameter, mean distance and unreachable ordered pairs."""
    nodes = set(graph)
    if not nodes:
        return 0, 0.0, 0
    unreachable = 0
    total = maximum = count = 0
    for start in nodes:
        seen = {start: 0}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            for target in graph.get(current, ()):
                if target in nodes and target not in seen:
                    seen[target] = seen[current] + 1
                    queue.append(target)
        unreachable += len(nodes) - len(seen)
        for node, value in seen.items():
            if node != start:
                maximum = max(maximum, value)
                total += value
                count += 1
    return (None if unreachable else maximum, round(total / count, 3) if count else 0.0, unreachable)


@dataclass(frozen=True)
class NetworkPlan:
    links: dict[int, frozenset[int]]
    add: tuple[tuple[int, int], ...]
    remove: tuple[tuple[int, int], ...]
    diameter: int | None
    mean_distance: float
    unreachable: int
    strategy: str
    warnings: tuple[str, ...] = ()


def _validate_maps(ids: set[int], observed: Mapping[int, set[int]], managed: Mapping[int, set[int]], max_links: int):
    if not (2 <= max_links <= 8):
        raise ValueError('Допускается максимум от 2 до 8 связанных книг')
    for source, targets in observed.items():
        if source not in ids:
            raise ValueError('В снимке связей есть неизвестная исходная книга')
        if source in targets:
            raise ValueError('На сайте обнаружена ссылка книги на саму себя')
        if len(targets) > max_links:
            raise ValueError(f'У книги #{source} уже {len(targets)} связей; сначала проверьте их вручную')
    for source, targets in managed.items():
        if source not in ids:
            continue
        if any(t <= 0 for t in targets):
            raise ValueError('Некорректная управляемая связь')


def _try_extend(ids: set[int], observed: Mapping[int, set[int]], previous_members: set[int], *,
                maximum: int) -> dict[int, set[int]] | None:
    """Clone out-neighbourhood and redirect in-neighbours; no old removals.

    This strategy is conditional, not an unconditional promise that every new
    book can be added with <=3 hops. Every insertion is checked with BFS.
    """
    old_ids = ids & previous_members
    new_ids = sorted(ids - old_ids)
    if not old_ids or not new_ids or len(old_ids) < len(ids) * .75 or len(new_ids) > max(1, len(ids) // 10):
        return None
    graph = {sid: set(observed.get(sid, ())) for sid in ids}
    if distances({sid: graph[sid] & old_ids for sid in old_ids})[0] not in range(0, 4):
        return None
    for new in new_ids:
        choice = None
        for source in sorted(old_ids):
            neigh = (graph[source] & old_ids) - {new}
            incoming = [sid for sid in old_ids if source in graph[sid]]
            links = set(graph[new]) | neigh | {source}
            if len(links) > maximum or any(len(graph[sid]) >= maximum for sid in incoming):
                continue
            candidate = {sid: set(targets) for sid, targets in graph.items()}
            candidate[new] = links
            for sid in incoming:
                candidate[sid].add(new)
            sub = old_ids | {new}
            diameter, _, unreachable = distances({sid: candidate[sid] & sub for sid in sub})
            if unreachable == 0 and diameter is not None and diameter <= 3:
                choice = candidate
                break
        if choice is None:
            return None
        graph = choice
        old_ids.add(new)
    return graph


def build_plan(books: Iterable[dict], *, observed: Mapping[int, Iterable[int]],
               managed: Mapping[int, Iterable[int]] | None = None, degree: int = 6,
               max_links: int = 8, prefer_incremental: bool = True,
               previous_members: Iterable[int] = ()) -> NetworkPlan:
    """Generate a safe complete per-book target from an explicit observed map.

    The caller may fill unknown books with empty sets for a local *add-only*
    preview, never for deletion. The add worker rechecks each book before writing.
    Unmanaged remote links, including links outside the chosen book set, remain
    pinned. The plan may remove *only* site links known to have been written by
    this manager. A preview must be approved before browser mutations.
    """
    items = canonical_books(books)
    ids = {int(item['book_id']) for item in items}
    if not ids:
        raise ValueError('Нет книг в выбранном каталоге')
    if degree > max_links:
        raise ValueError('Основных связей больше допустимого максимума')
    previous = {int(s): {int(t) for t in targets} for s, targets in observed.items()}
    managed_clean = {int(s): {int(t) for t in targets} for s, targets in (managed or {}).items()}
    if set(previous) != ids:
        raise ValueError('Сначала полностью прочитайте текущие связи всех книг на сайте')
    _validate_maps(ids, previous, managed_clean, max_links)
    strategy = 'generalized-de-bruijn'
    # Grow the arity only when six links can no longer cover all books in 3 hops.
    effective_degree = degree
    while len(ids) > effective_degree ** 3 and effective_degree < max_links:
        effective_degree += 1
    wanted = (_try_extend(ids, previous, set(previous_members), maximum=max_links)
              if prefer_incremental else None)
    if wanted is not None:
        strategy = 'incremental'
    else:
        ideal = debruijn_links(ids, degree=effective_degree)
        wanted = {}
        for source in sorted(ids):
            # Only links this tool wrote may be replaced. Everything else is pinned.
            pinned = previous[source] - managed_clean.get(source, set())
            target = set(pinned)
            for neighbour in sorted(ideal[source]):
                if len(target) < max_links:
                    target.add(neighbour)
                elif neighbour in target:
                    continue
            wanted[source] = target
    warnings = []
    diameter, average, unreachable = distances({s: target & ids for s, target in wanted.items()})
    if unreachable or diameter is None or diameter > 3:
        warnings.append(f'Не удалось обеспечить 3 перехода: диаметр {diameter}, недостижимых пар {unreachable}.')
    edges_add = sorted((s, t) for s, targets in wanted.items() for t in targets - previous[s])
    edges_remove = sorted((s, t) for s, targets in previous.items()
                          for t in (targets & managed_clean.get(s, set())) - wanted[s])
    return NetworkPlan(
        links={s: frozenset(targets) for s, targets in wanted.items()},
        add=tuple(edges_add), remove=tuple(edges_remove),
        diameter=diameter, mean_distance=average,
        unreachable=unreachable, strategy=strategy, warnings=tuple(warnings),
    )


def build_selected_plan(books: Iterable[dict], *,
                        observed: Mapping[int, Iterable[int]],
                        max_links: int = 8,
                        occupied_rows: Mapping[int, int] | None = None) -> NetworkPlan:
    """Plan a verified selected network, preserving *every* existing edge.

    Never substitute empty lists for unscanned books. External links consume
    capacity but cannot become vertices or targets of the selected network.
    """
    from .selected_planner import plan_selected
    return plan_selected(books, observed=observed, max_links=max_links,
                         occupied_rows=occupied_rows)
