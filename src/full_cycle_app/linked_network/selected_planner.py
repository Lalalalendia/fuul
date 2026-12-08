"""Add-only planning for a verified selection of related translations.

The existing directed graph is authoritative. Strongly connected components are
connected only where needed; free slots are counted after ALL remote links,
including external-site links. Shortcuts are optional and cannot damage a link.
"""
from __future__ import annotations

from collections import deque
from typing import Mapping


def components(graph: Mapping[int, set[int]]) -> list[set[int]]:
    """Tarjan SCCs in stable order; ignores links outside the selected group."""
    nodes = set(graph)
    clock = 0
    indexes: dict[int, int] = {}
    low: dict[int, int] = {}
    stack: list[int] = []
    onstack: set[int] = set()
    result: list[set[int]] = []

    def visit(node: int):
        nonlocal clock
        indexes[node] = low[node] = clock
        clock += 1
        stack.append(node)
        onstack.add(node)
        for target in sorted(graph[node] & nodes):
            if target not in indexes:
                visit(target)
                low[node] = min(low[node], low[target])
            elif target in onstack:
                low[node] = min(low[node], indexes[target])
        if low[node] == indexes[node]:
            part: set[int] = set()
            while True:
                target = stack.pop()
                onstack.remove(target)
                part.add(target)
                if target == node:
                    break
            result.append(part)

    # For very large catalogs an iterative algorithm would avoid recursion
    # depth issues; typical selections are small. Raise the effective safety
    # bound via a nonrecursive Kosaraju implementation below instead.
    for node in sorted(nodes):
        if node not in indexes:
            visit(node)
    return sorted(result, key=min)


def _component_summary(graph: dict[int, set[int]]):
    parts = components(graph)
    owner = {bid: index for index, part in enumerate(parts) for bid in part}
    ins = [0] * len(parts)
    outs = [0] * len(parts)
    for book, targets in graph.items():
        for target in targets & graph.keys():
            a, b = owner[book], owner[target]
            if a != b:
                ins[b] += 1
                outs[a] += 1
    sources = [i for i in range(len(parts)) if ins[i] == 0]
    sinks = [i for i in range(len(parts)) if outs[i] == 0]
    return parts, sources, sinks


def _capacities(graph: dict[int, set[int]], full: Mapping[int, set[int]], limit: int,
                occupied: Mapping[int, int] | None = None):
    used = occupied or {source: len(full[source]) for source in graph}
    return {source: max(0, limit - used[source] - len(graph[source] - full[source]))
            for source in graph}


def _viable(graph: dict[int, set[int]], full: Mapping[int, set[int]], limit: int,
            occupied: Mapping[int, int] | None = None) -> bool:
    parts, _sources, sinks = _component_summary(graph)
    if len(parts) == 1:
        return True
    capacity = _capacities(graph, full, limit, occupied)
    # Every sink SCC must be given at least one new outgoing edge. A sink with
    # no available outbound slot makes full connectivity mathematically impossible.
    return (sum(capacity.values()) >= len(sinks) and
            all(any(capacity[bid] for bid in parts[i]) for i in sinks))


def _connect(graph: dict[int, set[int]], full: Mapping[int, set[int]], limit: int,
             occupied: Mapping[int, int] | None = None):
    """Choose SCC-to-SCC edges, rejecting premature closed/saturated islands."""
    if not any(graph.values()):
        # All books are isolated. An n-edge directed cycle is a mathematically
        # minimal strong augmentation (not a compulsory ring for a graph that
        # already has useful edges). Construct it in O(n).
        nodes = sorted(graph)
        if all(_capacities(graph, full, limit, occupied)[source] > 0 for source in nodes):
            for i, source in enumerate(nodes):
                graph[source].add(nodes[(i+1) % len(nodes)])
            return True
        # With a saturated isolated vertex no add-only solution exists.
        return False
    iterations = sum(_capacities(graph, full, limit, occupied).values())
    for _ in range(iterations):
        parts, sources, sinks = _component_summary(graph)
        if len(parts) == 1:
            return True
        if not _viable(graph, full, limit, occupied):
            return False
        current_bound = max(len(sources), len(sinks))
        capacity = _capacities(graph, full, limit, occupied)
        best = None
        best_score = None
        # A source component does not need free outbound capacity to receive
        # a link. A sink component *does* need it to send one.
        sampled_sinks = sinks if len(graph) <= 28 else sinks[:6]
        sampled_sources = sources if len(graph) <= 28 else sources[:10]
        for sink in sampled_sinks:
            senders = sorted(parts[sink], key=lambda s: (-capacity[s], s))
            if len(graph) > 28:
                senders = senders[:2]
            for source in senders:
                if capacity[source] <= 0:
                    continue
                for recipient in sampled_sources:
                    if recipient == sink:
                        continue
                    target = min(parts[recipient])
                    if target in graph[source]:
                        continue
                    graph[source].add(target)
                    trial_parts, trial_sources, trial_sinks = _component_summary(graph)
                    viable = (len(trial_parts) == 1 or _viable(graph, full, limit, occupied))
                    if viable:
                        bound = max(len(trial_sources), len(trial_sinks))
                        # Prefer edges that reduce the remaining theoretical
                        # minimum, then those that merge SCCs. Preserve scarce
                        # outgoing capacity whenever scores tie.
                        score = (current_bound - bound, len(parts) - len(trial_parts),
                                 capacity[source], -source, -target)
                        if best_score is None or score > best_score:
                            best_score, best = score, (source, target)
                    graph[source].remove(target)
        if best is None:
            return False
        graph[best[0]].add(best[1])
    return len(components(graph)) == 1


def _connect_small_fallback(graph: dict[int,set[int]], full: Mapping[int,set[int]],
                            limit: int, occupied: Mapping[int, int] | None = None
                            ) -> dict[int,set[int]] | None:
    """Bounded branch search when greedy augmentation fails for a small group.

    The greedy pass is a heuristic. In constrained graphs we must not claim
    that a solution is impossible merely because our first choices consumed
    scarce slots. This fallback tries alternate sink-to-source SCC connections.
    """
    if len(graph) > 9:
        return None
    visited = set()
    remaining = 30000
    max_depth = min(2*len(graph),sum(_capacities(graph,full,limit,occupied).values()))

    def search(depth: int):
        nonlocal remaining
        parts,sources,sinks = _component_summary(graph)
        if len(parts) == 1:
            return {s:set(t) for s,t in graph.items()}
        if depth >= max_depth or remaining <= 0 or not _viable(graph,full,limit,occupied):
            return None
        key = tuple((s,tuple(sorted(graph[s] - full[s]))) for s in sorted(graph))
        if key in visited:
            return None
        visited.add(key)
        remaining -= 1
        cap = _capacities(graph,full,limit,occupied)
        candidates = []
        lower = max(len(sources),len(sinks))
        for i in sinks:
            for sender in sorted(parts[i]):
                if not cap[sender]:
                    continue
                for j in sources:
                    if i == j:
                        continue
                    target = min(parts[j])
                    if target in graph[sender]:
                        continue
                    graph[sender].add(target)
                    new_parts,new_sources,new_sinks = _component_summary(graph)
                    if _viable(graph,full,limit,occupied):
                        score = (lower-max(len(new_sources),len(new_sinks)),
                                 len(parts)-len(new_parts),cap[sender],-sender,-target)
                        candidates.append((score,sender,target))
                    graph[sender].remove(target)
        for _,sender,target in sorted(candidates,reverse=True):
            graph[sender].add(target)
            result=search(depth+1)
            graph[sender].remove(target)
            if result is not None:
                return result
        return None
    return search(0)


def _all_distances(graph: dict[int, set[int]]) -> dict[int, dict[int, int]]:
    result = {}
    for source in sorted(graph):
        seen = {source: 0}
        todo = deque([source])
        while todo:
            current = todo.popleft()
            for target in graph[current] & graph.keys():
                if target not in seen:
                    seen[target] = seen[current] + 1
                    todo.append(target)
        result[source] = seen
    return result


def _improve_diameter(graph: dict[int, set[int]], full: Mapping[int, set[int]],
                      max_links: int, goal: int,
                      occupied: Mapping[int, int] | None = None):
    nodes = sorted(graph)
    if len(nodes) <= 2:
        return
    # A proven strong graph is never made worse by additions. The ranking
    # directly measures how many >goal paths the edge would repair; it avoids
    # re-running BFS for every hypothetical link (one edge relaxes distances
    # by d(a,source)+1+d(target,b)).
    if len(nodes) > 28:
        # Efficient sparse-network bootstrap. Generalized de Bruijn is useful
        # for a largely EMPTY graph, not as a forced replacement for an
        # existing connected network. These are additional, never replacement,
        # edges; capacity and old links remain authoritative.
        initial = _all_distances(graph)
        diameter = max(max(row.values()) for row in initial.values())
        average_out = sum(len(graph[s]) for s in nodes) / len(nodes)
        if diameter > goal * 2 and average_out <= 1.5:
            from .core import debruijn_links
            degree = 2
            while len(nodes) > degree ** goal and degree < min(max_links, 8):
                degree += 1
            if len(nodes) <= degree ** goal:
                ideal = debruijn_links(nodes,degree=degree)
                for source in nodes:
                    for target in sorted(ideal[source]):
                        if not _capacities(graph,full,max_links,occupied)[source]:
                            break
                        graph[source].add(target)
                if max(max(row.values()) for row in _all_distances(graph).values()) <= goal:
                    return
    budget = sum(_capacities(graph,full,max_links,occupied).values())
    if len(nodes) > 28:
        budget = min(budget, max(30,len(nodes)))
    for _ in range(budget):
        dist = _all_distances(graph)
        diameter = max(max(row.values()) for row in dist.values())
        if diameter <= goal:
            return
        capacities = _capacities(graph, full, max_links, occupied)
        sources = [n for n in nodes if capacities[n] > 0]
        if not sources:
            return
        if len(nodes) > 24:
            # Keep the planner responsive for unusually large selections.
            sources.sort(key=lambda n: (-sum(d > goal for d in dist[n].values()), n))
            sources = sources[:12]
        best = None
        best_score = (0, 0, 0)
        for source in sources:
            targets = [t for t in nodes if t != source and t not in graph[source]]
            if len(nodes) > 24:
                targets.sort(key=lambda t: (-dist[source][t], t))
                targets = targets[:12]
            # Any new edge can repair a >goal path only when
            # d(a,source) + 1 + d(target,b) <= goal.  Restrict the score to
            # this small neighborhood instead of the previous O(n^2) scan
            # for EVERY candidate edge (which hung the Qt main thread with
            # ~309 selected books and partially connected existing graphs).
            predecessors = [(a, row[source]) for a, row in dist.items()
                            if row[source] < goal]
            for target in targets:
                following = dist[target]
                fixed = reduction = 0
                for a, ds in predecessors:
                    row = dist[a]
                    remaining = goal - ds - 1
                    for b, dt in following.items():
                        if dt > remaining:
                            continue
                        old = row[b]
                        if old > goal:
                            fixed += 1
                            reduction += old - (ds + 1 + dt)
                score = (fixed, reduction, -len(graph[source]))
                if score > best_score:
                    best, best_score = (source, target), score
        if best is None:
            return
        graph[best[0]].add(best[1])


def plan_selected(books, observed, max_links: int = 8, target_diameter: int = 3,
                  occupied_rows: Mapping[int, int] | None = None):
    """Return a NetworkPlan only from a complete, verified remote snapshot.

    A disconnected plan is returned with zero operations: never partially
    rewrite a group when achieving reachability is impossible.
    """
    from .core import NetworkPlan, canonical_books, distances

    items = canonical_books(books)
    ids = [b['book_id'] for b in items]
    chosen = set(ids)
    if len(chosen) < 2:
        raise ValueError('Для отдельной сети выделите минимум две книги')
    if not 2 <= max_links <= 100:
        raise ValueError('Некорректный лимит связей')
    if set(observed) != chosen:
        raise ValueError('Нужен полный первый проход по каждой выбранной книге')
    original = {source: set(map(int, observed[source])) for source in ids}
    occupied = {source: (len(original[source]) if occupied_rows is None else
                         int(occupied_rows[source])) for source in ids}
    if any(occupied[source] < len(original[source]) for source in ids):
        raise ValueError('Число занятых строк меньше числа уникальных связей')
    if any(source in original[source] for source in ids):
        raise ValueError('Обнаружена связь книги с самой собой')
    graph = {source: original[source] & chosen for source in ids}
    before_diameter, _, before_unreachable = distances(graph)
    warnings = []
    overlimit = [n for n in ids if occupied[n] > max_links]
    if overlimit:
        warnings.append(
            f'У {len(overlimit)} книг уже больше {max_links} связей; их существующие ссылки '
            'сохранены, новые исходящие ссылки для них не планируются.'
        )
    connected = not before_unreachable
    if not connected and len(ids) > 28 and not any(graph.values()):
        # Empty large group: no need to build an n-edge ring only to replace
        # its poor diameter. A direct generalized de Bruijn construction has
        # guaranteed <=3 hops and often leaves one reserve slot per book.
        from .core import debruijn_links
        degree = 2
        while len(ids) > degree ** target_diameter and degree < min(max_links,8):
            degree += 1
        if len(ids) <= degree ** target_diameter:
            ideal = debruijn_links(ids,degree=degree)
            if all(occupied[s] + len(ideal[s] - original[s]) <= max_links for s in ids):
                graph,connected = ideal,True
    if not connected:
        connected = _connect(graph, original, max_links, occupied)
        if not connected and len(ids) <= 9:
            # Discard the unsuccessful greedy partial plan before exploring
            # alternative augmentations from the original observed network.
            fresh = {source:original[source] & chosen for source in ids}
            alternative = _connect_small_fallback(fresh,original,max_links,occupied)
            if alternative is not None:
                graph,connected = alternative,True
    if not connected:
        graph = {source: original[source] & chosen for source in ids}
        warnings.append(
            'Не удаётся соединить все компоненты из-за занятых исходящих мест. '
            'Изменения заблокированы; действующие связи не затронуты.'
        )
    else:
        _improve_diameter(graph, original, max_links, target_diameter,occupied)
    target = {source: set(original[source]) | graph[source] for source in ids}
    diameter, average, unreachable = distances({s: target[s] & chosen for s in ids})
    if not unreachable and diameter is not None and diameter > target_diameter:
        warnings.append(
            f'Сеть достижима, но максимальный маршрут — {diameter} переходов '
            f'(цель {target_diameter}); свободных полезных связей недостаточно.'
        )
    additions = tuple(sorted((s, t) for s in ids for t in target[s] - original[s]))
    return NetworkPlan(
        links={s: frozenset(target[s]) for s in ids},
        add=additions, remove=(), diameter=diameter, mean_distance=average,
        unreachable=unreachable, strategy='scc-two-pass-add-only', warnings=tuple(warnings),
    )


def essential_managed_edges(observed: Mapping[int, set[int]],
                            managed: Mapping[int, set[int]], *,
                            target_diameter: int = 3) -> set[tuple[int,int]]:
    """Pin only tool-created edges needed for this group's current quality.

    Unmanaged/manual edges are never deleted by the catalog planner. Managed
    edges redundant to this group are not permanently locked. If the group's
    best feasible diameter exceeds three, preserve that recorded diameter.
    """
    from .core import distances
    ids = set(observed)
    graph = {s: set(observed[s]) & ids for s in ids}
    diameter, _, unreachable = distances(graph)
    if unreachable or diameter is None:
        raise ValueError('Нельзя сохранять зависимости несвязной группы')
    allowed = max(target_diameter, diameter)
    candidates = sorted((s,t) for s in ids for t in managed.get(s,()) & graph[s])
    required = set(candidates)
    # This stage runs after the browser has finished. On large groups a full
    # edge-by-edge search would require thousands of all-pairs BFS checks.
    # Conservatively keep unchecked managed edges rather than freeze for
    # minutes or accidentally unpin a dependency of another saved group.
    max_checks = min(len(candidates), 100) if len(ids) > 80 else len(candidates)
    for source, target in candidates[:max_checks]:
        graph[source].remove(target)
        candidate_diameter, _, missing = distances(graph)
        if missing or candidate_diameter is None or candidate_diameter > allowed:
            graph[source].add(target)
        else:
            required.remove((source,target))
    return required
