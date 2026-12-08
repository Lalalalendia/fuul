import re

from PyQt6.QtCore import pyqtSignal

from full_cycle_app.common.class_composition import composed_from

from .editing import EditingEditorActions
from .alice_selection import AliceSelectionEditorActions
from .navigation import NavigationEditorActions
from .persistence import PersistenceEditorActions
from .qc import QcEditorActions
from .search_replace_actions import SearchReplaceEditorActions
from .shell import EditorShell


@composed_from(
    NavigationEditorActions,
    EditingEditorActions,
    AliceSelectionEditorActions,
    SearchReplaceEditorActions,
    QcEditorActions,
    PersistenceEditorActions,
)
class TranslatedChapterEditorDialog(EditorShell):
    chapter_reupload_requested = pyqtSignal(object)
    chapter_delete_requested = pyqtSignal(object)
    stop_chapter_maintenance_requested = pyqtSignal()
    project_log_requested = pyqtSignal(str)

    LATIN_RE = re.compile(r"[A-Za-z]")
    CJK_RE = re.compile(r"[\u3400-\u9FFF]")


__all__ = ["TranslatedChapterEditorDialog"]
