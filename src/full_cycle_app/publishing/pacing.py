"""Pure scheduling logic for paced Rulate publishing (no Qt or browser imports)."""
from __future__ import annotations


def spread_publish_deadline(started_at: float, slot: int, total: int, duration_sec: float) -> float:
    """Return the monotonic start deadline of one chapter.

    Divide the requested period into *total* slots, leaving the last slot as
    headroom for the final upload. A single chapter starts immediately.
    Late chapters start immediately rather than accumulating sleep drift.
    """
    if total <= 0 or slot < 0 or slot >= total or duration_sec < 0:
        raise ValueError("Invalid chapter schedule")
    return float(started_at) + float(duration_sec) * slot / total
