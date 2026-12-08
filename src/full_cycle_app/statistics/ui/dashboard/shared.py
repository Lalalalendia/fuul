from __future__ import annotations

from datetime import datetime, timedelta
from time import perf_counter
from typing import Callable

from PyQt6.QtCore import QDate, QSignalBlocker, QThread, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.statistics.bookmarks import enrich_bookmark_dynamics
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.rulate.statistics import RulateStatsSyncWorker
from full_cycle_app.rulate.advertising import RulateAdHistorySyncWorker, RulateAdPurchaseWorker
from full_cycle_app.advertising.ui.window import AdsPurchaseDialog
from full_cycle_app.statistics.ui.chart import StatisticsChartWidget


def _fmt_int(value) -> str:
    try:
        return f"{int(value or 0):,}".replace(",", " ")
    except Exception:
        return "0"


def _fmt_money(value) -> str:
    try:
        number = float(value or 0.0)
    except Exception:
        number = 0.0
    return f"{number:,.2f}".replace(",", " ")


def _fmt_tokens(value) -> str:
    try:
        number = int(value or 0)
    except Exception:
        number = 0
    if number >= 1_000_000:
        return f"{number / 1_000_000:.2f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}k"
    return str(number)


def _fmt_pct(value) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):+.1f}%"
    except Exception:
        return "—"


def _fmt_ratio(value) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.2f}x"
    except Exception:
        return "—"


_SORT_ROLE = 0x0101  # Qt.UserRole + 1; UserRole itself stores project_id.


class _SummarySortItem(QTableWidgetItem):
    """QTableWidgetItem that sorts by a raw value instead of formatted text."""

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
