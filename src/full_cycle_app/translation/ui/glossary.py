from __future__ import annotations

import json
import re
import time
from pathlib import Path

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.translation.gemini.utils.language_tools import GlossaryLogic


_GLOSSARY_KEYS = ("original", "rus", "note")


def _normalize_entry(entry: dict) -> dict:
    # Нормализует existing glossary entry к project-local original/rus/note/timestamp contract.
    item = dict(entry or {})
    if "rus" not in item and "translation" in item:
        item["rus"] = item.get("translation")
    return {
        "original": str(item.get("original") or "").strip(),
        "rus": str(item.get("rus") or ""),
        "note": str(item.get("note") or ""),
        "timestamp": float(item.get("timestamp") or time.time()),
    }


def _normalize_glossary(data: object) -> list[dict]:
    # Приводит list/dict glossary existing formats к независимому списку записей без пустых original.
    if isinstance(data, dict):
        raw = [{"original": key, **(value if isinstance(value, dict) else {"rus": value})} for key, value in data.items()]
    elif isinstance(data, list):
        raw = [item for item in data if isinstance(item, dict)]
    else:
        raw = []
    return [_normalize_entry(item) for item in raw if str(item.get("original") or "").strip()]


def _parse_glossary_text(content: str) -> list[dict]:
    # Разбирает стандартный existing JSON либо простой TXT original<TAB>translation<TAB>note.
    text = str(content or "").strip()
    if not text:
        return []
    try:
        return _normalize_glossary(json.loads(text))
    except json.JSONDecodeError:
        pass
    result = []
    for line in text.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        parts = [part.strip() for part in re.split(r"\t|\s*=>\s*|\s*=\s*", clean, maxsplit=2)]
        if len(parts) < 2 or not parts[0]:
            continue
        result.append({
            "original": parts[0],
            "rus": parts[1],
            "note": parts[2] if len(parts) > 2 else "",
            "timestamp": time.time(),
        })
    return result


def _merge_glossaries(current: list[dict], imported: list[dict], mode: str) -> list[dict]:
    # Применяет четыре existing import mode: smart merge, supplement, accumulate и replace.
    base = [dict(item) for item in current]
    incoming = [dict(item) for item in imported]
    if mode == "replace":
        return incoming
    if mode == "accumulate":
        return base + incoming
    by_original = {str(item.get("original") or "").casefold(): index for index, item in enumerate(base) if item.get("original")}
    for item in incoming:
        key = str(item.get("original") or "").casefold()
        if not key:
            continue
        index = by_original.get(key)
        if index is None:
            by_original[key] = len(base)
            base.append(item)
        elif mode == "merge":
            base[index] = item
    return base


class _GlossaryManagerModel(QAbstractTableModel):
    HEADERS = ["Ориг. термин", "Перевод", "Примечание", ""]

    def __init__(self, entries: list[dict], edit_callback, parent=None):
        super().__init__(parent)
        self._entries = entries
        self._edit_callback = edit_callback

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._entries):
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if index.column() < 3:
                return str(self._entries[index.row()].get(_GLOSSARY_KEYS[index.column()]) or "")
            return "Удалить"
        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == 3:
            return Qt.AlignmentFlag.AlignCenter
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() < 3:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid() or index.column() >= 3:
            return False
        key = _GLOSSARY_KEYS[index.column()]
        text = str(value or "")
        if key == "original":
            text = text.strip()
        if not self._edit_callback(index.row(), key, text):
            return False
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        return True

    def refresh(self) -> None:
        self.beginResetModel()
        self.endResetModel()


class _GlossaryFilterProxyModel(QSortFilterProxyModel):
    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        needle = self.filterRegularExpression().pattern().strip().casefold()
        if not needle:
            return True
        model = self.sourceModel()
        for column in range(3):
            value = model.data(model.index(source_row, column, source_parent), Qt.ItemDataRole.DisplayRole)
            if needle in str(value or "").casefold():
                return True
        return False


class _ProjectGlossaryPageModel(QAbstractTableModel):
    HEADERS = ["Оригинал", "Перевод", "Примечание (Контекст)"]

    def __init__(self, edit_callback, parent=None):
        super().__init__(parent)
        self._entries: list[dict] = []
        self._row_indices: list[int] = []
        self._edit_callback = edit_callback

    def set_page(self, entries: list[dict], row_indices: list[int]) -> None:
        # Сохраняет visible page вместе с реальными индексами, чтобы сортировка не ломала редактирование.
        self.beginResetModel()
        self._entries = list(entries)
        self._row_indices = [int(value) for value in row_indices]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else 3

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._entries):
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return str(self._entries[index.row()].get(_GLOSSARY_KEYS[index.column()]) or "")
        if role == Qt.ItemDataRole.UserRole and index.row() < len(self._row_indices):
            return self._row_indices[index.row()]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        key = _GLOSSARY_KEYS[index.column()]
        text = str(value or "")
        if key == "original":
            text = text.strip()
        if index.row() >= len(self._row_indices):
            return False
        real_index = self._row_indices[index.row()]
        if not self._edit_callback(real_index, key, text):
            return False
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        return True


class GlossaryImportModeDialog(QDialog):
    def __init__(self, parent=None):
        # Создаёт старый application-style выбор стратегии объединения импортируемого глоссария.
        super().__init__(parent)
        self.setWindowTitle("Способ импорта")
        self.mode: str | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<h3>Выберите режим объединения:</h3>"))
        options = (
            ("merge", "🔄 Слияние (Умное)", "Обновит существующие термины и добавит новые."),
            ("supplement", "➕ Дополнение (Только новые)", "Добавит только отсутствующие термины."),
            ("accumulate", "📚 Накопление (Все подряд)", "Добавит всё в конец, включая возможные дубликаты."),
            ("replace", "🗑️ Замена (Стереть всё)", "Полностью заменит текущий глоссарий."),
        )
        for mode, title, description in options:
            button = QPushButton(title)
            button.setToolTip(description)
            button.clicked.connect(lambda checked=False, selected=mode: self._choose(selected))
            layout.addWidget(button)
            hint = QLabel(description)
            hint.setWordWrap(True)
            hint.setStyleSheet("color: grey;")
            layout.addWidget(hint)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)

    def _choose(self, mode: str) -> None:
        # Фиксирует выбранный import mode и закрывает диалог успешным результатом.
        self.mode = str(mode)
        self.accept()


class GlossaryManagerDialog(QDialog):
    def __init__(self, glossary: list[dict], parent=None):
        # Создаёт project-local менеджер по existing-подходу: анализ, фильтр, история и undo.
        super().__init__(parent)
        self.setWindowTitle("Менеджер Глоссариев")
        self.resize(1050, 720)
        self._glossary = [dict(item) for item in glossary]
        self._history: list[tuple] = []
        self._logic = GlossaryLogic()
        self._analysis_revision = 0
        self._structure_revision = 0
        self._last_analyzed_revision = -1
        self._last_structure_revision = -1
        self._overlap_count = 0
        self._pattern_count = 0
        self._analysis_timer = QTimer(self)
        self._analysis_timer.setSingleShot(True)
        self._analysis_timer.setInterval(400)
        self._analysis_timer.timeout.connect(self._run_scheduled_analysis)
        self._build_ui()
        self._render()
        # Не блокируем открытие большого глоссария анализом: запускаем его после возврата в Qt event loop.
        self._schedule_analyze(delay_ms=0)

    def _build_ui(self) -> None:
        # Строит application-style controls, analysis summary, editable table и history label.
        root = QVBoxLayout(self)
        self._table_model = _GlossaryManagerModel(self._glossary, self._commit_model_edit, self)
        self._filter_model = _GlossaryFilterProxyModel(self)
        self._filter_model.setSourceModel(self._table_model)
        self._filter_model.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._filter_model.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._filter_model.setSortLocaleAware(True)
        self._filter_model.setDynamicSortFilter(True)
        controls = QHBoxLayout()
        self.undo_button = QPushButton("Отменить последнее действие")
        self.undo_button.clicked.connect(self._undo)
        self.undo_button.setEnabled(False)
        add_button = QPushButton("➕ Добавить термин")
        add_button.clicked.connect(self._add_term)
        analyze_button = QPushButton("🔄 Анализ")
        analyze_button.clicked.connect(lambda checked=False: self._analyze(force=True))
        dedupe_button = QPushButton("Удалить точные дубли")
        dedupe_button.clicked.connect(self._remove_exact_duplicates)
        controls.addWidget(self.undo_button)
        controls.addWidget(add_button)
        controls.addWidget(analyze_button)
        controls.addWidget(dedupe_button)
        controls.addStretch(1)
        root.addLayout(controls)

        analysis_group = QGroupBox("Анализ и действия")
        analysis_layout = QGridLayout(analysis_group)
        self.direct_label = QLabel()
        self.reverse_label = QLabel()
        self.overlap_label = QLabel()
        self.pattern_label = QLabel()
        analysis_layout.addWidget(self.direct_label, 0, 0)
        analysis_layout.addWidget(self.reverse_label, 0, 1)
        analysis_layout.addWidget(self.overlap_label, 1, 0)
        analysis_layout.addWidget(self.pattern_label, 1, 1)
        root.addWidget(analysis_group)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("🔍 Поиск / Фильтр:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Оригинал / перевод / примечание")
        self.search_edit.textChanged.connect(self._filter_model.setFilterFixedString)
        filter_row.addWidget(self.search_edit, 1)
        root.addLayout(filter_row)

        self.table = QTableView()
        self.table.setModel(self._filter_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setDefaultSectionSize(30)
        header = self.table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.clicked.connect(self._on_table_clicked)
        root.addWidget(self.table, 1)

        self.history_label = QLabel("История изменений: 0")
        root.addWidget(self.history_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Применить и закрыть")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _push_history(self, action: tuple) -> None:
        # Хранит только обратную дельту операции вместо deepcopy всего глоссария.
        self._history.append(action)
        self._update_history_ui()

    def _update_history_ui(self) -> None:
        self.undo_button.setEnabled(bool(self._history))
        self.history_label.setText(f"История изменений: {len(self._history)}")

    def _mark_changed(self, *, structure_changed: bool = False) -> None:
        # Разделяем дешевые conflict-проверки и дорогой structural analysis original-терминов.
        self._analysis_revision += 1
        if structure_changed:
            self._structure_revision += 1
        self._schedule_analyze()

    def _schedule_analyze(self, *, delay_ms: int | None = None) -> None:
        # Перезапускает single-shot timer, поэтому тяжелый анализ выполняется один раз после серии правок.
        if delay_ms is not None:
            self._analysis_timer.start(max(0, int(delay_ms)))
        else:
            self._analysis_timer.start()

    def _run_scheduled_analysis(self) -> None:
        self._analyze(force=False)

    def _render(self) -> None:
        # Model/view reset replaces thousands of QTableWidgetItem/QPushButton allocations.
        self._table_model.refresh()
        self._filter_model.invalidateFilter()

    def _commit_model_edit(self, real_index: int, key: str, value: str) -> bool:
        # Commits one model edit while preserving delta undo and debounced analysis semantics.
        if not 0 <= int(real_index) < len(self._glossary):
            return False
        old_value = self._glossary[int(real_index)].get(key)
        if old_value == value:
            return False
        self._push_history(("edit", int(real_index), key, old_value))
        self._glossary[int(real_index)][key] = value
        self._mark_changed(structure_changed=(key == "original"))
        return True

    def _on_table_clicked(self, proxy_index: QModelIndex) -> None:
        # Last model column is an action cell; no persistent QPushButton widget is allocated per glossary row.
        if not proxy_index.isValid() or proxy_index.column() != 3:
            return
        source_index = self._filter_model.mapToSource(proxy_index)
        if source_index.isValid():
            self._delete_index(source_index.row())

    def _add_term(self) -> None:
        # Добавляет пустой термин в конец manager state и открывает его в текущем фильтре после очистки поиска.
        index = len(self._glossary)
        self._push_history(("add", index))
        self._glossary.append({"original": "", "rus": "", "note": "", "timestamp": time.time()})
        self._mark_changed(structure_changed=True)
        self.search_edit.clear()
        self._render()
        source_index = self._table_model.index(index, 0)
        proxy_index = self._filter_model.mapFromSource(source_index)
        if proxy_index.isValid():
            self.table.setCurrentIndex(proxy_index)
            self.table.edit(proxy_index)

    def _delete_index(self, index: int) -> None:
        # Удаляет одну запись manager state с возможностью undo.
        if not 0 <= int(index) < len(self._glossary):
            return
        real_index = int(index)
        self._push_history(("delete", real_index, dict(self._glossary[real_index])))
        del self._glossary[real_index]
        self._render()
        self._mark_changed(structure_changed=True)

    def _remove_exact_duplicates(self) -> None:
        # Удаляет только полные дубли original/rus/note, не решая семантические конфликты автоматически.
        seen = set()
        new_items = []
        removed_items: list[tuple[int, dict]] = []
        for index, item in enumerate(self._glossary):
            key = tuple(str(item.get(field) or "") for field in _GLOSSARY_KEYS)
            if key in seen:
                removed_items.append((index, dict(item)))
                continue
            seen.add(key)
            new_items.append(item)
        if not removed_items:
            QMessageBox.information(self, "Анализ", "Точных дублей не найдено")
            return
        self._push_history(("dedupe", tuple(removed_items)))
        self._glossary[:] = new_items
        self._render()
        self._mark_changed(structure_changed=True)
        QMessageBox.information(self, "Анализ", f"Удалено точных дублей: {len(removed_items)}")

    def _undo(self) -> None:
        # Применяет обратную дельту последней операции; размер undo больше не зависит от размера глоссария.
        if not self._history:
            return
        action = self._history.pop()
        kind = action[0]
        if kind == "edit":
            _, index, key, old_value = action
            if 0 <= index < len(self._glossary):
                self._glossary[index][key] = old_value
        elif kind == "add":
            _, index = action
            if 0 <= index < len(self._glossary):
                del self._glossary[index]
        elif kind == "delete":
            _, index, old_item = action
            self._glossary.insert(max(0, min(index, len(self._glossary))), dict(old_item))
        elif kind == "dedupe":
            _, removed_items = action
            for index, old_item in removed_items:
                self._glossary.insert(max(0, min(index, len(self._glossary))), dict(old_item))
        structure_changed = kind in {"add", "delete", "dedupe"} or (kind == "edit" and action[2] == "original")
        self._update_history_ui()
        self._render()
        self._mark_changed(structure_changed=structure_changed)

    def _analyze(self, *, force: bool = False) -> None:
        # Debounced analysis: rus/note правки не запускают повторно дорогие original-only анализаторы.
        if not force and self._last_analyzed_revision == self._analysis_revision:
            return
        if self._analysis_timer.isActive():
            self._analysis_timer.stop()
        _, direct = self._logic.find_direct_conflicts(self._glossary)
        reverse = self._logic.find_reverse_issues(self._glossary)
        if force or self._last_structure_revision != self._structure_revision:
            overlaps, _ = self._logic.find_overlap_groups(self._glossary)
            patterns = self._logic.analyze_patterns_for_ui(self._glossary, min_group_size=2)
            self._overlap_count = len(overlaps)
            self._pattern_count = len(patterns)
            self._last_structure_revision = self._structure_revision
        self._last_analyzed_revision = self._analysis_revision
        self.direct_label.setText(f"Прямые конфликты: {len(direct)}")
        self.reverse_label.setText(f"Обратные конфликты: {len(reverse)}")
        self.overlap_label.setText(f"Наложения: {self._overlap_count}")
        self.pattern_label.setText(f"Общие паттерны: {self._pattern_count}")

    def get_glossary(self) -> list[dict]:
        # Возвращает manager result без пустых original и без ссылок на внутреннее состояние.
        return _normalize_glossary(self._glossary)


class ProjectGlossaryWidget(QWidget):
    save_requested = pyqtSignal(object)
    reload_requested = pyqtSignal()
    generate_requested = pyqtSignal()
    generate_new_requested = pyqtSignal()
    stop_requested = pyqtSignal()

    def __init__(self, parent=None):
        # Создаёт встроенный application-style glossary workspace с пагинацией и project actions.
        super().__init__(parent)
        self._full_glossary_data: list[dict] = []
        self.items_per_page = 100
        self.current_page = 0
        self._sort_column = 0
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._dirty = False
        self._busy = False
        self._build_ui()

    @property
    def total_pages(self) -> int:
        # Возвращает минимум одну страницу, как в старом GlossaryWidget.
        total = len(self._full_glossary_data)
        return max(1, (total + self.items_per_page - 1) // self.items_per_page)

    def _build_ui(self) -> None:
        # Строит таблицу, existing pagination и панели Add/Remove/Import/Manager/AI generation.
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        status_row = QHBoxLayout()
        self.status_label = QLabel("Глоссарий проекта: не загружен")
        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet("font-weight: bold;")
        status_row.addWidget(self.status_label)
        status_row.addStretch(1)
        status_row.addWidget(self.dirty_label)
        root.addLayout(status_row)

        self.table = QTableView()
        self._page_model = _ProjectGlossaryPageModel(self._commit_page_edit, self)
        self.table.setModel(self._page_model)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setWordWrap(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        header = self.table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(self._sort_column, self._sort_order)
        header.sectionClicked.connect(self._sort_by_column)
        root.addWidget(self.table, 1)

        pagination = QHBoxLayout()
        self.first_page_button = QPushButton("<< В начало")
        self.prev_page_button = QPushButton("< Назад")
        self.page_info_label = QLabel("Страница 1 / 1")
        self.page_info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.next_page_button = QPushButton("Вперед >")
        self.last_page_button = QPushButton("В конец >>")
        self.first_page_button.clicked.connect(lambda: self._set_page(0))
        self.prev_page_button.clicked.connect(lambda: self._set_page(self.current_page - 1))
        self.next_page_button.clicked.connect(lambda: self._set_page(self.current_page + 1))
        self.last_page_button.clicked.connect(lambda: self._set_page(self.total_pages - 1))
        pagination.addStretch(1)
        pagination.addWidget(self.first_page_button)
        pagination.addWidget(self.prev_page_button)
        pagination.addWidget(self.page_info_label)
        pagination.addWidget(self.next_page_button)
        pagination.addWidget(self.last_page_button)
        pagination.addStretch(1)
        root.addLayout(pagination)

        actions = QHBoxLayout()
        self.add_button = QPushButton("➕ Добавить")
        self.remove_button = QPushButton("➖ Удалить")
        self.save_button = QPushButton("💾 Сохранить в проект")
        self.reload_button = QPushButton("↻ Перечитать")
        self.import_button = QPushButton("Импорт…")
        self.export_button = QPushButton("Экспорт…")
        self.manager_button = QPushButton("🛠️ Менеджер…")
        self.generate_new_button = QPushButton("✨ Обновить по новым главам")
        self.generate_button = QPushButton("✨ Генерация AI…")
        self.stop_button = QPushButton("❌ Прервать")
        self.stop_button.setEnabled(False)
        self.add_button.clicked.connect(self._add_row)
        self.remove_button.clicked.connect(self._remove_selected_rows)
        self.save_button.clicked.connect(self._request_save)
        self.reload_button.clicked.connect(self.reload_requested.emit)
        self.import_button.clicked.connect(self._import_file)
        self.export_button.clicked.connect(self._export_file)
        self.manager_button.clicked.connect(self._open_manager)
        self.generate_new_button.clicked.connect(self.generate_new_requested.emit)
        self.generate_button.clicked.connect(self.generate_requested.emit)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        actions.addWidget(self.add_button)
        actions.addWidget(self.remove_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.reload_button)
        actions.addStretch(1)
        actions.addWidget(self.import_button)
        actions.addWidget(self.export_button)
        actions.addWidget(self.manager_button)
        actions.addWidget(self.generate_new_button)
        actions.addWidget(self.generate_button)
        actions.addWidget(self.stop_button)
        root.addLayout(actions)

    def set_glossary(self, glossary: object) -> None:
        # Загружает project glossary как независимый compatible snapshot и сбрасывает dirty state.
        self._full_glossary_data = _normalize_glossary(glossary)
        self.current_page = min(self.current_page, self.total_pages - 1)
        self._dirty = False
        self._render_page()
        self._update_status()

    def get_glossary(self) -> list[dict]:
        # Возвращает полный project glossary независимо от текущей страницы.
        return [dict(item) for item in self._full_glossary_data if item.get("original")]

    def set_busy(self, busy: bool) -> None:
        # Блокирует destructive glossary actions на время активной Gemini session, сохраняя просмотр.
        self._busy = bool(busy)
        enabled = not self._busy
        for widget in (
            self.add_button, self.remove_button, self.save_button, self.reload_button,
            self.import_button, self.manager_button, self.generate_new_button, self.generate_button,
        ):
            widget.setEnabled(enabled)
        self.stop_button.setEnabled(self._busy)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
            if enabled else QAbstractItemView.EditTrigger.NoEditTriggers
        )

    def mark_saved(self) -> None:
        # Сбрасывает dirty marker после подтверждённого durable save владельцем карточки.
        self._dirty = False
        self._update_status()

    def _set_dirty(self) -> None:
        # Помечает локальный glossary snapshot изменённым до явного project save.
        self._dirty = True
        self._update_status()

    def _update_status(self) -> None:
        # Показывает число терминов и наличие несохранённых правок без чтения диска из UI.
        self.status_label.setText(f"Глоссарий проекта: {len(self.get_glossary())} терминов")
        self.dirty_label.setText("Есть несохранённые изменения" if self._dirty else "")

    def _ordered_glossary_indices(self) -> list[int]:
        # Возвращает полный порядок строк для текущего столбца, оставляя пустые значения внизу.
        key = _GLOSSARY_KEYS[self._sort_column]
        filled: list[tuple[str, int]] = []
        empty: list[int] = []
        for index, item in enumerate(self._full_glossary_data):
            value = str(item.get(key) or "").strip()
            if value:
                filled.append((value.casefold(), index))
            else:
                empty.append(index)
        filled.sort(key=lambda pair: (pair[0], pair[1]), reverse=self._sort_order == Qt.SortOrder.DescendingOrder)
        return [index for _, index in filled] + empty

    def _sort_by_column(self, column: int) -> None:
        # Переключает сортировку по клику заголовка и всегда начинает новый столбец по возрастанию.
        selected = int(column)
        if not 0 <= selected < len(_GLOSSARY_KEYS):
            return
        if selected == self._sort_column:
            self._sort_order = (
                Qt.SortOrder.DescendingOrder
                if self._sort_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            self._sort_column = selected
            self._sort_order = Qt.SortOrder.AscendingOrder
        self.current_page = 0
        self.table.horizontalHeader().setSortIndicator(self._sort_column, self._sort_order)
        self._render_page()

    def _render_page(self) -> None:
        # Показывает текущую страницу глобально отсортированного glossary без изменения порядка хранения.
        ordered = self._ordered_glossary_indices()
        start = self.current_page * self.items_per_page
        row_indices = ordered[start:start + self.items_per_page]
        page = [self._full_glossary_data[index] for index in row_indices]
        self._page_model.set_page(page, row_indices)
        self._update_pagination()

    def _commit_page_edit(self, real_index: int, key: str, value: str) -> bool:
        if not 0 <= int(real_index) < len(self._full_glossary_data):
            return False
        if self._full_glossary_data[int(real_index)].get(key) == value:
            return False
        self._full_glossary_data[int(real_index)][key] = value
        self._set_dirty()
        return True

    def _update_pagination(self) -> None:
        # Синхронизирует existing pagination buttons с текущим page index и числом записей.
        self.page_info_label.setText(
            f"Страница {self.current_page + 1} / {self.total_pages} (Всего: {len(self._full_glossary_data)})"
        )
        self.first_page_button.setEnabled(self.current_page > 0)
        self.prev_page_button.setEnabled(self.current_page > 0)
        self.next_page_button.setEnabled(self.current_page < self.total_pages - 1)
        self.last_page_button.setEnabled(self.current_page < self.total_pages - 1)

    def _set_page(self, page: int) -> None:
        # Переходит на допустимую glossary page без изменения полного списка.
        self.current_page = max(0, min(self.total_pages - 1, int(page)))
        self._render_page()

    def _add_row(self) -> None:
        # Добавляет пустой термин и открывает его на последней странице, не нарушая текущую сортировку данных.
        real_index = len(self._full_glossary_data)
        self._full_glossary_data.append({"original": "", "rus": "", "note": "", "timestamp": time.time()})
        self.current_page = self.total_pages - 1
        self._set_dirty()
        self._render_page()
        for row in range(self._page_model.rowCount()):
            model_index = self._page_model.index(row, 0)
            if self._page_model.data(model_index, Qt.ItemDataRole.UserRole) != real_index:
                continue
            self.table.selectRow(row)
            self.table.setCurrentIndex(model_index)
            self.table.edit(model_index)
            break

    def _remove_selected_rows(self) -> None:
        # Удаляет выделенные строки по реальным индексам, поэтому визуальная сортировка не удаляет чужой термин.
        rows = {index.row() for index in self.table.selectedIndexes()}
        real_indices = set()
        for row in rows:
            model_index = self._page_model.index(row, 0)
            real_index = self._page_model.data(model_index, Qt.ItemDataRole.UserRole)
            if isinstance(real_index, int):
                real_indices.add(real_index)
        if not real_indices:
            return
        for real_index in sorted(real_indices, reverse=True):
            if 0 <= real_index < len(self._full_glossary_data):
                del self._full_glossary_data[real_index]
        self.current_page = min(self.current_page, self.total_pages - 1)
        self._set_dirty()
        self._render_page()

    def _request_save(self) -> None:
        # Передаёт полный glossary владельцу карточки для atomic project-manager + SQLite save.
        self.save_requested.emit(self.get_glossary())

    def _import_file(self) -> None:
        # Импортирует JSON/TXT и предлагает четыре режима объединения подсистемы глоссария.
        path, _ = QFileDialog.getOpenFileName(
            self, "Загрузить глоссарий", "", "Глоссарии (*.json *.txt);;JSON (*.json);;Text (*.txt)"
        )
        if not path:
            return
        try:
            imported = _parse_glossary_text(Path(path).read_text(encoding="utf-8"))
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка импорта", str(exc))
            return
        if not imported:
            QMessageBox.information(self, "Импорт", "Не удалось извлечь ни одного термина")
            return
        mode = "replace"
        if self.get_glossary():
            dialog = GlossaryImportModeDialog(self)
            if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.mode:
                return
            mode = dialog.mode
        self._full_glossary_data = _merge_glossaries(self.get_glossary(), imported, mode)
        self.current_page = 0
        self._set_dirty()
        self._render_page()
        # Импорт из старого проекта должен сразу стать durable project glossary:
        # preflight перевода читает project_glossary.json/SQLite, а не временную таблицу UI.
        self._request_save()
        if self._dirty:
            message = (
                f"Импортировано записей: {len(imported)}.\n"
                "Автосохранение не подтверждено — глоссарий оставлен как несохранённый."
            )
        else:
            message = f"Импортировано и сохранено в проект: {len(imported)} записей"
        QMessageBox.information(self, "Импорт", message)

    def _export_file(self) -> None:
        # Экспортирует текущий full glossary в compatible JSON либо таб-разделённый TXT.
        path, selected_filter = QFileDialog.getSaveFileName(
            self, "Экспорт глоссария", "project_glossary.json", "JSON (*.json);;Text (*.txt)"
        )
        if not path:
            return
        target = Path(path)
        try:
            if "Text" in selected_filter or target.suffix.lower() == ".txt":
                lines = [f"{item['original']}\t{item['rus']}\t{item['note']}" for item in self.get_glossary()]
                target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            else:
                target.write_text(json.dumps(self.get_glossary(), ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка экспорта", str(exc))

    def _open_manager(self) -> None:
        # Открывает application-style manager child и принимает его snapshot только по кнопке применения.
        dialog = GlossaryManagerDialog(self.get_glossary(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._full_glossary_data = dialog.get_glossary()
        self.current_page = 0
        self._set_dirty()
        self._render_page()
