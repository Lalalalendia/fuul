from PyQt6 import QtCore

from .lifecycle import LifecycleTranslationControllerMixin
from .preparation import PreparationTranslationControllerMixin
from .glossary_controller import GlossaryTranslationControllerMixin
from .execution import TranslationTranslationControllerMixin
from .retry import RetryUsageTranslationControllerMixin

class GeminiTranslationController(LifecycleTranslationControllerMixin, PreparationTranslationControllerMixin, GlossaryTranslationControllerMixin, TranslationTranslationControllerMixin, RetryUsageTranslationControllerMixin, QtCore.QObject):
    log = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int)
    busy = QtCore.pyqtSignal(bool)
    stage_changed = QtCore.pyqtSignal(str)
    glossary_updated = QtCore.pyqtSignal(int)
    translations_checkpointed = QtCore.pyqtSignal(object)
    tasks_changed = QtCore.pyqtSignal(object)
    network_state_changed = QtCore.pyqtSignal(object)
    key_replenishment_requested = QtCore.pyqtSignal(object)
    finished = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

