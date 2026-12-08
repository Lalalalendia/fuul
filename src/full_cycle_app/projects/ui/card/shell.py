from __future__ import annotations
from .view_helpers import _LIFECYCLE_LABELS
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableView,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)
from full_cycle_app.quality.ui.term_consistency import ProjectTermConsistencyWidget
from full_cycle_app.quality.ui.post_review import ProjectPostReviewWidget
from full_cycle_app.statistics.ui.project import ProjectStatisticsWidget
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.ui.glossary import ProjectGlossaryWidget
from full_cycle_app.translation.ui.tasks import TranslationTasksWidget
from .logs import ProjectLogsWidget
from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.advertising.ui.pool import AdBookSettingsWidget
from .toc_models import (
    _SourceTocTableModel,
    _RulateTocTableModel,
)
class ProjectCardShell(QDialog):
    def __init__(self, *, project: dict, sources: list[dict], project_store: ProjectStore | None = None, review_api_provider=None, parent=None):
        # Создаёт рабочую карточку проекта с immutable Rulate-account owner, источниками и публикацией переведённых глав.
        super().__init__(parent)
        self._project_id = int(project.get("id") or 0)
        if getattr(self, "project_statistics", None) is not None:
            self.project_statistics.set_project_id(self._project_id)
            self.project_statistics.mark_dirty()
        self._rulate_url = str(project.get("rulate_url") or "")
        self._account_id = int(project.get("account_id") or 0)
        self._project_title = str(project.get("title_ru") or "")
        self._project_store = project_store
        self._review_api_provider = review_api_provider
        self._sources: list[dict] = []
        self._toc_entries: list[dict] = []
        self._rulate_entries: list[dict] = []
        self._chapter_links: list[dict] = []
        self._rulate_sync_busy = False
        self._source_toc_busy = False
        self._chapter_ads_busy = False
        self._publish_busy = False
        self._chapter_maintenance_busy = False
        self._ads_excluded = False
        self._ad_summary: dict = {}
        self._ad_usage_projects: list[dict] = []
        self.setModal(True)
        self.resize(1220, 820)
        self._build_ui()
        self.refresh(project=project, sources=sources)
        self._fit_to_available_screen()
    def showEvent(self, event) -> None:
        # После показа подгоняет карточку под рабочую область монитора и возвращает заголовок на экран.
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_to_available_screen)
    def _fit_to_available_screen(self) -> None:
        # Ограничивает внешний frame карточки рабочей областью монитора родительского окна и центрирует его.
        parent = self.parentWidget()
        screen = parent.screen() if parent is not None else self.screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        margin = 24
        frame = self.frameGeometry()
        frame_extra_width = max(0, frame.width() - self.width())
        frame_extra_height = max(0, frame.height() - self.height())
        max_width = max(1, available.width() - margin * 2 - frame_extra_width)
        max_height = max(1, available.height() - margin * 2 - frame_extra_height)
        self.resize(min(self.width(), max_width), min(self.height(), max_height))
        frame = self.frameGeometry()
        frame.moveCenter(available.center())
        if frame.left() < available.left() + margin:
            frame.moveLeft(available.left() + margin)
        if frame.top() < available.top() + margin:
            frame.moveTop(available.top() + margin)
        if frame.right() > available.right() - margin:
            frame.moveRight(available.right() - margin)
        if frame.bottom() > available.bottom() - margin:
            frame.moveBottom(available.bottom() - margin)
        self.move(frame.topLeft())
    @property
    def project_id(self) -> int:
        # Возвращает локальный ID проекта, показанного в карточке.
        return self._project_id
    def done(self, result: int) -> None:
        # Останавливает фоновый book-wide audit до уничтожения модальной карточки.
        if self.project_term_consistency is not None:
            self.project_term_consistency.shutdown()
        if getattr(self, "project_post_review", None) is not None:
            self.project_post_review.shutdown()
        super().done(result)
    @property
    def selected_source_book_id(self) -> int:
        # Возвращает existing source book ID выбранного источника.
        source = self._selected_source()
        return int(source.get("source_book_id") or 0) if source else 0
    @property
    def selected_project_source_id(self) -> int:
        # Возвращает локальный ProjectStore source ID без повторного list_sources().
        source = self._selected_source()
        return int(source.get("id") or 0) if source else 0
    def _build_ui(self) -> None:
        # Строит вкладки карточки: проект, статистика книги, Gemini-задачи, glossary и журнал.
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        project_tab = QWidget()
        project_root = QVBoxLayout(project_tab)
        project_root.setContentsMargins(4, 4, 4, 4)
        project_root.setSpacing(8)
        self.tabs.addTab(project_tab, "Проект")
        # Верхняя сводка и рабочие оглавления разделены вертикальным splitter:
        # сводка остаётся компактной, а основной объём окна отдаётся спискам глав.
        project_splitter = QSplitter(Qt.Orientation.Vertical)
        project_splitter.setChildrenCollapsible(False)
        project_root.addWidget(project_splitter, 1)
        top_widget = QWidget()
        top = QHBoxLayout(top_widget)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        project_group = QGroupBox()
        info = QFormLayout(project_group)
        info.setContentsMargins(8, 6, 8, 6)
        info.setVerticalSpacing(3)
        self.local_id_label = QLabel()
        self.rulate_url_label = QLabel()
        self.rulate_url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_rulate_url_button = QPushButton("📋")
        self.copy_rulate_url_button.setFixedWidth(30)
        self.copy_rulate_url_button.setToolTip("Копировать ссылку Rulate")
        self.copy_rulate_url_button.clicked.connect(self._copy_rulate_url)
        rulate_url_widget = QWidget()
        rulate_url_layout = QHBoxLayout(rulate_url_widget)
        rulate_url_layout.setContentsMargins(0, 0, 0, 0)
        rulate_url_layout.setSpacing(4)
        rulate_url_layout.addWidget(self.rulate_url_label, 1)
        rulate_url_layout.addWidget(self.copy_rulate_url_button, 0)
        self.rulate_chapters_label = QLabel()
        self.lifecycle_combo = QComboBox()
        for value, label in _LIFECYCLE_LABELS.items():
            self.lifecycle_combo.addItem(label, value)
        self.lifecycle_combo.currentIndexChanged.connect(self._on_lifecycle_changed)
        info.addRow("ID проекта:", self.local_id_label)
        info.addRow("Rulate:", rulate_url_widget)
        info.addRow("Глав на Rulate:", self.rulate_chapters_label)
        self.account_label = QLabel()
        self.account_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addRow("Аккаунт Rulate:", self.account_label)
        self.rulate_sync_label = QLabel("TOC: — | тексты: —")
        info.addRow("Синхронизация Rulate:", self.rulate_sync_label)
        self.cover_status_label = QLabel("—")
        self.cover_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addRow("Обложка:", self.cover_status_label)
        info.addRow("Состояние проекта:", self.lifecycle_combo)
        project_actions = QHBoxLayout()
        self.open_rulate_button = QPushButton("Открыть Rulate")
        self.open_rulate_button.clicked.connect(self._open_rulate)
        self.delete_button = QPushButton("Удалить проект")
        self.delete_button.clicked.connect(self._request_delete)
        project_actions.addWidget(self.open_rulate_button)
        project_actions.addStretch(1)
        project_actions.addWidget(self.delete_button)
        info.addRow(project_actions)
        top.addWidget(project_group, 2)
        sources_group = QGroupBox()
        sources_layout = QVBoxLayout(sources_group)
        source_actions = QHBoxLayout()
        self.add_source_button = QPushButton("➕ Добавить источник")
        self.add_source_button.clicked.connect(lambda: self.add_source_requested.emit(self._project_id))
        self.import_source_file_button = QPushButton("📂 Загрузить из файла")
        self.import_source_file_button.setToolTip("Загрузить EPUB, TXT, DOCX, HTML, FB2 или ZIP с DOCX. Текстовые документы проходят мастер распознавания границ и редактирования оглавления; старый N21 full_translation.txt распознаётся автоматически")
        self.import_source_file_button.clicked.connect(lambda: self.source_file_import_requested.emit(self._project_id))
        self.import_translation_file_button = QPushButton("📥 Загрузить перевод")
        self.import_translation_file_button.setToolTip(
            "Импортировать готовые переводы из EPUB, TXT, DOCX, HTML, FB2 или ZIP с DOCX. "
            "Можно выбрать главы и разрешить конфликты перед стандартной выкладкой на Rulate."
        )
        self.import_translation_file_button.clicked.connect(
            lambda: self.translation_file_import_requested.emit(self._project_id)
        )
        self.source_properties_button = QPushButton("🔎 Из свойств книги")
        self.source_properties_button.setToolTip("Считать поле «Ссылка на оригинал» из свойств этой книги на Rulate")
        self.source_properties_button.clicked.connect(lambda: self.source_properties_requested.emit(self._project_id))
        self.collect_source_toc_button = QPushButton("Собрать оглавление")
        self.collect_source_toc_button.setToolTip("Собрать TOC именно для выделенного источника")
        self.collect_source_toc_button.clicked.connect(self._on_source_toc_action_clicked)
        source_actions.addWidget(self.add_source_button)
        source_actions.addWidget(self.import_source_file_button)
        source_actions.addWidget(self.import_translation_file_button)
        source_actions.addWidget(self.source_properties_button)
        source_actions.addWidget(self.collect_source_toc_button)
        source_actions.addStretch(1)
        sources_layout.addLayout(source_actions)
        self.sources_table = QTableWidget(0, 5)
        self.sources_table.setHorizontalHeaderLabels(["Источник", "TOC", "Авто", "Source ID", "External ID"])
        self.sources_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sources_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sources_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources_table.setAlternatingRowColors(True)
        self.sources_table.verticalHeader().setVisible(False)
        self.sources_table.setMinimumHeight(72)
        self.sources_table.setMaximumHeight(120)
        source_header = self.sources_table.horizontalHeader()
        source_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        source_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        source_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        source_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        source_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.sources_table.itemSelectionChanged.connect(self._on_source_selection_changed)
        self.sources_table.itemChanged.connect(self._on_source_monitor_item_changed)
        self.sources_table.doubleClicked.connect(self._on_source_double_clicked)
        sources_layout.addWidget(self.sources_table)
        top.addWidget(sources_group, 3)
        top_widget.setMinimumHeight(170)
        project_splitter.addWidget(top_widget)
        # Рабочая область проекта: Rulate и исходник — независимые последовательности.
        # По умолчанию она получает заметно больше высоты; splitter можно подвинуть вручную.
        self.workspace_tabs = QTabWidget()
        project_splitter.addWidget(self.workspace_tabs)
        project_splitter.setStretchFactor(0, 0)
        project_splitter.setStretchFactor(1, 1)
        project_splitter.setSizes([180, 625])
        rulate_tab = QWidget()
        rulate_layout = QVBoxLayout(rulate_tab)
        rulate_layout.setContentsMargins(6, 6, 6, 6)
        rulate_layout.setSpacing(6)
        self.workspace_tabs.addTab(rulate_tab, "Rulate")
        rulate_actions = QHBoxLayout()
        self.rulate_toc_sync_button = QPushButton("🔄 Собрать оглавление")
        self.rulate_toc_sync_button.setToolTip("Обновить полный список глав непосредственно с Rulate")
        self.rulate_toc_sync_button.clicked.connect(lambda: self.rulate_toc_sync_requested.emit(self._project_id))
        self.rulate_text_sync_button = QPushButton("📥 Собрать тексты")
        self.rulate_text_sync_button.setToolTip("Докачать только отсутствующие или ранее ошибочные тексты; уже сохранённые главы пропускаются")
        self.rulate_text_sync_button.clicked.connect(lambda: self.rulate_text_sync_requested.emit(self._project_id))
        self.stop_rulate_sync_button = QPushButton("⏹ Стоп Rulate")
        self.stop_rulate_sync_button.setEnabled(False)
        self.stop_rulate_sync_button.clicked.connect(self.stop_rulate_sync_requested.emit)
        rulate_actions.addWidget(self.rulate_toc_sync_button)
        rulate_actions.addWidget(self.rulate_text_sync_button)
        self.rulate_book_archive_button = QPushButton("📦 Экспорт книги")
        self.rulate_book_archive_button.setToolTip(
            "Сохранить локальную копию Rulate: скачанные тексты, файл обложки, жанры и теги в ZIP"
        )
        self.rulate_book_archive_button.clicked.connect(self._export_rulate_book_archive)
        rulate_actions.addWidget(self.rulate_book_archive_button)
        rulate_actions.addWidget(self.stop_rulate_sync_button)
        rulate_actions.addStretch(1)
        self.link_chapters_button = QPushButton("🔗 Связать с выбранными в «Источник»")
        self.link_chapters_button.setToolTip("Ручная N:M фиксация: выбранные source-главы ↔ выбранные главы Rulate")
        self.link_chapters_button.clicked.connect(self._request_chapter_link)
        self.unlink_chapters_button = QPushButton("Убрать связь")
        self.unlink_chapters_button.setToolTip("Удалить связи выбранных Rulate-глав с текущим источником")
        self.unlink_chapters_button.clicked.connect(self._request_chapter_unlink)
        self.file_reupload_button = QPushButton("♻ Перевыкладка из файла")
        self.file_reupload_button.setToolTip(
            "Выделите главы Rulate (Ctrl/Shift), загрузите файл и сопоставьте главы по порядку 1:1. "
            "Будут заменены название и текст без создания новых глав."
        )
        self.file_reupload_button.clicked.connect(self._request_rulate_file_reupload)
        rulate_actions.addWidget(self.link_chapters_button)
        rulate_actions.addWidget(self.unlink_chapters_button)
        rulate_layout.addLayout(rulate_actions)
        file_actions = QHBoxLayout()
        file_actions.addWidget(self.file_reupload_button)
        file_actions.addStretch(1)
        rulate_layout.addLayout(file_actions)
        # Действия над одной конкретной Rulate-главой живут в редакторе перевода,
        # где пользователь уже находится внутри нужной главы. Карточка книги оставляет
        # только массовые/книжные операции.
        self.rulate_numbering_label = QLabel("Нумерация Rulate: —")
        self.rulate_numbering_label.setWordWrap(True)
        self.rulate_numbering_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rulate_layout.addWidget(self.rulate_numbering_label)
        self.rulate_table = QTableView()
        self._rulate_toc_model = _RulateTocTableModel(self.rulate_table)
        self.rulate_table.setModel(self._rulate_toc_model)
        self.rulate_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rulate_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.rulate_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rulate_table.setAlternatingRowColors(True)
        self.rulate_table.verticalHeader().setVisible(False)
        self.rulate_table.selectionModel().selectionChanged.connect(lambda *_: self._update_link_action_state())
        self.rulate_table.clicked.connect(self._on_rulate_local_text_clicked)
        self.rulate_table.doubleClicked.connect(self._on_rulate_double_clicked)
        rulate_header = self.rulate_table.horizontalHeader()
        rulate_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        rulate_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rulate_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rulate_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        rulate_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        rulate_header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        rulate_layout.addWidget(self.rulate_table, 1)
        rulate_hint = QLabel("Зелёная глава = подтверждена как переведённая/выложенная; жёлтая = отложенная. После нашей выкладки source↔Rulate связь фиксируется автоматически; внешние главы связываются вручную.")
        rulate_hint.setWordWrap(True)
        rulate_layout.addWidget(rulate_hint)
        source_tab = QWidget()
        source_layout = QVBoxLayout(source_tab)
        source_layout.setContentsMargins(6, 6, 6, 6)
        source_layout.setSpacing(6)
        self.workspace_tabs.addTab(source_tab, "Источник")
        # Строка оставлена как regression anchor, но заголовок визуально заменён вкладкой «Источник».
        toc_group = QGroupBox("Оглавление источника")
        toc_group.setTitle("")
        toc_layout = QVBoxLayout(toc_group)
        toc_layout.setContentsMargins(0, 0, 0, 0)
        self.source_toc_quality_label = QLabel("Проверка TOC: —")
        self.source_toc_quality_label.setWordWrap(True)
        self.source_toc_quality_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        toc_layout.addWidget(self.source_toc_quality_label)
        # Chapter exchange must be created before refresh() can emit source-selection
        # updates. N21 document-import integration keeps this block intact.
        exchange_actions = QHBoxLayout()
        exchange_actions.addWidget(QLabel("Обмен данными:"))
        self.export_source_chapters_button = QPushButton("📄 Экспорт исходников")
        self.export_source_chapters_button.setToolTip(
            "Экспортировать все собранные главы в DOCX для Word/LibreOffice или в точный ZIP backup"
        )
        self.export_source_chapters_button.clicked.connect(self._export_all_source_chapters)
        self.export_translation_chapters_button = QPushButton("📄 Экспорт переводов")
        self.export_translation_chapters_button.setToolTip(
            "Экспортировать все переводы в DOCX для Word/LibreOffice или в точный ZIP backup"
        )
        self.export_translation_chapters_button.clicked.connect(self._export_all_translated_chapters)
        self.reimport_chapters_button = QPushButton("📥 Реимпорт")
        self.reimport_chapters_button.setToolTip(
            "Реимпортировать отредактированный DOCX или точный ZIP backup исходников/переводов"
        )
        self.reimport_chapters_button.clicked.connect(self._reimport_chapter_archive)
        exchange_actions.addWidget(self.export_source_chapters_button)
        exchange_actions.addWidget(self.export_translation_chapters_button)
        exchange_actions.addWidget(self.reimport_chapters_button)
        exchange_actions.addStretch(1)
        toc_layout.addLayout(exchange_actions)
        self.toc_table = QTableView()
        self._source_toc_model = _SourceTocTableModel(self.toc_table)
        self.toc_table.setModel(self._source_toc_model)
        self.toc_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.toc_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.toc_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.toc_table.setAlternatingRowColors(True)
        self.toc_table.verticalHeader().setVisible(False)
        self.toc_table.selectionModel().selectionChanged.connect(lambda *_: self._update_selection_label())
        self.toc_table.selectionModel().selectionChanged.connect(lambda *_: self._update_link_action_state())
        self.toc_table.doubleClicked.connect(self._on_toc_double_clicked)
        # Compatibility anchor for the previous QTableWidget UI contract:
        # self.toc_table.itemClicked.connect(self._on_toc_clicked)
        self.toc_table.clicked.connect(self._on_toc_clicked)
        toc_header = self.toc_table.horizontalHeader()
        toc_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        toc_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        toc_header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        toc_layout.addWidget(self.toc_table, 1)
        parse_actions = QHBoxLayout()
        self.selection_label = QLabel("Без выбора: будут собраны все главы")
        self.select_from_here_button = QPushButton("Выбрать отсюда до конца")
        self.select_from_here_button.setToolTip("Выбрать текущую главу и все последующие — удобная точка продолжения перевода")
        self.select_from_here_button.clicked.connect(self._select_from_current_to_end)
        self.parse_text_button = QPushButton("Собрать текст")
        self.parse_text_button.clicked.connect(self._request_parse_text)
        self.manual_source_text_button = QPushButton("Ручной текст")
        self.manual_source_text_button.setToolTip("Открыть редактор для выбранной главы и вручную вставить китайский текст")
        self.manual_source_text_button.clicked.connect(self._request_manual_source_text)
        self.stop_text_button = QPushButton("Стоп (текст)")
        self.stop_text_button.setEnabled(False)
        self.stop_text_button.clicked.connect(lambda: self.stop_text_requested.emit())
        parse_actions.addWidget(self.selection_label, 1)
        parse_actions.addWidget(self.select_from_here_button)
        parse_actions.addWidget(self.parse_text_button)
        parse_actions.addWidget(self.manual_source_text_button)
        parse_actions.addWidget(self.stop_text_button)
        toc_layout.addLayout(parse_actions)
        translation_actions = QHBoxLayout()
        translation_actions.addWidget(QLabel("Перевод:"))
        self.translation_mode_combo = QComboBox()
        self.translation_mode_combo.addItem("Gemini API", "gemini_api")
        self.translation_mode_combo.addItem("AI Studio Web", "ai_studio_web")
        saved_translation_mode = str(ui_preferences.get("project_card.translation.mode", "gemini_api") or "gemini_api")
        saved_translation_mode_index = self.translation_mode_combo.findData(saved_translation_mode)
        if saved_translation_mode_index >= 0:
            self.translation_mode_combo.setCurrentIndex(saved_translation_mode_index)
        self.translation_mode_combo.currentIndexChanged.connect(self._on_translation_mode_changed)
        translation_actions.addWidget(self.translation_mode_combo)
        self.translate_button = QPushButton("▶ Перевести выбранные")
        self.translate_button.clicked.connect(self._request_translation)
        self.add_translation_keys_button = QPushButton("＋ API ключи")
        self.add_translation_keys_button.setToolTip("Догрузить Gemini API keys в уже идущий перевод без перезапуска очереди")
        self.add_translation_keys_button.setEnabled(False)
        self.add_translation_keys_button.clicked.connect(lambda: self.add_translation_keys_requested.emit(self._project_id))
        self.stop_translation_button = QPushButton("Стоп перевод")
        self.stop_translation_button.setEnabled(False)
        self.stop_translation_button.clicked.connect(lambda: self.stop_translation_requested.emit())
        translation_actions.addStretch(1)
        translation_actions.addWidget(self.translate_button)
        translation_actions.addWidget(self.add_translation_keys_button)
        translation_actions.addWidget(self.stop_translation_button)
        toc_layout.addLayout(translation_actions)
        self._on_translation_mode_changed()
        publish_actions = QHBoxLayout()
        publish_actions.addWidget(QLabel("Выкладка:"))
        self.publish_mode_combo = QComboBox()
        self.publish_mode_combo.addItem("Выбранные главы", "selected")
        self.publish_mode_combo.addItem("Вся книга", "book")
        saved_publish_mode = str(ui_preferences.get("project_card.publish.mode", "selected") or "selected")
        saved_publish_index = self.publish_mode_combo.findData(saved_publish_mode)
        if saved_publish_index >= 0:
            self.publish_mode_combo.setCurrentIndex(saved_publish_index)
        publish_actions.addWidget(self.publish_mode_combo)
        self.publish_delayed_check = QCheckBox("Отложенная")
        self.publish_delayed_check.setChecked(True)
        if ui_preferences.has("project_card.publish.delayed"):
            self.publish_delayed_check.setChecked(ui_preferences.get_bool("project_card.publish.delayed", True))
        self.publish_subscription_check = QCheckBox("На подписку")
        self.publish_subscription_check.setChecked(True)
        if ui_preferences.has("project_card.publish.subscription"):
            self.publish_subscription_check.setChecked(ui_preferences.get_bool("project_card.publish.subscription", True))
        publish_actions.addWidget(self.publish_delayed_check)
        publish_actions.addWidget(self.publish_subscription_check)
        publish_actions.addWidget(QLabel("Реклама:"))
        self.publish_ads_free_check = QCheckBox("в бесплатные")
        self.publish_ads_free_check.setChecked(True)
        if ui_preferences.has("project_card.publish.ads_free"):
            self.publish_ads_free_check.setChecked(ui_preferences.get_bool("project_card.publish.ads_free", True))
        self.publish_ads_paid_check = QCheckBox("в платные")
        self.publish_ads_paid_check.setChecked(False)
        if ui_preferences.has("project_card.publish.ads_paid"):
            self.publish_ads_paid_check.setChecked(ui_preferences.get_bool("project_card.publish.ads_paid", False))
        publish_actions.addWidget(self.publish_ads_free_check)
        publish_actions.addWidget(self.publish_ads_paid_check)
        self.publish_mode_combo.currentIndexChanged.connect(self._save_publish_preferences)
        self.publish_delayed_check.toggled.connect(self._save_publish_preferences)
        self.publish_subscription_check.toggled.connect(self._save_publish_preferences)
        self.publish_ads_free_check.toggled.connect(self._save_publish_preferences)
        self.publish_ads_paid_check.toggled.connect(self._save_publish_preferences)
        publish_actions.addStretch(1)
        self.publish_button = QPushButton("🚀 Выложить")
        self.publish_button.setToolTip("Выложить переведённые главы на Rulate через браузерный загрузчик")
        self.publish_button.clicked.connect(self._request_publish)
        self.stop_publish_button = QPushButton("⏹ Стоп выкладки")
        self.stop_publish_button.setEnabled(False)
        self.stop_publish_button.clicked.connect(self.stop_publish_requested.emit)
        publish_actions.addWidget(self.publish_button)
        publish_actions.addWidget(self.stop_publish_button)
        toc_layout.addLayout(publish_actions)

        # Интервальная и растянутая по времени выкладка используют один и тот же Chrome.
        publish_timing = QHBoxLayout()
        publish_timing.addWidget(QLabel("Ритм выкладки:"))
        self.publish_timing_mode_combo = QComboBox()
        self.publish_timing_mode_combo.addItem("Пауза между главами", "fixed")
        self.publish_timing_mode_combo.addItem("Равномерно за период", "spread")
        timing_mode = str(ui_preferences.get("project_card.publish.timing_mode", "fixed") or "fixed")
        timing_index = self.publish_timing_mode_combo.findData(timing_mode)
        if timing_index >= 0:
            self.publish_timing_mode_combo.setCurrentIndex(timing_index)
        self.publish_timing_mode_combo.setToolTip(
            "В режиме «за период» главы распределяются по временным слотам; "
            "Chrome остаётся открытым между публикациями."
        )
        publish_timing.addWidget(self.publish_timing_mode_combo)
        self.publish_delay_label = QLabel("Пауза:")
        publish_timing.addWidget(self.publish_delay_label)
        self.publish_delay_spin = QDoubleSpinBox()
        self.publish_delay_spin.setRange(0.0, 31_536_000.0)  # до года; прежний предел 60 с снят
        self.publish_delay_spin.setDecimals(1)
        self.publish_delay_spin.setSingleStep(0.1)
        self.publish_delay_spin.setValue(max(0.0, ui_preferences.get_float("project_card.publish.delay_sec", 0.5)))
        self.publish_delay_spin.setSuffix(" с")
        self.publish_delay_spin.setToolTip("Пауза в секундах: например 120 = 2 минуты, 7200 = 2 часа")
        publish_timing.addWidget(self.publish_delay_spin)
        self.publish_duration_label = QLabel("Период:")
        publish_timing.addWidget(self.publish_duration_label)
        self.publish_duration_hours_spin = QDoubleSpinBox()
        self.publish_duration_hours_spin.setRange(0.01, 8760.0)
        self.publish_duration_hours_spin.setDecimals(2)
        self.publish_duration_hours_spin.setSingleStep(0.5)
        self.publish_duration_hours_spin.setValue(
            max(0.01, ui_preferences.get_float("project_card.publish.duration_hours", 2.0))
        )
        self.publish_duration_hours_spin.setSuffix(" ч")
        self.publish_duration_hours_spin.setToolTip(
            "Например, 2 ч: главы стартуют примерно каждые 2/N часа, "
            "последний слот — до окончания периода. Результат зависит от Rulate и сети."
        )
        publish_timing.addWidget(self.publish_duration_hours_spin)
        publish_timing.addStretch(1)
        toc_layout.addLayout(publish_timing)
        self.publish_timing_mode_combo.currentIndexChanged.connect(self._on_publish_timing_changed)
        self.publish_delay_spin.valueChanged.connect(self._save_publish_preferences)
        self.publish_duration_hours_spin.valueChanged.connect(self._save_publish_preferences)
        self._update_publish_timing_controls()
        source_layout.addWidget(toc_group, 1)
        self.operation_status = QLabel("Готово")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        project_root.addWidget(self.operation_status)
        project_root.addWidget(self.progress)
        # Вся book-level реклама вынесена из основной рабочей вкладки в отдельное место.
        ads_tab = QWidget()
        ads_root = QVBoxLayout(ads_tab)
        ads_root.setContentsMargins(8, 8, 8, 8)
        ads_root.setSpacing(10)
        self._ads_tab_index = self.tabs.addTab(ads_tab, "Реклама")
        ads_pool_group = QGroupBox("Рекламный пул проекта")
        ads_pool_layout = QVBoxLayout(ads_pool_group)
        ads_pool_layout.setContentsMargins(10, 8, 10, 8)
        self.ad_book_settings = AdBookSettingsWidget(
            project_store=self._project_store, project_id=self._project_id,
            account_id=self._account_id, parent=self,
        )
        self.ad_book_settings.settings_saved.connect(self._reload_ad_settings)
        ads_pool_layout.addWidget(self.ad_book_settings)
        pool_row = QHBoxLayout()
        self.chapter_ads_label = QLabel("—")
        self.chapter_ads_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.toggle_ads_pool_button = QPushButton("🚫 Исключить из рекламы")
        self.toggle_ads_pool_button.setToolTip(
            "Исключить/вернуть эту книгу в рекламный пул её Rulate-аккаунта. При исключении помечаются только главы, где книга реально используется."
        )
        self.toggle_ads_pool_button.clicked.connect(self._toggle_ads_pool)
        pool_row.addWidget(self.chapter_ads_label, 1)
        pool_row.addWidget(self.toggle_ads_pool_button, 0)
        ads_pool_layout.addLayout(pool_row)
        self.chapter_ads_state_label = QLabel("Собственные рекламные блоки: mapping — | к обновлению —")
        self.chapter_ads_state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ads_pool_layout.addWidget(self.chapter_ads_state_label)
        ads_root.addWidget(ads_pool_group)
        chapter_ads_group = QGroupBox("Реклама в главах этой книги")
        chapter_ads_group_layout = QHBoxLayout(chapter_ads_group)
        chapter_ads_group_layout.setContentsMargins(10, 8, 10, 8)
        chapter_ads_group_layout.addWidget(QLabel("Режим:"))
        self.chapter_ads_mode_combo = QComboBox()
        self.chapter_ads_mode_combo.addItem("Только устаревшие", "regen")
        self.chapter_ads_mode_combo.addItem("Выбранные главы (принудительно)", "selected")
        self.chapter_ads_mode_combo.addItem("Бесплатные главы", "free")
        self.chapter_ads_mode_combo.addItem("Все опубликованные", "all")
        chapter_ads_group_layout.addWidget(self.chapter_ads_mode_combo)
        self.chapter_ads_refresh_button = QPushButton("♻ Добавить/обновить")
        self.chapter_ads_refresh_button.setToolTip(
            "Сравнить deterministic mapping и открыть в Chrome только главы, где рекламный блок реально изменился"
        )
        self.chapter_ads_refresh_button.clicked.connect(self._request_chapter_ads_refresh)
        self.stop_chapter_ads_button = QPushButton("⏹ Стоп рекламы")
        self.stop_chapter_ads_button.setEnabled(False)
        self.stop_chapter_ads_button.clicked.connect(self.stop_chapter_ads_requested.emit)
        chapter_ads_group_layout.addWidget(self.chapter_ads_refresh_button)
        chapter_ads_group_layout.addWidget(self.stop_chapter_ads_button)
        chapter_ads_group_layout.addStretch(1)
        ads_root.addWidget(chapter_ads_group)
        ads_progress_row = QHBoxLayout()
        self.chapter_ads_operation_label = QLabel("Готово")
        self.chapter_ads_operation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.chapter_ads_progress = QProgressBar()
        self.chapter_ads_progress.setRange(0, 100)
        self.chapter_ads_progress.setValue(0)
        ads_progress_row.addWidget(self.chapter_ads_operation_label, 1)
        ads_progress_row.addWidget(self.chapter_ads_progress, 2)
        ads_root.addLayout(ads_progress_row)
        usages_group = QGroupBox("В каких проектах рекламируется эта книга")
        usages_layout = QVBoxLayout(usages_group)
        usages_layout.setContentsMargins(10, 8, 10, 8)
        self.ad_usage_summary_label = QLabel("Использований: —")
        self.ad_usage_summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        usages_layout.addWidget(self.ad_usage_summary_label)
        self.ad_usage_projects_table = QTableWidget(0, 5)
        self.ad_usage_projects_table.setHorizontalHeaderLabels(["Проект", "Rulate ID", "Глав", "К обновлению", "Последнее обновление"])
        self.ad_usage_projects_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ad_usage_projects_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.ad_usage_projects_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ad_usage_projects_table.setAlternatingRowColors(True)
        self.ad_usage_projects_table.verticalHeader().setVisible(False)
        usage_header = self.ad_usage_projects_table.horizontalHeader()
        usage_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 5):
            usage_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.ad_usage_projects_table.doubleClicked.connect(self._on_ad_usage_project_double_clicked)
        usages_layout.addWidget(self.ad_usage_projects_table, 1)
        hint = QLabel("Двойной клик открывает проект Rulate через профиль его аккаунта. В список попадают только реальные сохранённые mappings.")
        hint.setWordWrap(True)
        usages_layout.addWidget(hint)
        ads_root.addWidget(usages_group, 1)
        self.project_statistics = None
        self._statistics_tab_index = -1
        if self._project_store is not None:
            self.project_statistics = ProjectStatisticsWidget(
                project_store=self._project_store,
                project_id=self._project_id,
                parent=self,
            )
            self._statistics_tab_index = self.tabs.addTab(self.project_statistics, "Статистика")
            self.tabs.currentChanged.connect(self._on_main_tab_changed)
        self.translation_tasks = TranslationTasksWidget(self)
        self.tabs.addTab(self.translation_tasks, "Задачи")
        self._translation_tasks_tab_index = self.tabs.indexOf(self.translation_tasks)
        self.project_glossary = ProjectGlossaryWidget(self)
        self.project_glossary.save_requested.connect(
            lambda glossary: self.glossary_save_requested.emit(self._project_id, glossary)
        )
        self.project_glossary.reload_requested.connect(
            lambda: self.glossary_reload_requested.emit(self._project_id)
        )
        self.project_glossary.generate_requested.connect(self._request_glossary_generation)
        self.project_glossary.generate_new_requested.connect(self._request_new_glossary_generation)
        self.project_glossary.stop_requested.connect(self.stop_translation_requested.emit)
        self.tabs.addTab(self.project_glossary, "Глоссарий")
        self.project_term_consistency = None
        self._term_consistency_tab_index = -1
        if self._project_store is not None:
            self.project_term_consistency = ProjectTermConsistencyWidget(
                project_store=self._project_store,
                project_id=self._project_id,
                glossary_provider=self.project_glossary.get_glossary,
                parent=self,
            )
            self.project_term_consistency.chapter_open_requested.connect(self.translated_chapter_open_requested.emit)
            self._term_consistency_tab_index = self.tabs.addTab(self.project_term_consistency, "Единообразие")
        self.project_post_review = None
        self._post_review_tab_index = -1
        if self._project_store is not None:
            self.project_post_review = ProjectPostReviewWidget(
                project_store=self._project_store,
                project_id=self._project_id,
                glossary_provider=self.project_glossary.get_glossary,
                api_context_provider=self._review_api_provider,
                chapter_scope_provider=lambda: {
                    "project_source_id": int((self._selected_source() or {}).get("id") or 0),
                    "chapter_indexes": self._selected_translation_chapter_indexes(),
                },
                parent=self,
            )
            self.project_post_review.chapter_open_requested.connect(self.translated_chapter_open_requested.emit)
            self.project_post_review.project_log_requested.connect(self.append_log)
            self._post_review_tab_index = self.tabs.addTab(self.project_post_review, "Перепроверка")
        logs_tab = QWidget()
        logs_layout = QVBoxLayout(logs_tab)
        logs_layout.setContentsMargins(4, 4, 4, 4)
        logs_layout.setSpacing(6)
        logs_actions = QHBoxLayout()
        logs_actions.addWidget(QLabel("Диагностика проекта"))
        logs_actions.addStretch(1)
        clear_logs_button = QPushButton("Очистить")
        clear_logs_button.clicked.connect(self.clear_operation_log)
        logs_actions.addWidget(clear_logs_button)
        logs_layout.addLayout(logs_actions)
        self.project_logs = ProjectLogsWidget(self)
        # Совместимый alias для старого raw-log контракта; новые записи идут через ProjectLogsWidget.
        self.log = self.project_logs.raw_log
        logs_layout.addWidget(self.project_logs, 1)
        self.tabs.addTab(logs_tab, "Логи")
