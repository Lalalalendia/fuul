from PyQt6.QtCore import pyqtSignal
from full_cycle_app.common.class_composition import composed_from
from .card.add_dialogs import AddProjectDialog, AddSourceDialog
from .card.glossary import GlossaryProjectCardActions
from .card.exchange import ChapterExchangeProjectCardActions
from .card.misc import MiscProjectCardActions
from .card.publishing import PublishingProjectCardActions
from .card.rulate_toc import RulateTocProjectCardActions
from .card.shell import ProjectCardShell
from .card.source_toc import SourceTocProjectCardActions
from .card.translation import TranslationProjectCardActions
@composed_from(
    SourceTocProjectCardActions,
    RulateTocProjectCardActions,
    GlossaryProjectCardActions,
    ChapterExchangeProjectCardActions,
    TranslationProjectCardActions,
    PublishingProjectCardActions,
    MiscProjectCardActions,
)
class ProjectCardDialog(ProjectCardShell):
    add_source_requested = pyqtSignal(int)
    source_file_import_requested = pyqtSignal(int)
    translation_file_import_requested = pyqtSignal(int)
    source_properties_requested = pyqtSignal(int)
    stop_source_requested = pyqtSignal()
    source_toc_requested = pyqtSignal(object)
    source_selected = pyqtSignal(int)
    source_auto_check_changed = pyqtSignal(int, bool)
    parse_text_requested = pyqtSignal(object)
    stop_text_requested = pyqtSignal()
    translate_requested = pyqtSignal(object)
    add_translation_keys_requested = pyqtSignal(int)
    stop_translation_requested = pyqtSignal()
    glossary_save_requested = pyqtSignal(int, object)
    glossary_reload_requested = pyqtSignal(int)
    glossary_generate_requested = pyqtSignal(object)
    glossary_generate_new_requested = pyqtSignal(object)
    source_chapter_open_requested = pyqtSignal(object)
    manual_source_text_requested = pyqtSignal(object)
    translated_chapter_open_requested = pyqtSignal(object)
    publish_requested = pyqtSignal(object)
    stop_publish_requested = pyqtSignal()
    rulate_toc_sync_requested = pyqtSignal(int)
    rulate_text_sync_requested = pyqtSignal(int)
    stop_rulate_sync_requested = pyqtSignal()
    chapter_link_requested = pyqtSignal(object)
    chapter_unlink_requested = pyqtSignal(object)
    delete_project_requested = pyqtSignal(int)
    lifecycle_status_changed = pyqtSignal(int, str)
    open_rulate_requested = pyqtSignal(int, str)
    open_project_url_requested = pyqtSignal(int, str)
    ads_excluded_changed = pyqtSignal(int, bool)
    chapter_ads_refresh_requested = pyqtSignal(object)
    stop_chapter_ads_requested = pyqtSignal()
    chapter_reupload_requested = pyqtSignal(object)
    file_reupload_requested = pyqtSignal(object)
    chapter_delete_requested = pyqtSignal(object)
    stop_chapter_maintenance_requested = pyqtSignal()
__all__ = ["AddProjectDialog", "AddSourceDialog", "ProjectCardDialog"]
