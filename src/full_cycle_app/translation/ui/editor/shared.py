from __future__ import annotations

import html
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
from PyQt6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QObject, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QFont as QtGuiFont, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QSpinBox,
    QStyle,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.quality import QcService, STRUCTURE_QC_KEYS
from full_cycle_app.quality.fingerprint import attach_qc_fingerprint, build_qc_fingerprint, glossary_revision, qc_is_current
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.sources.chapter_titles import (
    classify_chapter_title_pair,
    editor_chapter_title,
    extract_chapter_number_smart,
    extract_translated_title_from_html,
    format_chapter_title_tooltip,
    strip_leading_translated_title,
)
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.quality.ui.alignment_review import AlignmentReviewWidget
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.sources.parsers.site_profiles import ChapterTitleRules, SiteParserProfileStore
from full_cycle_app.translation.text_replace import TextReplaceOptions, count_text_matches, replace_visible_html_text
from full_cycle_app.quality.ui.highlight import qc_highlight_ranges

__all__ = [name for name in globals() if not name.startswith('__')]
