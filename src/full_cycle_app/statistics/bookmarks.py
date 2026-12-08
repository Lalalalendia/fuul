from __future__ import annotations

from statistics import median
from typing import Any


def enrich_bookmark_dynamics(
    rows: list[dict[str, Any]],
    *,
    window_days: int = 30,
    min_observed_days: int = 7,
) -> dict[str, Any]:
    """Enrich per-book bookmark growth with peer and momentum analytics.

    ``status`` remains the original three-way label for backwards compatibility.
    New UI code should prefer ``status_label``/``status_code`` which separate
    portfolio contribution, peer speed and deceleration into understandable states.
    """
    clean_window = max(1, int(window_days or 1))
    min_days = max(1, min(clean_window, int(min_observed_days or 1)))
    prepared: list[dict[str, Any]] = []
    eligible_rates: list[float] = []
    portfolio_growth = 0

    for raw in rows or []:
        item = dict(raw)
        recent_growth = max(0, int(item.get("recent_growth") or 0))
        previous_growth = max(0, int(item.get("previous_growth") or 0))
        recent_days = max(0, int(item.get("recent_stat_days") or 0))
        previous_days = max(0, int(item.get("previous_stat_days") or 0))
        recent_rate = recent_growth / recent_days if recent_days > 0 else 0.0
        previous_rate = previous_growth / previous_days if previous_days > 0 else 0.0
        item.update(
            {
                "recent_growth": recent_growth,
                "previous_growth": previous_growth,
                "recent_stat_days": recent_days,
                "previous_stat_days": previous_days,
                "recent_rate": recent_rate,
                "previous_rate": previous_rate,
            }
        )
        if previous_rate > 0:
            item["trend_pct"] = (recent_rate - previous_rate) / previous_rate * 100.0
        elif recent_rate > 0:
            item["trend_pct"] = None
        else:
            item["trend_pct"] = 0.0
        portfolio_growth += recent_growth
        if recent_days >= min_days:
            eligible_rates.append(recent_rate)
        prepared.append(item)

    median_rate = float(median(eligible_rates)) if eligible_rates else 0.0

    dominant_count = 0
    fast_count = 0
    stable_count = 0
    slowing_count = 0
    lagging_count = 0
    insufficient_count = 0
    books_with_growth = 0

    # Keep the legacy counters/labels for callers created before the redesigned
    # analytics window.  They intentionally preserve the previous semantics.
    legacy_dominant_count = 0
    legacy_average_count = 0
    legacy_lagging_count = 0
    legacy_insufficient_count = 0

    for item in prepared:
        recent_days = int(item.get("recent_stat_days") or 0)
        recent_growth = int(item.get("recent_growth") or 0)
        recent_rate = float(item.get("recent_rate") or 0.0)
        previous_rate = float(item.get("previous_rate") or 0.0)
        trend = item.get("trend_pct")
        share_pct = (recent_growth / portfolio_growth * 100.0) if portfolio_growth > 0 else 0.0
        ratio = (recent_rate / median_rate) if median_rate > 0 else (float("inf") if recent_rate > 0 else 1.0)
        item["share_pct"] = share_pct
        item["median_ratio"] = ratio
        if recent_growth > 0:
            books_with_growth += 1

        # Legacy classification used by older screens/tests.
        if recent_days < min_days:
            legacy_status = "Мало данных"
            legacy_insufficient_count += 1
        elif median_rate <= 0:
            legacy_status = "Доминирует" if recent_rate > 0 else "Средний"
            if legacy_status == "Доминирует":
                legacy_dominant_count += 1
            else:
                legacy_average_count += 1
        elif ratio >= 2.0 and (share_pct >= 10.0 or len(eligible_rates) < 10):
            legacy_status = "Доминирует"
            legacy_dominant_count += 1
        elif ratio < 0.65:
            legacy_status = "Отстаёт"
            legacy_lagging_count += 1
        else:
            legacy_status = "Средний"
            legacy_average_count += 1
        item["status"] = legacy_status

        # Human-facing classification.  Deceleration is evaluated before peer
        # speed: a large title can still be slowing down even while remaining well
        # above the catalogue median.
        if recent_days < min_days:
            code = "insufficient"
            label = "⚫ Нет данных"
            insufficient_count += 1
        elif share_pct >= 8.0 and (median_rate <= 0 or ratio >= 1.5) and recent_growth > 0:
            code = "dominant"
            label = "🔥 Доминирует"
            dominant_count += 1
        elif previous_rate > 0 and trend is not None and float(trend) <= -35.0:
            code = "slowing"
            label = "🟠 Замедляется"
            slowing_count += 1
        elif recent_growth > 0 and (median_rate <= 0 or ratio >= 1.5):
            code = "fast"
            label = "🟢 Быстро растёт"
            fast_count += 1
        elif recent_growth <= 0 or (median_rate > 0 and ratio < 0.65):
            code = "lagging"
            label = "🔴 Отстаёт"
            lagging_count += 1
        else:
            code = "stable"
            label = "⚪ Стабильно"
            stable_count += 1
        item["status_code"] = code
        item["status_label"] = label

    prepared.sort(
        key=lambda row: (
            int(row.get("recent_growth") or 0),
            float(row.get("recent_rate") or 0.0),
            int(row.get("total_bookmarks") or 0),
        ),
        reverse=True,
    )
    for rank, item in enumerate(prepared, 1):
        item["rank"] = rank

    return {
        "rows": prepared,
        "window_days": clean_window,
        "min_observed_days": min_days,
        "median_rate": median_rate,
        "portfolio_growth": portfolio_growth,
        "eligible_books": len(eligible_rates),
        "books_with_growth": books_with_growth,
        "dominant_count": dominant_count,
        "fast_count": fast_count,
        "stable_count": stable_count,
        "slowing_count": slowing_count,
        "lagging_count": lagging_count,
        "insufficient_count": insufficient_count,
        # Backwards-compatible summary keys.
        "legacy_dominant_count": legacy_dominant_count,
        "average_count": legacy_average_count,
        "legacy_lagging_count": legacy_lagging_count,
        "legacy_insufficient_count": legacy_insufficient_count,
    }
