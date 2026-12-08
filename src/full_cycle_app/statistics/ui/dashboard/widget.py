from PyQt6.QtWidgets import QWidget

from .shell import ShellStatisticsWidgetMixin
from .loading import LoadingStatisticsWidgetMixin
from .summary import SummaryStatisticsWidgetMixin
from .charts import ChartsStatisticsWidgetMixin
from .export import ExportStatisticsWidgetMixin

class StatisticsWidget(ShellStatisticsWidgetMixin, LoadingStatisticsWidgetMixin, SummaryStatisticsWidgetMixin, ChartsStatisticsWidgetMixin, ExportStatisticsWidgetMixin, QWidget):
    """Rulate sales + local API/publication statistics backed by ProjectStore."""

    COL_CHECK = 0
    COL_PROJECT = 1
    COL_RULATE = 2
    COL_TODAY = 3
    COL_7D = 4
    COL_30D = 5
    COL_ALL = 6
    COL_VIEWS = 7
    COL_PURCHASES = 8
    COL_SUBSCRIPTIONS = 9
    COL_API_REQUESTS = 10
    COL_API_TOKENS = 11
    COL_LAST_DATE = 12

