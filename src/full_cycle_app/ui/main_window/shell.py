from __future__ import annotations
import threading
from PyQt6.QtCore import QThread, QTimer, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from full_cycle_app.accounts.ui.rulate import RulateAccountsWidget
from full_cycle_app.advertising.maintenance import ChapterAdMaintenanceController
from full_cycle_app.automation.ui.window import AutoRunLogDialog
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.performance import performance_profiler
from full_cycle_app.projects.ui.deletion import ProjectDeletionWorker
from full_cycle_app.projects.ui.dialogs import ProjectCardDialog
from full_cycle_app.projects.ui.table_model import ProjectTableModel
from full_cycle_app.projects.ui.account_load import AccountProjectsLoadThread
from full_cycle_app.publishing.chapter_maintenance import RulateChapterMaintenanceController
from full_cycle_app.publishing.worker import LoginWorker
from full_cycle_app.rulate.account_books import RulateAccountBooksWorker
from full_cycle_app.rulate.account_sync import RulateAccountProjectsSyncWorker
from full_cycle_app.rulate.chapter_sync import RulateChapterSyncWorker
from full_cycle_app.rulate.bulk_collect import RulateBulkCollectWorker
from full_cycle_app.rulate.profile_browser import RulateProfileBrowserWorker
from full_cycle_app.rulate.source_discovery import RulateSourceDiscoveryWorker
from full_cycle_app.rulate.worker import RulateProjectResolveWorker
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.ui.settings import SettingsDialog
from pathlib import Path
class MainWindowShell(QMainWindow):
    def __init__(self):
        # Создаёт главный экран как минимальный реестр Rulate-проектов.
        super().__init__()
        self.setWindowTitle("Full Cycle App")
        self.resize(1060, 720)
        data_dir = Path.cwd() / "data"
        self._db_backup_manager = DatabaseBackupManager(data_dir)
        self._db_backup_thread: threading.Thread | None = None
        self._performance_sample_thread: threading.Thread | None = None
        self._performance_flush_thread: threading.Thread | None = None
        self._performance_closing = False
        self._project_store = ProjectStore(data_dir / "projects.sqlite3")
        # Automatically record bookmarks whenever a worker opens /book/<id>.
        from full_cycle_app.rulate.bookmark_monitor import register_bookmark_store
        register_bookmark_store(self._project_store)
        self._diagnostics = DiagnosticsStore(data_dir / "diagnostics.sqlite3")
        self._source_db_path = data_dir / "source_parser" / "china_projects.db"
        self.__source_controller = None
        self.__publisher_controller = None
        self._chapter_ads_controller = ChapterAdMaintenanceController(
            project_store=self._project_store,
            parent=self,
        )
        self._chapter_maintenance_controller = RulateChapterMaintenanceController(
            project_store=self._project_store,
            parent=self,
        )
        self._project_thread: QThread | None = None
        self._project_worker: RulateProjectResolveWorker | None = None
        self._project_delete_thread: QThread | None = None
        self._project_delete_worker: ProjectDeletionWorker | None = None
        self._project_delete_result: dict = {}
        self._project_delete_ids: list[int] = []
        self._project_delete_card_id = 0
        self._project_card: ProjectCardDialog | None = None
        self._active_source_project_id: int | None = None
        self._active_source_request: SourceParseRequest | None = None
        self._active_source_mode: str | None = None
        self._active_project_source_id: int | None = None
        self._active_source_entries: list[dict] = []
        self._active_source_chunk_rows = 0
        self._active_source_chunk_success = 0
        self._active_source_chunk_errors = 0
        self._active_source_chunk_chars = 0
        self._active_source_chunk_indexes: set[int] = set()
        self._gemini_runtime = None
        self._translation_controller = None
        self._ai_studio_translation_controller = None
        self._active_translation_backend = "gemini_api"
        self._active_translation_project_id: int | None = None
        self._adaptive_key_spend_state: dict | None = None
        self._active_chapter_ads_project_id: int | None = None
        self._active_bulk_ads_project_ids: list[int] = []
        self._active_chapter_maintenance_project_id: int | None = None
        self._translation_task_snapshots: dict[int, list[dict]] = {}
        self._translation_task_stages: dict[int, str] = {}
        self._translation_task_progress: dict[int, int] = {}
        self._translation_network_states: dict[int, dict] = {}
        self._pending_project_account_id = 0
        self._pending_auto_rulate_sync_project_id = 0
        self._account_login_worker: LoginWorker | None = None
        self._active_login_account_id: int | None = None
        self._profile_browser_workers: dict[int, RulateProfileBrowserWorker] = {}
        self._active_publisher_project_id: int | None = None
        self._rulate_sync_worker: RulateChapterSyncWorker | RulateBulkCollectWorker | None = None
        self._active_rulate_sync_project_id: int | None = None
        self._bulk_rulate_project_ids: set[int] = set()
        self._account_sync_worker: RulateAccountProjectsSyncWorker | None = None
        self._active_account_sync_id: int | None = None
        self._source_discovery_worker: RulateSourceDiscoveryWorker | None = None
        self._active_source_discovery_account_id: int | None = None
        self._source_toc_batch_account_id = 0
        self._source_toc_batch_queue: list[dict] = []
        self._source_toc_batch_total = 0
        self._source_toc_batch_done = 0
        self._source_toc_batch_success = 0
        self._source_toc_batch_failed = 0
        self._source_toc_batch_skipped = 0
        self._source_toc_batch_stop_requested = False
        self._source_toc_batch_thread: QThread | None = None
        self._source_toc_batch_worker: SourceCatalogBatchWorker | None = None
        self._source_monitor_thread: QThread | None = None
        self._source_monitor_worker: SourceCatalogBatchWorker | None = None
        self._source_monitor_meta: dict[int, dict] = {}
        self._source_monitor_result: dict = {}
        self._full_sync_run_id = 0
        self._full_sync_account_id = 0
        self._full_sync_options: dict = {}
        self._full_sync_stages: list[str] = []
        self._full_sync_stage_index = 0
        self._full_sync_running = False
        self._full_sync_stop_requested = False
        self._full_sync_activity_registered = False
        self._full_sync_books_worker: RulateAccountBooksWorker | None = None
        self._full_sync_stats_thread: QThread | None = None
        self._full_sync_stats_worker = None
        # One SQLite reader at a time; newer account clicks supersede older results.
        self._account_projects_generation = 0
        self._account_projects_thread: AccountProjectsLoadThread | None = None
        self._account_projects_pending = False
        self._account_projects_loaded_id = -2
        self._account_projects_all_rows: list[dict] = []
        self._account_projects_view_state: dict[int, tuple[int, int]] = {}
        self._account_projects_timer = QTimer(self)
        self._account_projects_timer.setSingleShot(True)
        self._account_projects_timer.setInterval(85)
        self._account_projects_timer.timeout.connect(self._start_account_projects_load)
        self._dirty_project_ids: set[int] = set()
        self._source_refresh_timer = QTimer(self)
        self._source_refresh_timer.setSingleShot(True)
        self._source_refresh_timer.setInterval(180)
        self._source_refresh_timer.timeout.connect(self._flush_project_row_refreshes)
        self._source_monitor_timer = QTimer(self)
        self._source_monitor_timer.setInterval(60_000)
        self._source_monitor_timer.timeout.connect(self._source_monitor_tick)
        self._source_monitor_timer.start()
        QTimer.singleShot(15_000, self._source_monitor_tick)
        self._db_backup_timer = QTimer(self)
        self._db_backup_timer.setInterval(30 * 60 * 1000)
        self._db_backup_timer.timeout.connect(self._start_periodic_db_backup)
        self._db_backup_timer.start()
        self._performance_sample_timer = QTimer(self)
        self._performance_sample_timer.setInterval(5_000)
        self._performance_sample_timer.timeout.connect(self._sample_performance_system_metrics)
        self._performance_sample_timer.start()
        self._performance_flush_timer = QTimer(self)
        self._performance_flush_timer.setInterval(15_000)
        self._performance_flush_timer.timeout.connect(self._flush_performance_metrics)
        self._performance_flush_timer.start()
        QTimer.singleShot(500, self._sample_performance_system_metrics)
        self._auto_run_id = 0
        self._auto_plan: list[dict] = []
        self._auto_existing_map_cache: dict[tuple[int, int, int, int], dict[int, int]] = {}
        self._auto_options: dict = {}
        self._auto_project_pos = 0
        self._auto_running = False
        self._auto_resume_translation = False
        self._automation_log_dialog: AutoRunLogDialog | None = None
        self._statistics_window = None
        self._bookmark_statistics_window = None
        self._ad_effectiveness_window = None
        self._boosty_window = None
        self._books_tab = None
        self._build_ui()
        self._connect_chapter_ads_controller()
        self._connect_chapter_maintenance_controller()
        self._reload_accounts()
        self._request_account_projects_load(self.accounts_widget.selected_account_id())
        QTimer.singleShot(0, lambda: self._on_top_level_tab_changed(self._books_tab_index))
        QTimer.singleShot(700, self._offer_automation_resume)
        QTimer.singleShot(1500, self._offer_account_full_sync_resume)
    @property
    def _source_controller(self):
        # Лениво создаёт SourceParserController при первом source-действии вместо старта вместе с главным окном.
        if self.__source_controller is None:
            from full_cycle_app.sources.parsers.controller import SourceParserController
            controller = SourceParserController(
                db_path=self._source_db_path,
                diagnostics=self._diagnostics,
                parent=self,
            )
            self.__source_controller = controller
            self._connect_source_controller(controller)
        return self.__source_controller
    def _source_is_running(self) -> bool:
        # Проверяет foreground source и фоновый TOC-monitor без побочного создания ленивого controller.
        controller_busy = bool(self.__source_controller is not None and self.__source_controller.is_running())
        monitor_thread = getattr(self, "_source_monitor_thread", None)
        monitor_busy = bool(monitor_thread is not None and monitor_thread.isRunning())
        return controller_busy or monitor_busy
    @property
    def _publisher_controller(self):
        # Лениво создаёт PublisherController только при первой проверке/операции публикации.
        if self.__publisher_controller is None:
            from full_cycle_app.publishing.controller import PublisherController
            controller = PublisherController(
                project_store=self._project_store,
                diagnostics=self._diagnostics,
                parent=self,
            )
            self.__publisher_controller = controller
            self._connect_publisher_controller(controller)
        return self.__publisher_controller
    def _publisher_is_running(self) -> bool:
        # Проверяет publish busy-state без побочного создания ленивого controller.
        return bool(self.__publisher_controller is not None and self.__publisher_controller.is_running())
    def _shutdown_source_controller(self) -> None:
        # Shuts down the lazy source controller without creating it during application close.
        controller = self.__source_controller
        if controller is not None:
            controller.shutdown()
    def _shutdown_publisher_controller(self) -> None:
        # Shuts down the lazy publisher controller without triggering lazy construction.
        controller = self.__publisher_controller
        if controller is not None:
            controller.shutdown()
    def _build_ui(self) -> None:
        # Строит uploader-style hierarchy: аккаунт слева является контейнером проектов справа.
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        self.main_tabs = QTabWidget()
        root.addWidget(self.main_tabs, 1)
        self._books_placeholder = QWidget()
        self._books_tab_index = self.main_tabs.addTab(self._books_placeholder, "Книги")
        accounts_tab = QWidget()
        accounts_root = QVBoxLayout(accounts_tab)
        accounts_root.setContentsMargins(4, 4, 4, 4)
        accounts_root.setSpacing(8)
        self.main_tabs.addTab(accounts_tab, "Аккаунты + проекты")
        # Second top-level tab reuses the account registry and Chrome profiles of
        # the Rulate tab. Construct lazily to keep application startup fast.
        self._erolate_tab = None
        self._erolate_placeholder = QWidget()
        self._erolate_tab_index = self.main_tabs.addTab(self._erolate_placeholder, "Erolate")
        self._network_tab = None
        self._network_placeholder = QWidget()
        self._network_tab_index = self.main_tabs.addTab(self._network_placeholder, "Сеть переводов")
        self.main_tabs.currentChanged.connect(self._on_top_level_tab_changed)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        accounts_root.addWidget(splitter, 1)
        self.accounts_widget = RulateAccountsWidget(self)
        self.accounts_widget.add_requested.connect(self._add_rulate_account)
        self.accounts_widget.authorize_requested.connect(self._authorize_rulate_account)
        self.accounts_widget.books_requested.connect(self._import_rulate_account_books)
        self.accounts_widget.sync_requested.connect(self._sync_rulate_account_projects)
        self.accounts_widget.source_discovery_requested.connect(self._scan_rulate_account_sources)
        self.accounts_widget.source_discovery_stop_requested.connect(self._stop_rulate_source_discovery)
        self.accounts_widget.source_toc_requested.connect(self._scan_rulate_account_source_tocs)
        self.accounts_widget.source_toc_stop_requested.connect(self._stop_rulate_account_source_tocs)
        self.accounts_widget.full_sync_requested.connect(self._open_account_full_sync)
        self.accounts_widget.full_sync_stop_requested.connect(self._stop_account_full_sync)
        self.accounts_widget.delete_requested.connect(self._delete_rulate_account)
        self.accounts_widget.account_selected.connect(self._on_account_selected)
        self.accounts_widget.setMinimumWidth(260)
        self.accounts_widget.setMaximumWidth(420)
        splitter.addWidget(self.accounts_widget)
        projects_panel = QWidget()
        projects_root = QVBoxLayout(projects_panel)
        projects_root.setContentsMargins(4, 4, 4, 4)
        projects_root.setSpacing(8)
        projects_toolbar = QHBoxLayout()
        self.projects_context_label = QLabel("Выберите аккаунт")
        context_font = self.projects_context_label.font()
        context_font.setBold(True)
        self.projects_context_label.setFont(context_font)
        projects_toolbar.addWidget(self.projects_context_label)
        projects_toolbar.addWidget(QLabel("Показывать:"))
        # Видимые multi-select фильтры удобнее одиночного combo: можно, например,
        # оставить одновременно активные + завершённые и скрыть только архив.
        self.project_filter_active = QCheckBox("Активные")
        self.project_filter_completed = QCheckBox("Завершённые")
        self.project_filter_archive = QCheckBox("Архив")
        self.project_lifecycle_filter = self.project_filter_active  # compatibility alias for old UI/tests
        for checkbox in (self.project_filter_active, self.project_filter_completed, self.project_filter_archive):
            checkbox.setChecked(True)
        if ui_preferences.has("main.projects.filter.active"):
            self.project_filter_active.setChecked(ui_preferences.get_bool("main.projects.filter.active", True))
        if ui_preferences.has("main.projects.filter.completed"):
            self.project_filter_completed.setChecked(ui_preferences.get_bool("main.projects.filter.completed", True))
        if ui_preferences.has("main.projects.filter.archive"):
            self.project_filter_archive.setChecked(ui_preferences.get_bool("main.projects.filter.archive", True))
        for checkbox in (self.project_filter_active, self.project_filter_completed, self.project_filter_archive):
            checkbox.stateChanged.connect(self._on_project_filter_changed)
            projects_toolbar.addWidget(checkbox)
        projects_toolbar.addStretch(1)
        self.claim_legacy_project_button = QPushButton("⚠ Привязать старый проект…")
        self.claim_legacy_project_button.setToolTip("Одноразовая миграция проекта, созданного до account hierarchy")
        self.claim_legacy_project_button.clicked.connect(self._claim_legacy_project)
        self.claim_legacy_project_button.setVisible(False)
        projects_toolbar.addWidget(self.claim_legacy_project_button)
        self.auto_mode_button = QPushButton("🤖 Авторежим")
        self.auto_mode_button.setToolTip("Последовательно: Rulate sync → Source → глоссарий → перевод → выкладка")
        self.auto_mode_button.clicked.connect(self._open_auto_mode)
        projects_toolbar.addWidget(self.auto_mode_button)
        self.auto_log_button = QPushButton("📜 Автолог")
        self.auto_log_button.setToolTip("История и текущие этапы автоматических запусков")
        self.auto_log_button.clicked.connect(self._open_automation_logs)
        projects_toolbar.addWidget(self.auto_log_button)
        self.statistics_button = QPushButton("📊 Статистика")
        self.statistics_button.setToolTip("Открыть общую статистику; закладки и эффективность доступны уже внутри неё")
        self.statistics_button.clicked.connect(self._open_statistics_window)
        projects_toolbar.addWidget(self.statistics_button)
        self.boosty_button = QPushButton("Boosty")
        self.boosty_button.setToolTip("Менеджер Boosty: книги, посты, ссылки, график, пропущенные главы и планировщик")
        self.boosty_button.clicked.connect(self._open_boosty_planner)
        projects_toolbar.addWidget(self.boosty_button)
        self.settings_button = QPushButton("⚙")
        self.settings_button.setFixedWidth(38)
        self.settings_button.setToolTip("Настройки: профиль, бэкапы, профили парсера, API, источники и импорт данных")
        self.settings_button.clicked.connect(self._open_settings)
        projects_toolbar.addWidget(self.settings_button)
        self.delete_selected_projects_button = QPushButton("🗑 Удалить")
        self.delete_selected_projects_button.setToolTip(
            "Удалить выделенные мышью проекты из локальной базы. "
            "Ctrl+клик добавляет/убирает строку, Shift+клик выделяет диапазон."
        )
        self.delete_selected_projects_button.clicked.connect(self._delete_selected_projects)
        self.delete_selected_projects_button.setEnabled(False)
        projects_toolbar.addWidget(self.delete_selected_projects_button)
        self.add_project_button = QPushButton("➕ Добавить проект")
        self.add_project_button.clicked.connect(self._add_project)
        self.add_project_button.setEnabled(False)
        projects_toolbar.addWidget(self.add_project_button)
        projects_root.addLayout(projects_toolbar)
        # The table already supports Ctrl/Shift multi-selection.  Keep the
        # batch actions in their own row so the crowded global toolbar fits.
        bulk_toolbar = QHBoxLayout()
        bulk_toolbar.addWidget(QLabel("Выделенные книги:"))
        self.bulk_rulate_chapters_button = QPushButton("Собрать главы")
        self.bulk_rulate_chapters_button.setToolTip(
            "Обновить Rulate-оглавление выбранных книг и скачать только отсутствующие тексты"
        )
        self.bulk_rulate_chapters_button.setEnabled(False)
        self.bulk_rulate_chapters_button.clicked.connect(lambda: self._start_rulate_bulk_collect("chapters"))
        bulk_toolbar.addWidget(self.bulk_rulate_chapters_button)
        self.bulk_rulate_metadata_button = QPushButton("Собрать жанры и теги")
        self.bulk_rulate_metadata_button.setToolTip(
            "Получить жанры и теги выбранных книг, не изменяя оглавления или тексты"
        )
        self.bulk_rulate_metadata_button.setEnabled(False)
        self.bulk_rulate_metadata_button.clicked.connect(lambda: self._start_rulate_bulk_collect("metadata"))
        bulk_toolbar.addWidget(self.bulk_rulate_metadata_button)
        self.bulk_rulate_stop_button = QPushButton("Остановить сбор")
        self.bulk_rulate_stop_button.clicked.connect(self._stop_rulate_bulk_collect)
        self.bulk_rulate_stop_button.setEnabled(False)
        bulk_toolbar.addWidget(self.bulk_rulate_stop_button)
        self.bulk_ads_button = QPushButton("Реклама")
        self.bulk_ads_button.setToolTip(
            "Выделите книги, в которых нужно разместить рекламу. "
            "В следующем окне выберите книги для рекламного блока и первую/последнюю главу."
        )
        self.bulk_ads_button.setEnabled(False)
        self.bulk_ads_button.clicked.connect(self._open_selected_projects_ads)
        bulk_toolbar.addWidget(self.bulk_ads_button)
        self.bulk_ads_stop_button = QPushButton("Стоп рекламы")
        self.bulk_ads_stop_button.setEnabled(False)
        self.bulk_ads_stop_button.clicked.connect(self._stop_selected_projects_ads)
        bulk_toolbar.addWidget(self.bulk_ads_stop_button)
        bulk_toolbar.addStretch(1)
        self.export_account_metadata_button = QPushButton("Экспорт метаданных")
        self.export_account_metadata_button.setToolTip(
            "Сохранить все книги выбранного Rulate-аккаунта в JSON: "
            "названия, ссылки, источники и оглавления без текстов и обложек. "
            "Фильтры и выделение книг на экспорт не влияют."
        )
        self.export_account_metadata_button.setEnabled(False)
        self.export_account_metadata_button.clicked.connect(self._export_account_metadata)
        bulk_toolbar.addWidget(self.export_account_metadata_button)
        projects_root.addLayout(bulk_toolbar)
        self.projects_table = QTableView()
        self._projects_model = ProjectTableModel(self.projects_table)
        self.projects_table.setModel(self._projects_model)
        self.projects_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.projects_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.projects_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.projects_table.setAlternatingRowColors(True)
        self.projects_table.verticalHeader().setVisible(False)
        self.projects_table.doubleClicked.connect(self._on_project_double_clicked)
        self.projects_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.projects_table.customContextMenuRequested.connect(self._show_project_context_menu)
        self.projects_table.selectionModel().selectionChanged.connect(lambda *_args: self._update_project_actions())
        self.projects_table.setSortingEnabled(True)
        header = self.projects_table.horizontalHeader()
        # ResizeToContents must not scan hundreds of project rows on every model reset.
        header.setResizeContentsPrecision(32)
        header.setSectionResizeMode(self.COL_ID, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_TITLE, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_COVER, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_CHAPTERS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_RULATE_ID, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_SOURCE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_TRANSLATED, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_BUFFER, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_READINESS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_BOOKMARKS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSortIndicatorClearable(True)
        header.setSortIndicator(self.COL_RULATE_ID, Qt.SortOrder.DescendingOrder)
        self._projects_model.sort(self.COL_RULATE_ID, Qt.SortOrder.DescendingOrder)
        projects_root.addWidget(self.projects_table, 1)
        splitter.addWidget(projects_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 7)
        bottom = QHBoxLayout()
        self.status = QLabel("Готово")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedWidth(220)
        self.progress.setVisible(False)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.progress)
        root.addLayout(bottom)
        self.setCentralWidget(central)
    def _on_top_level_tab_changed(self, index: int) -> None:
        if index == self._books_tab_index:
            if self._books_tab is None:
                from full_cycle_app.books.ui import BookPortfolioTab
                self._books_tab = BookPortfolioTab(
                    Path.cwd() / "data", open_project=self._open_project_card,
                    project_store=self._project_store,
                    account_change_blocker=self._project_delete_block_reason,
                    sync_rulate=self._sync_rulate_toc,
                    parent=self.main_tabs,
                )
                self.main_tabs.blockSignals(True)
                try:
                    self.main_tabs.removeTab(index)
                    self.main_tabs.insertTab(index, self._books_tab, "Книги")
                    self.main_tabs.setCurrentIndex(index)
                finally:
                    self.main_tabs.blockSignals(False)
            else:
                self._books_tab.refresh()
            return
        if index == self._network_tab_index:
            if self._network_tab is None:
                from full_cycle_app.linked_network.ui import ConnectedNetworkTab
                self._network_tab = ConnectedNetworkTab(self._project_store, parent=self.main_tabs)
                self.main_tabs.blockSignals(True)
                try:
                    self.main_tabs.removeTab(index)
                    self.main_tabs.insertTab(index, self._network_tab, "Сеть переводов")
                    self.main_tabs.setCurrentIndex(index)
                finally:
                    self.main_tabs.blockSignals(False)
            elif not self._network_tab._busy():
                self._network_tab.refresh_scopes()
            return
        if index != self._erolate_tab_index:
            return
        if self._erolate_tab is None:
            from full_cycle_app.erolate.ui import ErolateTab
            self._erolate_tab = ErolateTab(self._project_store, parent=self.main_tabs)
            self.main_tabs.blockSignals(True)
            try:
                self.main_tabs.removeTab(index)
                self.main_tabs.insertTab(index, self._erolate_tab, "Erolate")
                self.main_tabs.setCurrentIndex(index)
            finally:
                self.main_tabs.blockSignals(False)
        else:
            # Re-read common Rulate accounts when revisiting the tab.
            if not self._erolate_tab._busy():
                self._erolate_tab.refresh_links()

    def _open_settings(self, initial_tab: int = SettingsDialog.TAB_PROFILE) -> None:
        # Открывает единые настройки на shared Gemini SettingsManager, чтобы API-key pool был тем же, что у переводчика.
        def provide_settings_manager():
            self._ensure_translation_controller()
            assert self._gemini_runtime is not None
            self._gemini_runtime.ensure_settings_started()
            self._report_legacy_gemini_key_import()
            assert self._gemini_runtime.settings_manager is not None
            return self._gemini_runtime.settings_manager
        dialog = SettingsDialog(
            profiler=performance_profiler,
            backup_manager=self._db_backup_manager,
            settings_manager=None,
            settings_manager_provider=provide_settings_manager,
            initial_tab=initial_tab,
            parent=self,
        )
        dialog.exec()
    def _open_parser_profiles(self) -> None:
        # Совместимый вход для старых вызовов открывает вкладку профилей парсера.
        self._open_settings(SettingsDialog.TAB_PARSER_PROFILES)
    def _open_statistics_window(self) -> None:
        # Лениво импортирует тяжёлое окно статистики только при первом открытии пользователем.
        from full_cycle_app.statistics.ui.windows import StatisticsWindow
        if self._statistics_window is None:
            self._statistics_window = StatisticsWindow(
                project_store=self._project_store,
                log_fn=self._append_log,
                open_bookmarks_fn=self._open_bookmark_statistics_window,
                open_effectiveness_fn=self._open_ad_effectiveness_window,
                parent=self,
            )
            first_open = True
        else:
            first_open = False
        with activity_registry.track("statistics"):
            self._statistics_window.refresh_accounts(self.accounts_widget.selected_account_id())
        self._statistics_window.show()
        if first_open:
            self._statistics_window.showMaximized()
        self._statistics_window.raise_()
        self._statistics_window.activateWindow()
    def _open_ad_effectiveness_window(self, account_id: int | None = None) -> None:
        # Лениво импортирует окно эффективности рекламы только при первом открытии.
        from full_cycle_app.statistics.ui.windows import AdEffectivenessWindow
        if self._ad_effectiveness_window is None:
            self._ad_effectiveness_window = AdEffectivenessWindow(
                project_store=self._project_store,
                log_fn=self._append_log,
                parent=self,
            )
            first_open = True
        else:
            first_open = False
        preferred_account_id = int(account_id or 0) or self.accounts_widget.selected_account_id()
        with activity_registry.track("statistics"):
            self._ad_effectiveness_window.refresh_accounts(preferred_account_id)
        self._ad_effectiveness_window.show()
        if first_open:
            self._ad_effectiveness_window.showMaximized()
        self._ad_effectiveness_window.raise_()
        self._ad_effectiveness_window.activateWindow()
    def _open_bookmark_statistics_window(self) -> None:
        # Лениво импортирует окно портфеля закладок только при первом открытии.
        from full_cycle_app.statistics.ui.windows import BookmarkPortfolioWindow
        # Накопительная аналитика вынесена отдельно: ей нужен почти весь экран по вертикали.
        if self._bookmark_statistics_window is None:
            self._bookmark_statistics_window = BookmarkPortfolioWindow(
                project_store=self._project_store,
                log_fn=self._append_log,
                parent=self,
            )
            first_open = True
        else:
            first_open = False
        self._bookmark_statistics_window.show()
        if first_open:
            self._bookmark_statistics_window.showMaximized()
        self._bookmark_statistics_window.raise_()
        self._bookmark_statistics_window.activateWindow()
        with activity_registry.track("statistics"):
            self._bookmark_statistics_window.reload()
    def _connect_source_controller(self, controller) -> None:
        # Подключает один лениво созданный source-controller к карточке активного проекта.
        controller.log.connect(self._append_log)
        controller.progress.connect(self._on_source_progress)
        controller.busy.connect(self._set_source_busy)
        controller.finished.connect(self._on_source_finished)
        controller.failed.connect(self._on_source_failed)
        controller.parse_chunk_finished.connect(self._on_text_parse_chunk_finished)
        controller.parse_finished.connect(self._on_text_parse_finished)
        controller.parse_failed.connect(self._on_text_parse_failed)
    def _connect_publisher_controller(self, controller) -> None:
        # Подключает один лениво созданный publisher controller к progress и project diagnostics.
        controller.log.connect(self._on_publisher_log)
        controller.progress.connect(self._on_publisher_progress)
        controller.busy.connect(self._on_publisher_busy)
        controller.finished.connect(self._on_publisher_finished)
        controller.chapter_published.connect(self._on_publisher_chapter_published)
        controller.failed.connect(self._on_publisher_failed)
    def _connect_chapter_ads_controller(self) -> None:
        # Отдельный browser-run для существующих рекламных fragment-ов не смешивается с publisher lifecycle.
        self._chapter_ads_controller.log.connect(self._on_chapter_ads_log)
        self._chapter_ads_controller.progress.connect(self._on_chapter_ads_progress)
        self._chapter_ads_controller.busy.connect(self._on_chapter_ads_busy)
        self._chapter_ads_controller.finished.connect(self._on_chapter_ads_finished)
        self._chapter_ads_controller.failed.connect(self._on_chapter_ads_failed)
    def _connect_chapter_maintenance_controller(self) -> None:
        # Ручная перевыкладка/удаление всегда выполняется ровно для одной главы
        # через Chrome-профиль аккаунта-владельца проекта.
        self._chapter_maintenance_controller.log.connect(self._on_chapter_maintenance_log)
        self._chapter_maintenance_controller.progress.connect(self._on_chapter_maintenance_progress)
        self._chapter_maintenance_controller.busy.connect(self._on_chapter_maintenance_busy)
        self._chapter_maintenance_controller.finished.connect(self._on_chapter_maintenance_finished)
        self._chapter_maintenance_controller.failed.connect(self._on_chapter_maintenance_failed)
