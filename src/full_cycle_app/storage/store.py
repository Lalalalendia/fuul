from full_cycle_app.storage.primitives import (
    annotations,
    copy,
    json,
    sqlite3,
    bisect_left,
    bisect_right,
    datetime,
    timedelta,
    html_escape,
    contextmanager,
    Path,
    Empty,
    Full,
    LifoQueue,
    Lock,
    Any,
    AccountRow,
    AutomationRunRow,
    FullSyncRunRow,
    ProjectRow,
    ProjectSourceRow,
    RulateChapterRow,
    SourceChapterRow,
    profiled_sqlite_connect,
)

from full_cycle_app.storage.base import ConnectionSchemaRepositoryMixin
from full_cycle_app.accounts.repository import AccountsRepositoryMixin
from full_cycle_app.projects.repository import ProjectsRepositoryMixin
from full_cycle_app.rulate.repository import RulateChaptersRepositoryMixin
from full_cycle_app.advertising.repository import AdvertisingRepositoryMixin
from full_cycle_app.rulate.source_repository import SourceDiscoveryRepositoryMixin
from full_cycle_app.sources.repository import SourcesRepositoryMixin
from full_cycle_app.translation.repository import TranslationsRepositoryMixin
from full_cycle_app.quality.repository import QualityRepositoryMixin
from full_cycle_app.publishing.repository import PublishingRepositoryMixin
from full_cycle_app.translation.glossary.repository import GlossaryRepositoryMixin
from full_cycle_app.translation.usage_repository import ApiUsageRepositoryMixin
from full_cycle_app.statistics.repository import StatisticsRepositoryMixin
from full_cycle_app.statistics.translators_repository import TranslatorStatisticsRepositoryMixin
from full_cycle_app.advertising.analytics_repository import AdAnalyticsRepositoryMixin
from full_cycle_app.automation.repository import AutomationRepositoryMixin
from full_cycle_app.boosty.repository import BoostyRepositoryMixin
from full_cycle_app.boosty.manager import BoostyManagerRepositoryMixin


class ProjectStore(
    ConnectionSchemaRepositoryMixin, AccountsRepositoryMixin, ProjectsRepositoryMixin,
    RulateChaptersRepositoryMixin, AdvertisingRepositoryMixin, SourceDiscoveryRepositoryMixin,
    SourcesRepositoryMixin, TranslationsRepositoryMixin, QualityRepositoryMixin,
    PublishingRepositoryMixin, GlossaryRepositoryMixin, ApiUsageRepositoryMixin,
    StatisticsRepositoryMixin, TranslatorStatisticsRepositoryMixin, AdAnalyticsRepositoryMixin, AutomationRepositoryMixin, BoostyRepositoryMixin, BoostyManagerRepositoryMixin, object,
):
    """Application persistence facade retaining the stable ProjectStore API."""

    def __init__(self, db_path):
        super().__init__(db_path)
        self.cleanup_101kks_source_boilerplate()
