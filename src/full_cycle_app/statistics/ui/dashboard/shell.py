from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QDate, QThread, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QHBoxLayout, QHeaderView, QLabel,
    QProgressBar, QPushButton, QSplitter, QTabWidget, QTableWidget, QVBoxLayout, QWidget,
)

from full_cycle_app.statistics.ui.chart import StatisticsChartWidget
from full_cycle_app.storage.store import ProjectStore

class ShellStatisticsWidgetMixin:
    def __init__(self, *, project_store: ProjectStore, log_fn: Callable[[str], None] | None = None, parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self.log_fn = log_fn or print
        self._thread: QThread | None = None
        self._worker: object | None = None
        self._active_operation = ""
        self._summary_sort_column: int | None = None
        self._summary_sort_order = Qt.SortOrder.AscendingOrder
        self._ad_history_dirty = True
        self._ad_analytics_dirty = True
        self._bookmark_portfolio_dirty = True
        self._bookmark_portfolio_analysis: dict = {}
        self._detail_project_id = 0
        self._daily_loaded_project_id = 0
        self._api_loaded_project_id = 0
        self._publication_loaded_project_id = 0
        self._summary_loading = False
        self._build_ui()
        self.refresh_accounts()

    def _log(self, message: str) -> None:
        try:
            self.log_fn(str(message))
        except Exception:
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        self.toolbar_layout = toolbar
        toolbar.addWidget(QLabel("Rulate-аккаунт:"))
        self.account_combo = QComboBox()
        self.account_combo.currentIndexChanged.connect(self.reload_summaries)
        toolbar.addWidget(self.account_combo)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(self.reload_summaries)
        toolbar.addWidget(self.refresh_button)
        self.sync_button = QPushButton("📊 Собрать статистику")
        self.sync_button.setToolTip("Собирает /stat и /members: продажи, профили переводчиков и их доли. Первый сбор статистики: «Всё время»; далее: «Месяц»")
        self.sync_button.clicked.connect(lambda: self._start_sync(force_full=False))
        toolbar.addWidget(self.sync_button)
        self.full_sync_button = QPushButton("📚 Пересобрать всю историю")
        self.full_sync_button.clicked.connect(lambda: self._start_sync(force_full=True))
        toolbar.addWidget(self.full_sync_button)
        self.ad_button = QPushButton("📣 Реклама")
        self.ad_button.setToolTip("Купить размещение в рекомендациях для отмеченных книг")
        self.ad_button.clicked.connect(self._start_ad_purchase)
        toolbar.addWidget(self.ad_button)
        self.ad_history_button = QPushButton("\u21bb \u0418\u0441\u0442\u043e\u0440\u0438\u044f \u0440\u0435\u043a\u043b\u0430\u043c\u044b")
        self.ad_history_button.setToolTip("\u0417\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u0432\u0441\u044e \u0438\u0441\u0442\u043e\u0440\u0438\u044e \u0440\u0435\u043a\u043b\u0430\u043c\u044b \u0438\u0437 \u043f\u0440\u043e\u0444\u0438\u043b\u044f Rulate")
        self.ad_history_button.clicked.connect(self._start_ad_history_sync)
        toolbar.addWidget(self.ad_history_button)
        self.stop_sync_button = QPushButton("⏹ Стоп")
        self.stop_sync_button.setToolTip("Остановить сбор после текущей безопасной браузерной операции")
        self.stop_sync_button.setEnabled(False)
        self.stop_sync_button.clicked.connect(self._stop_sync)
        toolbar.addWidget(self.stop_sync_button)
        toolbar.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedWidth(180)
        self.progress.setVisible(False)
        toolbar.addWidget(self.progress)
        root.addLayout(toolbar)

        self.summary_table = QTableWidget(0, 13)
        self.summary_table.setHorizontalHeaderLabels([
            "✓", "Книга", "Rulate ID", "Доход сегодня", "7 дней", "30 дней", "Всего",
            "Просмотры 30д", "Покупки 30д", "Подписки 30д", "API", "Токены", "Последняя дата",
        ])
        self.summary_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.summary_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.summary_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.summary_table.setAlternatingRowColors(True)
        self.summary_table.verticalHeader().setVisible(False)
        self.summary_table.itemSelectionChanged.connect(self._reload_details)
        self.summary_table.itemChanged.connect(self._on_summary_item_changed)
        header = self.summary_table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.sectionClicked.connect(self._on_summary_header_clicked)
        check_header = self.summary_table.horizontalHeaderItem(self.COL_CHECK)
        if check_header is not None:
            check_header.setToolTip("Нажмите, чтобы отметить все книги; повторный клик снимает все отметки")
        header.setSectionResizeMode(self.COL_PROJECT, QHeaderView.ResizeMode.Stretch)
        for col in range(self.summary_table.columnCount()):
            if col != self.COL_PROJECT:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.summary_table, 3)

        self.details_tabs = QTabWidget()
        root.addWidget(self.details_tabs, 2)

        self.daily_table = QTableWidget(0, 10)
        self.daily_table.setHorizontalHeaderLabels([
            "Дата", "Просмотры", "Лайки", "Спасибо", "Закладки", "Доход",
            "Поддержка автора", "Покупки", "Подписки", "Аудио",
        ])
        self.daily_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.daily_table.setAlternatingRowColors(True)
        self.daily_table.verticalHeader().setVisible(False)
        daily_header = self.daily_table.horizontalHeader()
        daily_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        daily_header.resizeSection(0, 105)
        for col in range(1, self.daily_table.columnCount()):
            daily_header.resizeSection(col, 95)
        self._daily_tab_index = self.details_tabs.addTab(self.daily_table, "Продажи по дням")

        api_page = QWidget()
        api_root = QVBoxLayout(api_page)
        api_root.setContentsMargins(0, 0, 0, 0)
        self.api_summary = QLabel("API: —")
        api_root.addWidget(self.api_summary)
        self.api_table = QTableWidget(0, 9)
        self.api_table.setHorizontalHeaderLabels([
            "Дата", "Операция", "Модель", "Глав", "Запросы", "Попытки", "Input", "Output", "Всего токенов",
        ])
        self.api_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.api_table.setAlternatingRowColors(True)
        self.api_table.verticalHeader().setVisible(False)
        api_header = self.api_table.horizontalHeader()
        api_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        api_header.resizeSection(0, 145)
        api_header.resizeSection(1, 125)
        api_header.resizeSection(2, 150)
        for col in range(3, self.api_table.columnCount()):
            api_header.resizeSection(col, 90)
        api_root.addWidget(self.api_table, 1)
        self._api_tab_index = self.details_tabs.addTab(api_page, "API")

        pub_page = QWidget()
        pub_root = QVBoxLayout(pub_page)
        pub_root.setContentsMargins(0, 0, 0, 0)
        self.publication_summary = QLabel("Публикации: —")
        pub_root.addWidget(self.publication_summary)
        self.publication_table = QTableWidget(0, 5)
        self.publication_table.setHorizontalHeaderLabels(["#", "Глава", "Платная", "Отложена", "Дата"])
        self.publication_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.publication_table.setAlternatingRowColors(True)
        self.publication_table.verticalHeader().setVisible(False)
        self.publication_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (0, 2, 3, 4):
            self.publication_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        pub_root.addWidget(self.publication_table, 1)
        self._publication_tab_index = self.details_tabs.addTab(pub_page, "Публикации")

        graph_page = QWidget()
        graph_root = QVBoxLayout(graph_page)
        graph_root.setContentsMargins(0, 0, 0, 0)
        graph_controls = QHBoxLayout()
        graph_controls.addWidget(QLabel("Книги:"))
        self.graph_scope = QComboBox()
        self.graph_scope.addItem("Отмеченные", "checked")
        self.graph_scope.addItem("Все книги аккаунта", "all")
        self.graph_scope.addItem("Все книги всех аккаунтов", "all_accounts")
        graph_controls.addWidget(self.graph_scope)
        graph_controls.addWidget(QLabel("Показатель:"))
        self.graph_metric = QComboBox()
        for label, key in (
            ("Доход", "income"), ("Просмотры", "views"), ("Покупки", "purchases"),
            ("Подписки", "subscriptions"), ("Закладки", "bookmarks"), ("Лайки", "likes"),
            ("Спасибо", "thanks"), ("Поддержка автора", "author_support"), ("Аудио", "audio"),
            ("Rulate ID / дата", "rulate_id_growth"),
        ):
            self.graph_metric.addItem(label, key)
        self.graph_metric.currentIndexChanged.connect(self._on_graph_metric_changed)
        graph_controls.addWidget(self.graph_metric)
        self.graph_mode = QComboBox()
        self.graph_mode.addItem("Сумма", "aggregate")
        self.graph_mode.addItem("По книгам", "series")
        graph_controls.addWidget(self.graph_mode)
        graph_controls.addWidget(QLabel("С:"))
        self.graph_start = QDateEdit()
        self.graph_start.setCalendarPopup(True)
        self.graph_start.setDisplayFormat("yyyy-MM-dd")
        self.graph_start.setDate(QDate.currentDate().addDays(-29))
        graph_controls.addWidget(self.graph_start)
        graph_controls.addWidget(QLabel("По:"))
        self.graph_end = QDateEdit()
        self.graph_end.setCalendarPopup(True)
        self.graph_end.setDisplayFormat("yyyy-MM-dd")
        self.graph_end.setDate(QDate.currentDate())
        graph_controls.addWidget(self.graph_end)
        for label, days in (("30д", 30), ("90д", 90), ("Год", 365)):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, n=days: self._set_graph_days(n))
            graph_controls.addWidget(button)
        self.graph_all_button = QPushButton("Всё")
        self.graph_all_button.clicked.connect(self._set_graph_all_dates)
        graph_controls.addWidget(self.graph_all_button)
        self.graph_build_button = QPushButton("📈 Построить")
        self.graph_build_button.clicked.connect(self._build_graph)
        graph_controls.addWidget(self.graph_build_button)
        graph_controls.addStretch(1)
        graph_root.addLayout(graph_controls)
        self.graph_summary = QLabel("Выберите показатель и постройте график")
        graph_root.addWidget(self.graph_summary)
        self.graph_chart = StatisticsChartWidget()
        graph_root.addWidget(self.graph_chart, 1)
        self.details_tabs.addTab(graph_page, "Графики")

        bookmark_portfolio_page = QWidget()
        bookmark_portfolio_root = QVBoxLayout(bookmark_portfolio_page)
        bookmark_portfolio_root.setContentsMargins(0, 0, 0, 0)
        bookmark_portfolio_root.setSpacing(6)

        bookmark_controls = QHBoxLayout()
        scope_label = QLabel("Все книги всех аккаунтов")
        scope_font = scope_label.font()
        scope_font.setBold(True)
        scope_label.setFont(scope_font)
        bookmark_controls.addWidget(scope_label)
        bookmark_controls.addWidget(QLabel("Сравнение:"))
        self.bookmark_window_combo = QComboBox()
        for label, days in (("14 дней", 14), ("30 дней", 30), ("60 дней", 60), ("90 дней", 90)):
            self.bookmark_window_combo.addItem(label, days)
        self.bookmark_window_combo.setCurrentIndex(1)
        self.bookmark_window_combo.currentIndexChanged.connect(self._mark_bookmark_portfolio_dirty)
        bookmark_controls.addWidget(self.bookmark_window_combo)
        bookmark_controls.addWidget(QLabel("График:"))
        self.bookmark_chart_mode = QComboBox()
        self.bookmark_chart_mode.addItem("Общий накопительный итог", "aggregate")
        self.bookmark_chart_mode.addItem("ТОП-12 по приросту", "growth")
        self.bookmark_chart_mode.addItem("ТОП-12 по накоплению", "total")
        self.bookmark_chart_mode.currentIndexChanged.connect(self._mark_bookmark_portfolio_dirty)
        bookmark_controls.addWidget(self.bookmark_chart_mode)
        bookmark_controls.addWidget(QLabel("История:"))
        self.bookmark_history_combo = QComboBox()
        self.bookmark_history_combo.addItem("Вся", 0)
        self.bookmark_history_combo.addItem("1 год", 365)
        self.bookmark_history_combo.addItem("180 дней", 180)
        self.bookmark_history_combo.addItem("90 дней", 90)
        self.bookmark_history_combo.currentIndexChanged.connect(self._mark_bookmark_portfolio_dirty)
        bookmark_controls.addWidget(self.bookmark_history_combo)
        self.bookmark_refresh_button = QPushButton("↻ Обновить")
        self.bookmark_refresh_button.clicked.connect(self._reload_bookmark_portfolio)
        bookmark_controls.addWidget(self.bookmark_refresh_button)
        bookmark_controls.addStretch(1)
        bookmark_portfolio_root.addLayout(bookmark_controls)

        self.bookmark_portfolio_summary = QLabel(
            "Накопительные закладки и сравнение темпа роста по всем книгам всех Rulate-аккаунтов."
        )
        self.bookmark_portfolio_summary.setWordWrap(True)
        bookmark_portfolio_root.addWidget(self.bookmark_portfolio_summary)
        self.bookmark_portfolio_hint = QLabel(
            "Оценка: «Доминирует» — темп не ниже 2× медианы и заметная доля общего прироста; "
            "«Отстаёт» — ниже 0,65× медианы; остальные книги с достаточной историей — «Средний». "
            "Темп сравнивается с предыдущим периодом той же длины."
        )
        self.bookmark_portfolio_hint.setWordWrap(True)
        bookmark_portfolio_root.addWidget(self.bookmark_portfolio_hint)

        bookmark_splitter = QSplitter(Qt.Orientation.Vertical)
        bookmark_splitter.setChildrenCollapsible(False)
        self.bookmark_portfolio_chart = StatisticsChartWidget()
        self.bookmark_portfolio_chart.setMinimumHeight(300)
        bookmark_splitter.addWidget(self.bookmark_portfolio_chart)

        self.bookmark_dynamics_table = QTableWidget(0, 12)
        self.bookmark_dynamics_table.setHorizontalHeaderLabels([
            "Статус", "Книга", "Аккаунт", "Rulate ID", "Всего", "+30д", "+пред.30д",
            "Темп/день", "Тренд", "К медиане", "Доля прироста", "Дней данных",
        ])
        self.bookmark_dynamics_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bookmark_dynamics_table.setAlternatingRowColors(True)
        self.bookmark_dynamics_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bookmark_dynamics_table.verticalHeader().setVisible(False)
        bookmark_header = self.bookmark_dynamics_table.horizontalHeader()
        bookmark_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in range(self.bookmark_dynamics_table.columnCount()):
            if col != 1:
                bookmark_header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        bookmark_splitter.addWidget(self.bookmark_dynamics_table)
        bookmark_splitter.setStretchFactor(0, 3)
        bookmark_splitter.setStretchFactor(1, 2)
        bookmark_portfolio_root.addWidget(bookmark_splitter, 1)
        self._bookmark_portfolio_tab_index = self.details_tabs.addTab(
            bookmark_portfolio_page, "Накопительные закладки"
        )

        ads_page = QWidget()
        ads_root = QVBoxLayout(ads_page)
        ads_root.setContentsMargins(0, 0, 0, 0)
        self.ads_summary = QLabel("Реклама: —")
        ads_root.addWidget(self.ads_summary)
        self.ads_table = QTableWidget(0, 7)
        self.ads_table.setHorizontalHeaderLabels(["\u041a\u043d\u0438\u0433\u0430", "\u0422\u0438\u043f \u0440\u0435\u043a\u043b\u0430\u043c\u044b", "\u0421", "\u041f\u043e", "\u0414\u043d\u0435\u0439", "\u0421\u0442\u0430\u0442\u0443\u0441", "\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a"])
        self.ads_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ads_table.setAlternatingRowColors(True)
        self.ads_table.verticalHeader().setVisible(False)
        self.ads_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 7):
            self.ads_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        ads_root.addWidget(self.ads_table, 1)
        self._ads_tab_index = self.details_tabs.addTab(ads_page, "Реклама")

        effect_page = QWidget()
        effect_root = QVBoxLayout(effect_page)
        effect_root.setContentsMargins(0, 0, 0, 0)
        self.ad_effect_summary = QLabel(
            "Эффективность рекламы: сравнение с 14 предыдущими днями без рекламы. "
            "Это оценка отклонения, а не доказательство причинности."
        )
        self.ad_effect_summary.setWordWrap(True)
        effect_root.addWidget(self.ad_effect_summary)

        effect_root.addWidget(QLabel("По книгам:"))
        self.ad_project_effect_table = QTableWidget(0, 8)
        self.ad_project_effect_table.setHorizontalHeaderLabels([
            "\u041a\u043d\u0438\u0433\u0430", "\u041a\u0430\u043c\u043f\u0430\u043d\u0438\u0439", "\u041f\u0440\u043e\u0441\u043c\u043e\u0442\u0440\u044b \u0394", "\u0417\u0430\u043a\u043b\u0430\u0434\u043a\u0438 \u0394",
            "\u041f\u043e\u043a\u0443\u043f\u043a\u0438 \u0394", "\u041f\u043e\u0434\u043f\u0438\u0441\u043a\u0438 \u0394", "\u0414\u043e\u0445\u043e\u0434 \u0394", "\u041e\u0446\u0435\u043d\u043a\u0430",
        ])
        self.ad_project_effect_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ad_project_effect_table.setAlternatingRowColors(True)
        self.ad_project_effect_table.verticalHeader().setVisible(False)
        self.ad_project_effect_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 8):
            self.ad_project_effect_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        effect_root.addWidget(self.ad_project_effect_table, 1)

        effect_root.addWidget(QLabel("По кампаниям:"))
        self.ad_campaign_effect_table = QTableWidget(0, 11)
        self.ad_campaign_effect_table.setHorizontalHeaderLabels([
            "\u041a\u043d\u0438\u0433\u0430", "\u0422\u0438\u043f \u0440\u0435\u043a\u043b\u0430\u043c\u044b", "\u041f\u0435\u0440\u0438\u043e\u0434", "\u0414\u043d\u0435\u0439", "\u041f\u0440\u043e\u0441\u043c\u043e\u0442\u0440\u044b \u0394",
            "\u0417\u0430\u043a\u043b\u0430\u0434\u043a\u0438 \u0394", "\u041f\u043e\u043a\u0443\u043f\u043a\u0438 \u0394", "\u041f\u043e\u0434\u043f\u0438\u0441\u043a\u0438 \u0394",
            "\u0414\u043e\u0445\u043e\u0434 \u0394", "\u041f\u043e\u0441\u043b\u0435: \u0437\u0430\u043a\u043b\u0430\u0434\u043a\u0438 \u0394", "\u041e\u0446\u0435\u043d\u043a\u0430",
        ])
        self.ad_campaign_effect_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ad_campaign_effect_table.setAlternatingRowColors(True)
        self.ad_campaign_effect_table.verticalHeader().setVisible(False)
        self.ad_campaign_effect_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 11):
            self.ad_campaign_effect_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        effect_root.addWidget(self.ad_campaign_effect_table, 2)
        self._effect_tab_index = self.details_tabs.addTab(effect_page, "Эффективность")
        self.details_tabs.currentChanged.connect(self._on_details_tab_changed)

        self.status_label = QLabel("Готово")
        root.addWidget(self.status_label)

