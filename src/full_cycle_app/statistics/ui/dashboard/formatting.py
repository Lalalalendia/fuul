from __future__ import annotations

from PyQt6.QtWidgets import QTableWidgetItem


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


__all__ = [
    "_fmt_int",
    "_fmt_money",
    "_fmt_tokens",
    "_fmt_pct",
    "_fmt_ratio",
    "_SORT_ROLE",
    "_SummarySortItem",
]
