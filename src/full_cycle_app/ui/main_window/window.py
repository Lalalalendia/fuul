from full_cycle_app.projects.ui.table_model import ProjectColumns

from full_cycle_app.common.class_composition import composed_from

from .shell import MainWindowShell
from .accounts import AccountsMainWindowActions
from .full_sync import FullSyncMainWindowActions
from .source_discovery import SourceDiscoveryMainWindowActions
from .account_sync import AccountSyncMainWindowActions
from .projects import ProjectsMainWindowActions
from .translation_setup import TranslationSetupMainWindowActions
from .automation import AutomationMainWindowActions
from .translation import TranslationRuntimeMainWindowActions
from .sources import SourceRuntimeMainWindowActions
from .source_monitoring import SourceMonitoringMainWindowActions
from .rulate import RulateRuntimeMainWindowActions
from .publishing import PublishingMainWindowActions
from .boosty import BoostyMainWindowActions
from .maintenance import MaintenanceMainWindowActions

@composed_from(
    AccountsMainWindowActions,
    FullSyncMainWindowActions,
    SourceDiscoveryMainWindowActions,
    AccountSyncMainWindowActions,
    ProjectsMainWindowActions,
    TranslationSetupMainWindowActions,
    AutomationMainWindowActions,
    TranslationRuntimeMainWindowActions,
    SourceRuntimeMainWindowActions,
    SourceMonitoringMainWindowActions,
    RulateRuntimeMainWindowActions,
    PublishingMainWindowActions,
    BoostyMainWindowActions,
    MaintenanceMainWindowActions,
)
class MainWindow(MainWindowShell):
    COL_ID = ProjectColumns.COL_ID
    COL_TITLE = ProjectColumns.COL_TITLE
    COL_COVER = ProjectColumns.COL_COVER
    COL_CHAPTERS = ProjectColumns.COL_CHAPTERS
    COL_RULATE_ID = ProjectColumns.COL_RULATE_ID
    COL_SOURCE = ProjectColumns.COL_SOURCE
    COL_TRANSLATED = ProjectColumns.COL_TRANSLATED
    COL_BUFFER = ProjectColumns.COL_BUFFER
    COL_READINESS = ProjectColumns.COL_READINESS
    COL_BOOKMARKS = ProjectColumns.COL_BOOKMARKS

