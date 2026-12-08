from __future__ import annotations


def build_alignment_positions(
    source_sizes: list[tuple[str, float]],
    target_sizes: list[tuple[str, float]],
    effective_edges: list[tuple[str, str]],
    *,
    top_y: float,
    source_gap: float,
    target_gap: float,
) -> tuple[dict[str, float], dict[str, float], float]:
    # Укладывает target плотно, а source сдвигает к связанным target, сохраняя исходный порядок и отсутствие перекрытий.
    target_positions: dict[str, float] = {}
    target_centers: dict[str, float] = {}
    cursor = float(top_y)
    for target_id, raw_height in target_sizes:
        height = max(1.0, float(raw_height))
        target_positions[str(target_id)] = cursor
        target_centers[str(target_id)] = cursor + height / 2.0
        cursor += height + float(target_gap)
    target_bottom = cursor - float(target_gap) if target_sizes else float(top_y)

    targets_by_source: dict[str, list[float]] = {}
    for source_id, target_id in effective_edges:
        center = target_centers.get(str(target_id))
        if center is not None:
            targets_by_source.setdefault(str(source_id), []).append(center)

    source_positions: dict[str, float] = {}
    cursor = float(top_y)
    for source_id, raw_height in source_sizes:
        source_key = str(source_id)
        height = max(1.0, float(raw_height))
        centers = targets_by_source.get(source_key, [])
        desired_y = sum(centers) / len(centers) - height / 2.0 if centers else cursor
        y = max(cursor, desired_y)
        source_positions[source_key] = y
        cursor = y + height + float(source_gap)
    source_bottom = cursor - float(source_gap) if source_sizes else float(top_y)
    return source_positions, target_positions, max(source_bottom, target_bottom)
