"""Two-step review for reuploading already-published Rulate chapters from a file."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QInputDialog,
    QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from full_cycle_app.ui.preferences import ui_preferences
from full_cycle_app.publishing.file_reupload import (
    build_file_new_publish_rows, build_file_reupload_pairs, trailing_unmatched_file_positions,
)


class FileReuploadSelectionDialog(QDialog):
    """Choose parsed file chapters, preserving the file order and editable titles."""

    def __init__(self, *, candidates: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Перевыкладка — выберите главы из файла")
        self.resize(1000, 680)
        self._candidates = [dict(item) for item in candidates]
        self._selected: list[dict] = []
        root = QVBoxLayout(self)
        hint = QLabel(
            "Отметьте главы, которые заменят выбранные главы Rulate. "
            "Можно исправить название двойным щелчком. Номера глав НЕ влияют на сопоставление."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.table = QTableWidget(len(self._candidates), 5)
        self.table.setHorizontalHeaderLabels(["Выбрать", "№ в файле", "Новое название на Rulate", "Символов", "Файл"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(4, 165)
        for row, chapter in enumerate(self._candidates):
            checkbox = QTableWidgetItem("")
            checkbox.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            checkbox.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(row, 0, checkbox)
            self._readonly(row, 1, str(int(chapter.get("chapter_index") or row + 1)))
            self.table.setItem(row, 2, QTableWidgetItem(str(chapter.get("chapter_title") or "")))
            self._readonly(row, 3, str(len(str(chapter.get("translated_text") or ""))))
            self._readonly(row, 4, str(chapter.get("origin") or ""))
        root.addWidget(self.table, 3)
        controls = QHBoxLayout()
        mark_all = QPushButton("Выбрать все")
        mark_none = QPushButton("Снять выделение")
        mark_all.clicked.connect(lambda: self._set_all(True))
        mark_none.clicked.connect(lambda: self._set_all(False))
        controls.addWidget(mark_all)
        controls.addWidget(mark_none)
        controls.addStretch(1)
        root.addLayout(controls)
        root.addWidget(QLabel("Предпросмотр текста:"))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        root.addWidget(self.preview, 1)
        self.summary = QLabel()
        root.addWidget(self.summary)
        self.table.itemSelectionChanged.connect(self._show_preview)
        self.table.itemChanged.connect(lambda _item: self._update_summary())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("К сопоставлению")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        if self._candidates:
            self.table.selectRow(0)
        self._update_summary()

    def _readonly(self, row: int, column: int, value: str) -> None:
        item = QTableWidgetItem(value)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table.setItem(row, column, item)

    def _set_all(self, checked: bool) -> None:
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._update_summary()

    def _update_summary(self) -> None:
        total = sum(
            self.table.item(row, 0).checkState() == Qt.CheckState.Checked
            for row in range(self.table.rowCount())
        )
        self.summary.setText(f"Выбрано из файла: {total} / {len(self._candidates)}")

    def _show_preview(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._candidates)):
            self.preview.clear()
            return
        body = str(self._candidates[row].get("translated_text") or "")
        self.preview.setPlainText(body[:6000] + ("\n\n…" if len(body) > 6000 else ""))

    def accept(self) -> None:
        selected: list[dict] = []
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            title = str(self.table.item(row, 2).text() or "").strip()
            if not title:
                QMessageBox.warning(self, "Перевыкладка", f"В строке {row + 1} отсутствует название главы")
                return
            candidate = dict(self._candidates[row])
            candidate["chapter_title"] = title
            if not str(candidate.get("translated_text") or "").strip():
                QMessageBox.warning(self, "Перевыкладка", f"В строке {row + 1} пустой текст")
                return
            selected.append(candidate)
        if not selected:
            QMessageBox.warning(self, "Перевыкладка", "Выберите хотя бы одну главу из файла")
            return
        self._selected = selected
        super().accept()

    def selected_chapters(self) -> list[dict]:
        return [dict(candidate) for candidate in self._selected]


class FileNewChapterSelectionDialog(QDialog):
    """Explicitly choose which unmapped file chapters to CREATE on Rulate."""

    def __init__(self, *, file_chapters: list[dict], assignments: list[int | None],
                 selected_positions: list[int], settings: dict[int, tuple[bool, bool]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Перевыкладка + сверх — новые главы")
        self.resize(1020, 620)
        self._file = [dict(row) for row in file_chapters]
        self._assignments = list(assignments)
        used = {value for value in assignments if value is not None}
        self._available = [index for index in range(len(file_chapters)) if index not in used]
        self._selected: list[int] = []
        self._settings: dict[int, tuple[bool, bool]] = {}
        root = QVBoxLayout(self)
        title = QLabel(
            "Это НОВЫЕ главы, а не замена существующих. По умолчанию выбраны лишь главы "
            "после последней сопоставленной; пропущенные в середине не публикуются автоматически. "
            "Каждой главе можно отдельно задать платность и отложенную публикацию."
        )
        title.setWordWrap(True)
        root.addWidget(title)
        self.table = QTableWidget(len(self._available), 6)
        self.table.setHorizontalHeaderLabels(["Выложить", "№ в файле", "Новая глава на Rulate", "Символов", "Платная", "Отложенная"])
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in (0, 1, 3, 4, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        active = set(selected_positions)
        for row, position in enumerate(self._available):
            chapter = self._file[position]
            for col, value in ((0, ""), (1, str(position + 1)),
                               (2, str(chapter.get("chapter_title") or "")),
                               (3, str(len(str(chapter.get("translated_text") or "")))),
                               (4, ""), (5, "")):
                item = QTableWidgetItem(value)
                flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                if col in (0, 4, 5):
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                    state = (position in active if col == 0 else
                             settings.get(position, (True, True))[col - 4])
                    item.setCheckState(Qt.CheckState.Checked if state else Qt.CheckState.Unchecked)
                item.setFlags(flags)
                self.table.setItem(row, col, item)
        root.addWidget(self.table, 2)
        root.addWidget(QLabel("Предпросмотр будущей новой главы:"))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        root.addWidget(self.preview, 1)
        self.table.itemSelectionChanged.connect(self._show_preview)
        if self._available:
            self.table.selectRow(0)
        buttons = QHBoxLayout()
        choose_all = QPushButton("Выбрать все оставшиеся")
        choose_tail = QPushButton("Только главы после сопоставленных")
        choose_none = QPushButton("Снять выделение")
        choose_all.clicked.connect(lambda: self._mark([i for i in self._available]))
        choose_tail.clicked.connect(lambda: self._mark(trailing_unmatched_file_positions(len(self._file), self._assignments)))
        choose_none.clicked.connect(lambda: self._mark([]))
        for button in (choose_all, choose_tail, choose_none):
            buttons.addWidget(button)
        buttons.addStretch(1)
        root.addLayout(buttons)
        self.summary = QLabel()
        root.addWidget(self.summary)
        self.table.itemChanged.connect(lambda _item: self._update_summary())
        dialog_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        dialog_buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Применить выбор")
        dialog_buttons.accepted.connect(self.accept)
        dialog_buttons.rejected.connect(self.reject)
        root.addWidget(dialog_buttons)
        self._update_summary()

    def _show_preview(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._available)):
            self.preview.clear()
            return
        text = str(self._file[self._available[row]].get("translated_text") or "")
        self.preview.setPlainText(text[:6000] + ("\n\n…" if len(text) > 6000 else ""))

    def _mark(self, positions: list[int]) -> None:
        active = set(positions)
        self.table.blockSignals(True)
        try:
            for row, position in enumerate(self._available):
                self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if position in active else Qt.CheckState.Unchecked)
        finally:
            self.table.blockSignals(False)
        self._update_summary()

    def _update_summary(self) -> None:
        selected = sum(self.table.item(row, 0).checkState() == Qt.CheckState.Checked
                       for row in range(self.table.rowCount()))
        self.summary.setText(f"Новых глав к созданию: {selected} из {len(self._available)}. "
                             "Платность/отложка действуют только для новых глав.")

    def accept(self) -> None:
        selected: list[int] = []
        settings: dict[int, tuple[bool, bool]] = {}
        for row, position in enumerate(self._available):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            selected.append(position)
            settings[position] = (
                self.table.item(row, 4).checkState() == Qt.CheckState.Checked,
                self.table.item(row, 5).checkState() == Qt.CheckState.Checked,
            )
        try:
            build_file_new_publish_rows(self._file, self._assignments, selected, options=settings)
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Новые главы", str(exc))
            return
        self._selected, self._settings = selected, settings
        super().accept()

    def result_selection(self) -> tuple[list[int], dict[int, tuple[bool, bool]]]:
        return list(self._selected), dict(self._settings)


class FileReuploadMappingDialog(QDialog):
    """One row per target, using an on-demand picker instead of O(N²) comboboxes."""

    def __init__(self, *, rulate_chapters: list[dict], file_chapters: list[dict],
                 delay_sec: float = 0.5, ads_free: bool = True,
                 ads_paid: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Перевыкладка — сопоставление 1:1 + новые главы")
        self.resize(1100, 700)
        self._remote = [dict(item) for item in rulate_chapters]
        self._file = [dict(item) for item in file_chapters]
        self._pairs: list[dict] = []
        self._new_chapters: list[dict] = []
        self._new_customized = False
        self._new_positions: list[int] = []
        self._new_settings: dict[int, tuple[bool, bool]] = {}
        self._positions: list[int | None] = [
            row if row < len(self._file) else None for row in range(len(self._remote))
        ]
        root = QVBoxLayout(self)
        hint = QLabel(
            "Первая выделенная глава Rulate → первая выбранная из файла; вторая → вторая. "
            "Номера и названия не участвуют в сопоставлении. "
            "Название И текст на Rulate будут заменены; ID, место в оглавлении и настройки доступа сохранятся. "
            "Дважды щёлкните по главе справа, чтобы изменить пару. "
            "Главы после последней пары можно ВЫЛОЖИТЬ КАК НОВЫЕ отдельным шагом."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.table = QTableWidget(len(self._remote), 4)
        self.table.setHorizontalHeaderLabels(["Глава на Rulate (была)", "Rulate ID", "Глава из файла (станет)", "Символов"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in (0, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (1, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for row, target in enumerate(self._remote):
            self._readonly(row, 0, str(target.get("chapter_title") or ""))
            self._readonly(row, 1, str(target.get("rulate_chapter_id") or ""))
            self._readonly(row, 2, "")
            self._readonly(row, 3, "")
            self._render_row(row)
        root.addWidget(self.table, 3)
        controls = QHBoxLayout()
        reset = QPushButton("Сопоставить заново по порядку 1:1")
        reset.clicked.connect(self._reset_pairs)
        controls.addWidget(reset)
        choose = QPushButton("Изменить пару")
        choose.clicked.connect(self._choose_current)
        controls.addWidget(choose)
        skip = QPushButton("Пропустить выбранную строку")
        skip.clicked.connect(self._skip_current)
        controls.addWidget(skip)
        controls.addStretch(1)
        root.addLayout(controls)
        extra_controls = QHBoxLayout()
        self.publish_extras = QCheckBox("Опубликовать лишние главы из файла как НОВЫЕ (после замен)")
        self.publish_extras.setChecked(False)  # Never silently create new remote chapters.
        self.publish_extras.toggled.connect(lambda _checked: self._update_summary())
        extra_controls.addWidget(self.publish_extras)
        self.configure_extras = QPushButton("Выбрать новые главы и параметры…")
        self.configure_extras.clicked.connect(self._choose_extras)
        extra_controls.addWidget(self.configure_extras)
        extra_controls.addStretch(1)
        root.addLayout(extra_controls)
        pause_controls = QHBoxLayout()
        pause_controls.addWidget(QLabel("Пауза между главами:"))
        self.reupload_delay_spin = QDoubleSpinBox()
        self.reupload_delay_spin.setRange(0.0, 60.0)
        self.reupload_delay_spin.setDecimals(1)
        self.reupload_delay_spin.setSingleStep(0.1)
        saved_delay = ui_preferences.get_float("project_card.reupload.delay_sec", delay_sec)
        self.reupload_delay_spin.setValue(max(0.0, min(60.0, saved_delay)))
        self.reupload_delay_spin.setSuffix(" с")
        self.reupload_delay_spin.setToolTip(
            "Пауза между обработкой глав при замене и при публикации новых глав из файла."
        )
        pause_controls.addWidget(self.reupload_delay_spin)
        pause_controls.addStretch(1)
        root.addLayout(pause_controls)
        ad_controls = QHBoxLayout()
        ad_controls.addWidget(QLabel("Реклама:"))
        self.reupload_ads_free_check = QCheckBox("в бесплатные")
        self.reupload_ads_free_check.setChecked(
            ui_preferences.get_bool("project_card.reupload.ads_free", ads_free)
        )
        self.reupload_ads_paid_check = QCheckBox("в платные")
        self.reupload_ads_paid_check.setChecked(
            ui_preferences.get_bool("project_card.reupload.ads_paid", ads_paid)
        )
        for checkbox in (self.reupload_ads_free_check, self.reupload_ads_paid_check):
            checkbox.setToolTip(
                "После перевыкладки добавить или обновить рекламный фрагмент "
                "в главах соответствующего типа. Если выключено, существующую рекламу не меняем."
            )
            ad_controls.addWidget(checkbox)
        ad_controls.addStretch(1)
        root.addLayout(ad_controls)
        root.addWidget(QLabel("Предпросмотр текста главы из файла:"))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        root.addWidget(self.preview, 1)
        self.summary = QLabel()
        root.addWidget(self.summary)
        self.table.itemSelectionChanged.connect(self._update_preview)
        self.table.cellDoubleClicked.connect(self._cell_double_clicked)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Проверить и перевыложить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        if self._remote:
            self.table.selectRow(0)
        self._update_summary()

    def _readonly(self, row: int, column: int, value: str) -> None:
        item = QTableWidgetItem(value)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table.setItem(row, column, item)

    def _render_row(self, row: int) -> None:
        position = self._positions[row]
        if position is None:
            label, chars = "— Пропустить —", "—"
        else:
            source = self._file[position]
            label = f"{position + 1}. {source.get('chapter_title') or '(без названия)'}"
            chars = str(len(str(source.get("translated_text") or "")))
        self.table.item(row, 2).setText(label)
        self.table.item(row, 3).setText(chars)

    def _reset_pairs(self) -> None:
        for row in range(len(self._positions)):
            self._positions[row] = row if row < len(self._file) else None
            self._render_row(row)
        self._update_summary()

    def _cell_double_clicked(self, row: int, column: int) -> None:
        if column == 2:
            self._choose_row(row)

    def _choose_current(self) -> None:
        self._choose_row(self.table.currentRow())

    def _choose_row(self, row: int) -> None:
        if not (0 <= row < len(self._positions)):
            return
        options = ["— Пропустить (не заменять) —"] + [
            f"{position + 1}. {source.get('chapter_title') or '(без названия)'}"
            for position, source in enumerate(self._file)
        ]
        current = self._positions[row]
        label, accepted = QInputDialog.getItem(
            self, "Сопоставить главу", "Выберите главу из файла:",
            options, (current + 1) if current is not None else 0, False,
        )
        if not accepted:
            return
        selected_index = options.index(label)
        self._positions[row] = selected_index - 1 if selected_index > 0 else None
        self._render_row(row)
        self._update_summary()

    def _skip_current(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._positions):
            self._positions[row] = None
            self._render_row(row)
            self._update_summary()

    def _new_selection(self) -> list[int]:
        assigned = set(position for position in self._positions if position is not None)
        if self._new_customized:
            return [index for index in self._new_positions if index not in assigned]
        return trailing_unmatched_file_positions(len(self._file), self._positions)

    def _choose_extras(self) -> None:
        defaults = self._new_selection()
        dialog = FileNewChapterSelectionDialog(
            file_chapters=self._file, assignments=self._positions,
            selected_positions=defaults, settings=self._new_settings, parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._new_positions, self._new_settings = dialog.result_selection()
        self._new_customized = True
        self.publish_extras.setChecked(bool(self._new_positions))
        self._update_summary()

    def _update_summary(self) -> None:
        selected = [position for position in self._positions if position is not None]
        duplicates = len(selected) - len(set(selected))
        unused = len(self._file) - len(set(selected))
        to_create = len(self._new_selection()) if self.publish_extras.isChecked() else 0
        self.summary.setText(
            f"Будет заменено: {len(selected)} / {len(self._remote)} · "
            f"будет создано новых: {to_create} · "
            f"глав файла пропущено: {unused - to_create} · повторных назначений: {duplicates}"
        )
        self._update_preview()

    def _update_preview(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._positions)):
            self.preview.clear()
            return
        position = self._positions[row]
        if position is None:
            self.preview.clear()
            return
        body = str(self._file[position].get("translated_text") or "")
        self.preview.setPlainText(body[:6000] + ("\n\n…" if len(body) > 6000 else ""))

    def accept(self) -> None:
        try:
            self._pairs = build_file_reupload_pairs(self._remote, self._file, self._positions)
            indexes = self._new_selection() if self.publish_extras.isChecked() else []
            self._new_chapters = build_file_new_publish_rows(
                self._file, self._positions, indexes, options=self._new_settings,
            )
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Проверьте сопоставление", str(exc))
            return
        ui_preferences.update({
            "project_card.reupload.delay_sec": float(self.reupload_delay_spin.value()),
            "project_card.reupload.ads_free": self.reupload_ads_free_check.isChecked(),
            "project_card.reupload.ads_paid": self.reupload_ads_paid_check.isChecked(),
        })
        super().accept()

    def confirmed_delay_sec(self) -> float:
        return float(self.reupload_delay_spin.value())

    def confirmed_ad_options(self) -> tuple[bool, bool]:
        return (bool(self.reupload_ads_free_check.isChecked()),
                bool(self.reupload_ads_paid_check.isChecked()))

    def confirmed_pairs(self) -> list[dict]:
        return [dict(row) for row in self._pairs]

    def confirmed_new_chapters(self) -> list[dict]:
        return [dict(row) for row in self._new_chapters]
