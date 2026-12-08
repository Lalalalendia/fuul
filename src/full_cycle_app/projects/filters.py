from __future__ import annotations

from collections.abc import Iterable, Mapping


PROJECT_LIFECYCLES = frozenset({"active", "completed", "archive"})


def selected_project_lifecycles(*, active: bool, completed: bool, archive: bool) -> set[str]:
    # Преобразует три UI-галочки в канонический набор lifecycle-категорий.
    selected: set[str] = set()
    if active:
        selected.add("active")
    if completed:
        selected.add("completed")
    if archive:
        selected.add("archive")
    return selected


def project_ids_for_lifecycles(
    rows: Iterable[Mapping[str, object]],
    lifecycles: set[str] | frozenset[str],
    *,
    require_rulate_book: bool = False,
) -> list[int]:
    # Возвращает project IDs только выбранных lifecycle-категорий, сохраняя исходный порядок строк.
    allowed = {str(value).strip().lower() for value in lifecycles if str(value).strip()}
    if not allowed:
        return []
    project_ids: list[int] = []
    for row in rows:
        project_id = int(row.get("id") or 0)
        if project_id <= 0:
            continue
        if require_rulate_book and int(row.get("rulate_book_id") or 0) <= 0:
            continue
        lifecycle = str(row.get("lifecycle_status") or "active").strip().lower()
        if lifecycle in allowed:
            project_ids.append(project_id)
    return project_ids
