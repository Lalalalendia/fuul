from __future__ import annotations

import time

from PyQt6.QtCore import (
    QEvent,
    QThread,
    QTimer,
    Qt,
)
from PyQt6.QtGui import QFont, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from full_cycle_app.quality import QcService
from full_cycle_app.quality.ui.alignment_review import AlignmentReviewWidget
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
from full_cycle_app.ui.preferences import ui_preferences
from pathlib import Path
from .model import _TranslatedChaptersModel
from .qc_worker import _ProjectQcWorker
from .search_replace import _SearchReplaceDialog

class EditorShell(QDialog):
    def __init__(
        self,
        *,
        store: ProjectStore,
        project_source_id: int,
        project_id: int,
        project_title: str,
        initial_chapter_index: int,
        parent=None,
    ):
        # Создаёт DB-only live-редактор переведённых глав по компоновке редактора реимпорта.
        super().__init__(parent)
        self._store = store
        self._project_source_id = int(project_source_id or 0)
        self._project_id = int(project_id or 0)
        self._project_title = str(project_title or "")
        project = self._store.get_project(self._project_id) or {}
        self._account_id = int(project.get("account_id") or 0)
        self._rulate_by_id: dict[int, dict] = {}
        self._rulate_links_by_source_index: dict[int, list[int]] = {}
        self._chapter_maintenance_busy = False
        self._reload_rulate_context()
        self._translation_project_manager = TranslationProjectManager(
            str(Path.cwd() / "data" / "gemini" / "projects" / f"project_{self._project_id}")
        )
        self._quality_store = self._translation_project_manager.quality_store
        self._initial_chapter_index = int(initial_chapter_index or 0)
        self._chapters: list[dict] = []
        self._current_chapter_index = 0
        self._current_chapter = None
        self._current_live_qc = {}
        self._dirty = False
        if hasattr(self, "qc_issue_list"):
            self.qc_issue_list.clear()
            self.qc_issue_list.addItem("Проблем не обнаружено")
            self.qc_summary_label.setText("QC: —")
        self._ignore_dirty = False
        self._syncing_editors = False
        self._restoring_selection = False
        self._foreign_matches: list[tuple[int, int, str]] = []
        self._foreign_index = -1
        self._qc_highlight_ranges: list[tuple[int, int]] = []
        self._search_replace_dialog: _SearchReplaceDialog | None = None
        self._auto_advance_pending = False
        self._auto_advance_editors: dict[object, object] = {}
        self._auto_advance_edge_chapter_index = 0
        self._auto_advance_edge_last_input_at = 0.0
        self._auto_advance_edge_quiet_s = 0.55
        self._last_editor_tab_index = 0
        self._editor_scroll_ratio = 0.0
        self._suppress_editor_scroll_restore_once = False
        self._canonical_html = ""
        self._materialized_editor_tabs: set[int] = set()
        self._zoom_steps = max(-8, min(12, ui_preferences.get_int("translated_editor.zoom_steps", 0)))
        self._applied_zoom_steps = 0
        self._current_chapter: dict | None = None
        self._current_live_qc: dict = {}
        self._qc_service = QcService()
        self._qc_thread: QThread | None = None
        self._qc_worker: _ProjectQcWorker | None = None
        self._alice_selection_thread: QThread | None = None
        self._alice_selection_worker = None
        self._qc_automatic = False
        self._auto_qc_enabled = ui_preferences.get_bool("translated_editor.auto_qc.enabled", True)
        self._auto_qc_period_min = max(1, min(1440, ui_preferences.get_int("translated_editor.auto_qc.period_min", 15)))
        self._live_qc_timer = QTimer(self)
        self._live_qc_timer.setSingleShot(True)
        self._live_qc_timer.setInterval(350)
        self._live_qc_timer.timeout.connect(self._run_live_qc)
        self._auto_qc_timer = QTimer(self)
        self._auto_qc_timer.setInterval(self._auto_qc_period_min * 60 * 1000)
        self._auto_qc_timer.timeout.connect(self._run_periodic_project_qc)
        self.resize(1450, 760)
        self.setWindowTitle(f"Редактор перевода — {self._project_title or 'Проект'}")
        self._build_ui()
        self._apply_zoom_steps(self._zoom_steps, persist=False)
        self._load_chapters()
        self._sync_auto_qc_timer()
        self._fit_to_available_screen()
        QTimer.singleShot(0, self._fit_to_available_screen)

    def showEvent(self, event) -> None:
        # Подгоняет редактор под рабочую область текущего монитора после создания системной рамки окна.
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_to_available_screen)

    def eventFilter(self, watched, event) -> bool:
        # Обрабатывает общий zoom и только затем auto-advance за нижнюю границу активного текста.
        editor = self._auto_advance_editors.get(watched)
        if editor is not None and event.type() == QEvent.Type.Wheel and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self._apply_zoom_steps(self._zoom_steps + (1 if delta > 0 else -1))
            return True
        if editor is not None and event.type() == QEvent.Type.KeyPress and event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_0:
            self._apply_zoom_steps(0)
            return True
        if (
            editor is self.preview_edit
            and event.type() == QEvent.Type.KeyPress
            and event.key() in {Qt.Key.Key_Backspace, Qt.Key.Key_Delete}
            and self.preview_edit.textCursor().hasSelection()
        ):
            return self._delete_preview_selection_in_editor()
        if editor is not None and self._current_chapter_index > 0:
            downward = False
            upward = False
            if event.type() == QEvent.Type.Wheel:
                delta = event.angleDelta().y()
                downward = delta < 0
                upward = delta > 0
            elif event.type() == QEvent.Type.KeyPress:
                downward = event.key() in {
                    Qt.Key.Key_Down,
                    Qt.Key.Key_PageDown,
                    Qt.Key.Key_Space,
                }
                upward = event.key() in {Qt.Key.Key_Up, Qt.Key.Key_PageUp}
            scroll = editor.verticalScrollBar()
            at_bottom = scroll.value() >= scroll.maximum()
            if upward or not at_bottom:
                self._reset_auto_advance_edge()
            if downward and at_bottom:
                now = time.monotonic()
                same_edge = self._auto_advance_edge_chapter_index == self._current_chapter_index
                quiet_elapsed = now - self._auto_advance_edge_last_input_at
                if same_edge and quiet_elapsed >= self._auto_advance_edge_quiet_s:
                    self._reset_auto_advance_edge()
                    if not self._auto_advance_pending:
                        self._auto_advance_pending = True
                        QTimer.singleShot(0, self._auto_advance_to_next_chapter)
                    return True
                self._auto_advance_edge_chapter_index = self._current_chapter_index
                self._auto_advance_edge_last_input_at = now
                return True
        return super().eventFilter(watched, event)

    def _delete_preview_selection_in_editor(self) -> bool:
        # Backspace/Delete по выделению в read-only preview переносит выделение в rich-editor и удаляет его там.
        preview_cursor = self.preview_edit.textCursor()
        if not preview_cursor.hasSelection():
            return False
        selection_start = int(preview_cursor.selectionStart())
        selection_end = int(preview_cursor.selectionEnd())
        self._suppress_editor_scroll_restore_once = True
        if self.editor_tabs.currentIndex() != 1:
            self.editor_tabs.setCurrentIndex(1)
        self._materialize_editor_tab(1)
        document_limit = max(0, int(self.rich_edit.document().characterCount()) - 1)
        selection_start = max(0, min(selection_start, document_limit))
        selection_end = max(selection_start, min(selection_end, document_limit))
        rich_cursor = self.rich_edit.textCursor()
        rich_cursor.setPosition(selection_start)
        rich_cursor.setPosition(selection_end, QTextCursor.MoveMode.KeepAnchor)
        self.rich_edit.setTextCursor(rich_cursor)
        rich_cursor.removeSelectedText()
        self.rich_edit.setTextCursor(rich_cursor)
        self.rich_edit.setFocus()
        self.rich_edit.ensureCursorVisible()
        return True

    def _reset_auto_advance_edge(self) -> None:
        # Сбрасывает защёлку нижней границы: один жест упирается в конец, следующий отдельный жест листает главу.
        self._auto_advance_edge_chapter_index = 0
        self._auto_advance_edge_last_input_at = 0.0

    def _apply_zoom_steps(self, steps: int, *, persist: bool = True) -> None:
        # Применяет единый persisted zoom ко всем трём представлениям без пересоздания document content.
        target = max(-8, min(12, int(steps or 0)))
        delta = target - self._applied_zoom_steps
        if delta:
            for editor in (self.preview_edit, self.rich_edit, self.code_edit):
                if delta > 0:
                    editor.zoomIn(delta)
                else:
                    editor.zoomOut(-delta)
        self._zoom_steps = target
        self._applied_zoom_steps = target
        if persist:
            ui_preferences.set("translated_editor.zoom_steps", target)

    def _on_auto_qc_toggled(self, checked: bool) -> None:
        # Сохраняет пользовательский auto-QC switch и синхронизирует periodic timer.
        self._auto_qc_enabled = bool(checked)
        ui_preferences.set("translated_editor.auto_qc.enabled", self._auto_qc_enabled)
        self._sync_auto_qc_timer()

    def _on_auto_qc_period_changed(self, value: int) -> None:
        # Сохраняет период фонового QC и переустанавливает timer без немедленного тяжёлого запуска.
        self._auto_qc_period_min = max(1, min(1440, int(value or 1)))
        ui_preferences.set("translated_editor.auto_qc.period_min", self._auto_qc_period_min)
        self._sync_auto_qc_timer()

    def _sync_auto_qc_timer(self) -> None:
        # Запускает либо останавливает periodic timer согласно persisted UI settings.
        self._auto_qc_timer.setInterval(self._auto_qc_period_min * 60 * 1000)
        if self._auto_qc_enabled:
            self._auto_qc_timer.start()
        else:
            self._auto_qc_timer.stop()

    def _auto_advance_to_next_chapter(self) -> None:
        # Выбирает следующую строку только после отдельного второго scroll-жеста за нижнюю границу главы.
        self._auto_advance_pending = False
        self._reset_auto_advance_edge()
        row = self._chapters_model.row_for_chapter(self._current_chapter_index)
        next_row = row + 1
        if row < 0 or next_row >= self._chapters_model.rowCount():
            self.status_label.setText(f"Глава #{self._current_chapter_index} | последняя переведённая глава")
            return
        self.chapters_table.selectRow(next_row)
        self.chapters_table.scrollTo(self._chapters_model.index(next_row, 0))

    def _fit_to_available_screen(self) -> None:
        # Центрирует внешний frame редактора внутри доступной области монитора и не прячет заголовок окна.
        parent = self.parentWidget()
        screen = parent.screen() if parent is not None else self.screen()
        if screen is None:
            return
        available = screen.availableGeometry()
        margin = 24
        frame = self.frameGeometry()
        extra_w = max(0, frame.width() - self.width())
        extra_h = max(0, frame.height() - self.height())
        self.resize(
            min(self.width(), max(1, available.width() - margin * 2 - extra_w)),
            min(self.height(), max(1, available.height() - margin * 2 - extra_h)),
        )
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

    def _build_ui(self) -> None:
        # Строит reimport-style split view: список глав слева и синхронные preview/rich/code редакторы справа.
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.chapters_table = QTableView()
        self._chapters_model = _TranslatedChaptersModel(self)
        self.chapters_table.setModel(self._chapters_model)
        self.chapters_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.chapters_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.chapters_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.chapters_table.setDragEnabled(True)
        self.chapters_table.setAcceptDrops(True)
        self.chapters_table.setDropIndicatorShown(True)
        self.chapters_table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.chapters_table.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.chapters_table.setDragDropOverwriteMode(False)
        self.chapters_table.setToolTip("Перетащите строку, чтобы изменить канонический порядок source-глав. Порядок сохраняется в БД.")
        self._chapters_model.reorder_requested.connect(self._request_reorder_chapters)
        self.chapters_table.verticalHeader().setVisible(False)
        header = self.chapters_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.chapters_table.selectionModel().currentChanged.connect(lambda _current, _previous: self._on_chapter_selected())
        self.chapters_table.selectionModel().selectionChanged.connect(lambda _selected, _deselected: self._refresh_rulate_chapter_actions())
        left_layout.addWidget(self.chapters_table, 1)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        actions = QHBoxLayout()
        self.save_button = QPushButton("💾 Сохранить в БД")
        self.save_button.clicked.connect(self._save_current)
        self.export_txt_button = QPushButton("📄 TXT")
        self.export_txt_button.clicked.connect(self._export_txt)
        self.export_html_button = QPushButton("🌐 HTML")
        self.export_html_button.clicked.connect(self._export_html)
        self.reload_button = QPushButton("↻ Вернуть сохранённый")
        self.reload_button.clicked.connect(self._reload_current)
        self.delete_local_chapter_button = QPushButton("🗑 Удалить главу")
        self.delete_local_chapter_button.setToolTip("Удалить только локальный перевод текущей главы. Исходник и глава на Rulate останутся.")
        self.delete_local_chapter_button.clicked.connect(self._delete_current_translation)
        self.alice_selection_button = QPushButton("✨ Alice: выделение")
        self.alice_selection_button.setToolTip(
            "Выделите русский текст во вкладке просмотра/редактора — можно захватить несколько соседних абзацев. "
            "FullCycle разложит диапазон по target slots; соседний текст передаётся read-only, а изменения применяются "
            "локально только после подтверждения."
        )
        self.alice_selection_button.clicked.connect(self._start_alice_selection_edit)
        self.alice_selection_stop_button = QPushButton("⏹ Alice")
        self.alice_selection_stop_button.setEnabled(False)
        self.alice_selection_stop_button.setToolTip("Остановить текущий Alice-запрос после безопасного шага")
        self.alice_selection_stop_button.clicked.connect(self._stop_alice_selection_edit)
        actions.addWidget(self.save_button)
        actions.addWidget(self.export_txt_button)
        actions.addWidget(self.export_html_button)
        actions.addWidget(self.reload_button)
        actions.addWidget(self.delete_local_chapter_button)
        actions.addWidget(self.alice_selection_button)
        actions.addWidget(self.alice_selection_stop_button)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        chapter_actions = QHBoxLayout()
        self.rulate_chapter_state_label = QLabel("Rulate: —")
        self.rulate_chapter_state_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reupload_rulate_chapter_button = QPushButton("♻")
        self.reupload_rulate_chapter_button.setFixedWidth(36)
        self.reupload_rulate_chapter_button.setToolTip(
            "Перевыложить все выделенные главы одной browser-сессией. Текст и русское название берутся из локального перевода."
        )
        self.reupload_rulate_chapter_button.clicked.connect(self._request_rulate_chapter_reupload)
        self.delete_rulate_chapter_button = QPushButton("🗑")
        self.delete_rulate_chapter_button.setFixedWidth(36)
        self.delete_rulate_chapter_button.setToolTip(
            "Удалить только текущую главу с Rulate. Локальный исходник и перевод останутся в БД."
        )
        self.delete_rulate_chapter_button.clicked.connect(self._request_rulate_chapter_delete)
        self.stop_chapter_maintenance_button = QPushButton("⏹ Стоп")
        self.stop_chapter_maintenance_button.setEnabled(False)
        self.stop_chapter_maintenance_button.clicked.connect(self.stop_chapter_maintenance_requested.emit)
        chapter_actions.addWidget(self.rulate_chapter_state_label, 1)
        chapter_actions.addWidget(self.reupload_rulate_chapter_button)
        chapter_actions.addWidget(self.delete_rulate_chapter_button)
        chapter_actions.addWidget(self.stop_chapter_maintenance_button)
        right_layout.addLayout(chapter_actions)

        self.title_edit = QLineEdit()
        self.title_edit.setReadOnly(True)
        self.title_edit.setPlaceholderText("Название главы")
        right_layout.addWidget(self.title_edit)
        finder = QHBoxLayout()
        self.check_latin = QCheckBox("Латиница")
        self.check_latin.setChecked(True)
        if ui_preferences.has("translated_editor.find.latin"):
            self.check_latin.setChecked(ui_preferences.get_bool("translated_editor.find.latin", True))
        self.check_cjk = QCheckBox("CJK")
        self.check_cjk.setChecked(True)
        if ui_preferences.has("translated_editor.find.cjk"):
            self.check_cjk.setChecked(ui_preferences.get_bool("translated_editor.find.cjk", True))
        self.check_latin.toggled.connect(lambda checked: ui_preferences.set("translated_editor.find.latin", bool(checked)))
        self.check_cjk.toggled.connect(lambda checked: ui_preferences.set("translated_editor.find.cjk", bool(checked)))
        self.find_button = QPushButton("🔎 Найти")
        self.find_button.clicked.connect(self._find_foreign)
        self.prev_button = QPushButton("◀")
        self.prev_button.clicked.connect(self._goto_prev_foreign)
        self.next_button = QPushButton("▶")
        self.next_button.clicked.connect(self._goto_next_foreign)
        self.search_replace_button = QPushButton("🔁 Поиск/замена")
        self.search_replace_button.clicked.connect(self._open_search_replace)
        self.foreign_status = QLabel("")
        finder.addWidget(self.check_latin)
        finder.addWidget(self.check_cjk)
        finder.addWidget(self.find_button)
        finder.addWidget(self.prev_button)
        finder.addWidget(self.next_button)
        finder.addWidget(self.search_replace_button)
        finder.addWidget(self.foreign_status, 1)
        right_layout.addLayout(finder)

        self.editor_tabs = QTabWidget()

        self.preview_edit = QTextEdit()
        self.preview_edit.setReadOnly(True)
        self.editor_tabs.addTab(self.preview_edit, "Визуальный просмотр")

        rich_page = QWidget()
        rich_layout = QVBoxLayout(rich_page)
        rich_layout.setContentsMargins(6, 6, 6, 6)
        rich_layout.setSpacing(6)
        toolbar = QHBoxLayout()
        self.bold_button = QPushButton("B")
        self.bold_button.setFixedWidth(32)
        self.bold_button.clicked.connect(self._toggle_bold)
        self.italic_button = QPushButton("I")
        self.italic_button.setFixedWidth(32)
        self.italic_button.clicked.connect(self._toggle_italic)
        self.underline_button = QPushButton("U")
        self.underline_button.setFixedWidth(32)
        self.underline_button.clicked.connect(self._toggle_underline)
        self.clear_format_button = QPushButton("Tx")
        self.clear_format_button.setFixedWidth(40)
        self.clear_format_button.clicked.connect(self._clear_format)
        toolbar.addWidget(self.bold_button)
        toolbar.addWidget(self.italic_button)
        toolbar.addWidget(self.underline_button)
        toolbar.addWidget(self.clear_format_button)
        toolbar.addStretch(1)
        rich_layout.addLayout(toolbar)
        self.rich_edit = QTextEdit()
        self.rich_edit.setPlaceholderText("Редактор переведённой главы")
        self.rich_edit.textChanged.connect(self._on_rich_changed)
        rich_layout.addWidget(self.rich_edit, 1)
        self.editor_tabs.addTab(rich_page, "Редактор")

        self.code_edit = QPlainTextEdit()
        self.code_edit.setPlaceholderText("HTML переведённой главы")
        self.code_edit.setFont(QFont("Consolas", 10))
        self.code_edit.textChanged.connect(self._on_code_changed)
        self.editor_tabs.addTab(self.code_edit, "Код (Источник)")
        for editor in (self.preview_edit, self.rich_edit, self.code_edit):
            viewport = editor.viewport()
            viewport.installEventFilter(self)
            editor.installEventFilter(self)
            self._auto_advance_editors[viewport] = editor
            self._auto_advance_editors[editor] = editor
        self.alignment_review = AlignmentReviewWidget(quality_store=self._quality_store, glossary_provider=lambda: self._store.list_project_glossary(self._project_id), parent=self)
        self.editor_tabs.addTab(self.alignment_review, "Сопоставление")
        self._last_editor_tab_index = self.editor_tabs.currentIndex()
        self.editor_tabs.currentChanged.connect(self._on_editor_tab_changed)
        right_layout.addWidget(self.editor_tabs, 1)

        self.status_label = QLabel("Готово")
        right_layout.addWidget(self.status_label)
        splitter.addWidget(right)

        qc_panel = QWidget()
        qc_layout = QVBoxLayout(qc_panel)
        qc_layout.setContentsMargins(0, 0, 0, 0)
        qc_layout.setSpacing(6)
        qc_header = QHBoxLayout()
        qc_title = QLabel("🧪 QC Builder")
        qc_font = qc_title.font()
        qc_font.setBold(True)
        qc_title.setFont(qc_font)
        self.check_project_button = QPushButton("Проверить книгу")
        self.check_project_button.clicked.connect(self._run_project_qc)
        self.auto_qc_check = QCheckBox("Авто QC")
        self.auto_qc_check.setChecked(self._auto_qc_enabled)
        self.auto_qc_check.toggled.connect(self._on_auto_qc_toggled)
        self.auto_qc_period_spin = QSpinBox()
        self.auto_qc_period_spin.setRange(1, 1440)
        self.auto_qc_period_spin.setSuffix(" мин")
        self.auto_qc_period_spin.setValue(self._auto_qc_period_min)
        self.auto_qc_period_spin.setToolTip("Период фоновой проверки только stale-глав")
        self.auto_qc_period_spin.valueChanged.connect(self._on_auto_qc_period_changed)
        qc_header.addWidget(qc_title)
        qc_header.addStretch(1)
        qc_header.addWidget(self.auto_qc_check)
        qc_header.addWidget(self.auto_qc_period_spin)
        qc_header.addWidget(self.check_project_button)
        qc_layout.addLayout(qc_header)
        self.qc_summary_label = QLabel("QC: —")
        qc_layout.addWidget(self.qc_summary_label)
        qc_layout.addWidget(QLabel("⚠ Проблемы текущей главы:"))
        self.qc_issue_list = QListWidget()
        self.qc_issue_list.itemClicked.connect(self._on_qc_issue_clicked)
        qc_layout.addWidget(self.qc_issue_list, 1)
        qc_layout.addWidget(QLabel("🌍 Глобальные проблемы книги:"))
        self.global_qc_issue_list = QListWidget()
        self.global_qc_issue_list.itemClicked.connect(self._on_global_qc_issue_clicked)
        qc_layout.addWidget(self.global_qc_issue_list, 1)
        splitter.addWidget(qc_panel)

        splitter.setStretchFactor(0, 27)
        splitter.setStretchFactor(1, 53)
        splitter.setStretchFactor(2, 20)
        splitter.setSizes([360, 760, 300])

