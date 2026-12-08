from __future__ import annotations

from datetime import date, timedelta

from full_cycle_app.statistics.charts import downsample_minmax


def test_downsample_minmax_preserves_endpoints_and_spike():
    start = date(2025, 1, 1)
    points = [(start + timedelta(days=i), float(i % 7)) for i in range(2000)]
    spike = (start + timedelta(days=1003), 9999.0)
    points[1003] = spike

    reduced = downsample_minmax(points, max_points=240)

    assert reduced[0] == points[0]
    assert reduced[-1] == points[-1]
    assert spike in reduced
    assert len(reduced) <= 240
    assert [p[0] for p in reduced] == sorted(p[0] for p in reduced)


def test_downsample_minmax_returns_small_series_unchanged():
    start = date(2025, 1, 1)
    points = [(start + timedelta(days=i), float(i)) for i in range(10)]
    assert downsample_minmax(points, max_points=50) == points
