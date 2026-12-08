"""Repeatable low-impact performance baseline for refactoring comparisons.

This deliberately measures pure/local operations only. It does not touch the network,
write production data, or change runtime behavior. Results are informational rather
than hard CI gates because developer machines differ substantially.
"""
from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path

from full_cycle_app.common.performance import PerformanceProfiler
from full_cycle_app.sources.parsers.engine import natural_keys, split_into_chapters_from_txt


def measure(name: str, fn, repeats: int = 5) -> dict[str, float | str]:
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000.0)
    return {
        "operation": name,
        "median_ms": round(statistics.median(samples), 3),
        "min_ms": round(min(samples), 3),
        "max_ms": round(max(samples), 3),
    }


def main() -> int:
    chapter_text = "\n".join(
        f"Глава {i}. Тестовая глава\n" + ("Обычный текст главы. " * 80)
        for i in range(1, 101)
    )
    names = [f"Глава {i}" for i in range(1200, 0, -1)]
    profiler = PerformanceProfiler()
    results = [
        measure("natural_sort_1200", lambda: sorted(names, key=natural_keys)),
        measure("split_txt_100_chapters", lambda: split_into_chapters_from_txt(chapter_text)),
        measure("performance_snapshot", profiler.current_snapshot),
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
