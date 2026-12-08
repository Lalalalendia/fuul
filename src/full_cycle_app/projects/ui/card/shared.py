from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.sources.chapter_titles import editor_chapter_title
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.translation.ui.glossary import ProjectGlossaryWidget
from full_cycle_app.statistics.ui.project import ProjectStatisticsWidget
from full_cycle_app.quality.ui.term_consistency import ProjectTermConsistencyWidget
from full_cycle_app.translation.ui.tasks import TranslationTasksWidget
from full_cycle_app.publishing.continuity import analyze_publish_selection, format_publish_gap_summary
from full_cycle_app.rulate.toc_numbering import analyze_rulate_toc_numbering
from full_cycle_app.sources.parsers.toc_quality import analyze_source_toc_titles
from full_cycle_app.translation.selection import format_chapter_ranges, missing_translation_indexes, selectable_translation_entries



_LIFECYCLE_LABELS = {
    "active": "Активный",
    "completed": "Завершён",
    "archive": "Архив",
}


def _format_schedule_short(value: str) -> str:
    try:
        dt = datetime.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError):
        return ""
    return dt.strftime("%d.%m %H:%M")


_STATUS_COLORS = {
    "ok": QColor("#218c4f"),
    "warn": QColor("#b27600"),
    "error": QColor("#c23b3b"),
    "link": QColor("#2f6fba"),
}


def _status_brush_for(kind: str) -> QBrush | None:
    color = _STATUS_COLORS.get(str(kind or ""))
    return QBrush(color) if color is not None else None


def _format_number_ranges(values: list[int]) -> str:
    numbers = sorted({int(value) for value in values if int(value or 0) > 0})
    if not numbers:
        return "—"
    ranges: list[str] = []
    start = prev = numbers[0]
    for value in numbers[1:]:
        if value == prev + 1:
            prev = value
            continue
        ranges.append(f"#{start}" if start == prev else f"#{start}–{prev}")
        start = prev = value
    ranges.append(f"#{start}" if start == prev else f"#{start}–{prev}")
    return ", ".join(ranges)

__all__ = [name for name in globals() if not name.startswith('__')]
