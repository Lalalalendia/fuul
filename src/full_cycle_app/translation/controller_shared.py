from __future__ import annotations

import json
import math
import os
import re
import uuid
import sqlite3
import traceback
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup
from PyQt6 import QtCore

from full_cycle_app.quality import QcService
from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.common.performance import performance_profiler
from full_cycle_app.translation.epub_bridge import (
    build_source_epub,
    list_source_epub_chapter_indexes,
    validate_source_epub,
    working_source_text,
)
from full_cycle_app.translation.runtime import GeminiRuntime
from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.utils.glossary_tools import TaskPreparer
from full_cycle_app.translation.gemini.utils.language_tools import LanguageDetector
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.translation.gemini.core.translation_text_salvage import sanitize_rendered_html_text_nodes


class TranslationTaskWorker(QtCore.QThread):
    def __init__(self, target, *args, parent=None, **kwargs):
        # Сохраняет callable и его аргументы для одного диагностичного background шага translator adapter.
        super().__init__(parent)
        self.target = target
        self.args = args
        self.kwargs = kwargs
        self.result = None
        self.error = ""

    def run(self) -> None:
        # Выполняет callable и сохраняет полный traceback вместо проглатывания ошибки existing TaskDBWorker.
        try:
            self.result = self.target(*self.args, **self.kwargs)
        except Exception:
            self.error = traceback.format_exc()

__all__ = [name for name in globals() if not name.startswith('__')]
