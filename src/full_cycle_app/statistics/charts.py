from __future__ import annotations

from datetime import date
from typing import Iterable


def downsample_minmax(
    points: Iterable[tuple[date, float]],
    *,
    max_points: int,
) -> list[tuple[date, float]]:
    """Reduce a sorted time series while preserving local extrema.

    The chart only has a finite horizontal resolution. Drawing thousands of
    points (and markers) that map to the same few pixels wastes CPU and can make
    repainting sluggish. This bucketed min/max reducer keeps the first/last
    points and the local low/high point from every time bucket, which preserves
    spikes much better than taking every Nth sample.
    """
    src = list(points)
    if len(src) <= 2:
        return src

    limit = max(4, int(max_points or 0))
    if len(src) <= limit:
        return src

    first = src[0]
    last = src[-1]
    span_days = max(1, (last[0] - first[0]).days)
    bucket_count = max(1, (limit - 2) // 2)

    buckets: dict[int, list[tuple[int, tuple[date, float]]]] = {}
    for original_index, point in enumerate(src[1:-1], start=1):
        dt = point[0]
        fraction = max(0.0, min(1.0, (dt - first[0]).days / span_days))
        bucket = min(bucket_count - 1, int(fraction * bucket_count))
        buckets.setdefault(bucket, []).append((original_index, point))

    chosen: list[tuple[int, tuple[date, float]]] = [(0, first)]
    for bucket in sorted(buckets):
        entries = buckets[bucket]
        if not entries:
            continue
        low = min(entries, key=lambda item: item[1][1])
        high = max(entries, key=lambda item: item[1][1])
        if low[0] == high[0]:
            chosen.append(low)
        elif low[0] < high[0]:
            chosen.extend((low, high))
        else:
            chosen.extend((high, low))
    chosen.append((len(src) - 1, last))

    # A date may land in an edge bucket together with a preserved endpoint.
    # Deduplicate by original index and keep chronology intact.
    dedup: dict[int, tuple[date, float]] = {}
    for idx, point in chosen:
        dedup[idx] = point
    return [point for _idx, point in sorted(dedup.items())]
