from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from time import perf_counter
from typing import Callable

from PyQt6.QtGui import QColor

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QObject, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.statistics.bookmarks import enrich_bookmark_dynamics
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.statistics.ui.dashboard import StatisticsWidget
from full_cycle_app.statistics.ui.chart import StatisticsChartWidget
from full_cycle_app.ui.preferences import ui_preferences


_SORT_ROLE = 0x0101


def _fmt_int(value) -> str:
    try:
        return f"{int(value or 0):,}".replace(",", " ")
    except Exception:
        return "0"


def _parse_iso_date(value: str):
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _start_for_days(end_date: str, days: int, fallback: str = "") -> str:
    clean_days = max(0, int(days or 0))
    if clean_days <= 0:
        return str(fallback or "")
    try:
        end_dt = datetime.strptime(str(end_date or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return str(fallback or "")
    return (end_dt - timedelta(days=clean_days - 1)).isoformat()


def _rank_dynamics(rows: list[dict], mode: str, *, min_days: int) -> list[dict]:
    data = list(rows or [])
    eligible = [
        row for row in data
        if int(row.get("recent_stat_days") or 0) >= min_days
    ]
    if mode == "total":
        return sorted(
            data,
            key=lambda row: (
                int(row.get("total_bookmarks") or 0),
                int(row.get("recent_growth") or 0),
            ),
            reverse=True,
        )
    if mode == "lagging":
        candidates = eligible or data
        return sorted(
            candidates,
            key=lambda row: (
                float(row.get("recent_rate") or 0.0),
                -int(row.get("total_bookmarks") or 0),
            ),
        )
    if mode == "acceleration":
        candidates = [
            row for row in eligible
            if int(row.get("previous_stat_days") or 0) >= min_days
            and (float(row.get("recent_rate") or 0.0) > 0 or float(row.get("previous_rate") or 0.0) > 0)
        ]

        def acceleration_key(row: dict) -> tuple[float, int]:
            previous_rate = float(row.get("previous_rate") or 0.0)
            recent_rate = float(row.get("recent_rate") or 0.0)
            trend = row.get("trend_pct")
            score = 1_000_000.0 if previous_rate <= 0 < recent_rate else float(trend or 0.0)
            return score, int(row.get("recent_growth") or 0)

        return sorted(candidates or eligible or data, key=acceleration_key, reverse=True)
    return sorted(
        data,
        key=lambda row: (
            int(row.get("recent_growth") or 0),
            float(row.get("recent_rate") or 0.0),
            int(row.get("total_bookmarks") or 0),
        ),
        reverse=True,
    )


def _normalize_growth_points(points: list[dict]) -> list[dict]:
    """Convert all-time cumulative per-book points into growth inside the visible window."""
    baselines: dict[int, float] = {}
    out: list[dict] = []
    for raw in points or []:
        row = dict(raw)
        project_id = int(row.get("project_id") or 0)
        total = float(row.get("bookmarks_total") or row.get("value") or 0.0)
        new = float(row.get("bookmarks_new") or 0.0)
        if project_id not in baselines:
            baselines[project_id] = total - new
        row["value"] = max(0.0, total - baselines[project_id])
        out.append(row)
    return out


class _SortItem(QTableWidgetItem):
    def __lt__(self, other) -> bool:
        if isinstance(other, QTableWidgetItem):
            left = self.data(_SORT_ROLE)
            right = other.data(_SORT_ROLE)
            if left is not None and right is not None:
                try:
                    return left < right
                except TypeError:
                    return str(left).casefold() < str(right).casefold()
        return super().__lt__(other)

__all__ = [name for name in globals() if not name.startswith('__')]
