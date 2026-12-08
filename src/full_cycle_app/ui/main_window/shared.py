from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, date
from pathlib import Path

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QThread, QTimer, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableView,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.projects.filters import project_ids_for_lifecycles
from full_cycle_app.common.performance import performance_profiler, profiled_operation
from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.projects.listing import project_translation_in_progress
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.rulate.project_resolver import RulateProjectInfo
from full_cycle_app.rulate.worker import RulateProjectResolveWorker
from full_cycle_app.rulate.chapter_sync import RulateChapterSyncWorker
from full_cycle_app.rulate.account_sync import RulateAccountProjectsSyncWorker
from full_cycle_app.rulate.source_discovery import RulateSourceDiscoveryWorker
from full_cycle_app.rulate.account_books import RulateAccountBooksWorker
from full_cycle_app.rulate.profile_browser import RulateProfileBrowserWorker
from full_cycle_app.browser.runtime import terminate_owned_profile_chrome
from full_cycle_app.browser.sessions import ManualChromeSessionRegistry
from full_cycle_app.advertising.maintenance import ChapterAdMaintenanceController
from full_cycle_app.publishing.chapter_maintenance import RulateChapterMaintenanceController
from full_cycle_app.publishing.worker import LoginWorker
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.common.utils import detect_chrome_exe
from full_cycle_app.sources.parsers.chapter_storage import map_parse_pages_to_toc
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.importers.files import (
    epub_chapter_url,
    epub_source_identity,
    inspect_epub_chapters,
    load_epub_chapters,
    remap_generated_epub_chapters_to_txt,
    txt_chapter_url,
    txt_source_identity,
)
from full_cycle_app.sources.ui.epub_import import EpubChapterImportDialog
from full_cycle_app.projects.ui.dialogs import AddProjectDialog, AddSourceDialog, ProjectCardDialog
from full_cycle_app.sources.ui.chapter_editor import SourceChapterEditorDialog, ManualSourceChapterEditorDialog
from full_cycle_app.translation.ui.editor.window import TranslatedChapterEditorDialog
from full_cycle_app.accounts.ui.rulate import AddRulateAccountDialog, RulateAccountsWidget
from full_cycle_app.accounts.ui.books import AccountBooksImportDialog
from full_cycle_app.automation.ui.window import AutoProjectSelectionDialog, AutoRunLogDialog, AutoRunReviewDialog
from full_cycle_app.accounts.ui.full_sync import AccountFullSyncSetupDialog
from full_cycle_app.ui.settings import SettingsDialog
from full_cycle_app.projects.ui.deletion import ProjectDeletionWorker
from full_cycle_app.browser.profiles import get_requests_cookies_path, get_shared_profile_dir


from full_cycle_app.projects.ui.status import _STAGE_LABELS, _STATUS_LABELS, _LIFECYCLE_LABELS
from full_cycle_app.projects.ui.table_model import ProjectColumns, ProjectTableModel

__all__ = [name for name in globals() if not name.startswith('__')]
