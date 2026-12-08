from __future__ import annotations

import sqlite3

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from full_cycle_app.advertising.policy import ad_pool_reason


class AdPoolDialog(QDialog):
    """A local draft of the account pool, committed only by Save."""

    def __init__(self, *, project_store, account_id: int, draft: dict | None = None, parent=None):
        super().__init__(parent)
        self._store = project_store
        self._account_id = account_id
        self._settings = self._store.get_account_ad_settings(account_id)
        self._originals = {row["id"]: row for row in self._store.list_account_ad_pool_projects(account_id)}
        self._rows = sorted(self._originals.values(), key=lambda row: row["rulate_book_id"], reverse=True)
        self.setWindowTitle("Реклама в главах — пул аккаунта")
        self.resize(1100, 650)
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Рекламировать:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Все книги", "all")
        self.mode_combo.addItem("Новые книги", "new")
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(self._settings["ads_pool_mode"])))
        controls.addWidget(self.mode_combo)
        controls.addWidget(QLabel("ID книги на Rulate от:"))
        self.min_id_spin = QSpinBox()
        self.min_id_spin.setRange(0, 2_147_483_647)
        self.min_id_spin.setSpecialValueText("Только тег «новая»")
        self.min_id_spin.setValue(self._settings["ads_new_min_book_id"])
        self.min_id_spin.setMinimumWidth(190)
        controls.addWidget(self.min_id_spin)
        controls.addStretch()
        root.addLayout(controls)
        help_label = QLabel(
            "Новые книги: ID на Rulate от указанного включительно ИЛИ тег «новая». "
            "«Убрать из новых» имеет приоритет над ID и тегом. Книги без обложки ждут её сбора.\n"
            "Настройки действуют на публикацию и обновление рекламы во всех книгах этого аккаунта. "
            "В собственной главе книга не рекламируется."
        )
        help_label.setWordWrap(True)
        root.addWidget(help_label)
        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по ID, полному или короткому названию")
        search_row.addWidget(self.search_edit, 1)
        self.only_pool_check = QCheckBox("Только состав пула")
        search_row.addWidget(self.only_pool_check)
        root.addLayout(search_row)
        self.table = QTableWidget(len(self._rows), 6)
        self.table.setHorizontalHeaderLabels([
            "ID Rulate", "Книга", "Короткое название для рекламы", "Новая", "Убрать из новых", "В текущем пуле",
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for row_index, original in enumerate(self._rows):
            row = dict(original)
            if draft and int(draft.get("id") or 0) == row["id"]:
                row.update(draft)
            for column, value in enumerate((row["rulate_book_id"], row["title_ru"], row["ad_title"], "", "", "")):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                if column != 2:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column in (3, 4):
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    key = "ads_is_new" if column == 3 else "ads_new_excluded"
                    item.setCheckState(Qt.CheckState.Checked if row[key] else Qt.CheckState.Unchecked)
                if column == 2:
                    item.setToolTip("Двойной клик для правки. Пустое поле — полное название книги.")
                elif column in (1, 3, 4):
                    item.setToolTip(str(row["title_ru"]) if column == 1 else (
                        "Добавляет книгу в новые независимо от её ID."
                        if column == 3 else "Исключает только из режима «Новые книги», даже при наличии тега."
                    ))
                self.table.setItem(row_index, column, item)
        root.addWidget(self.table, 1)
        actions = QHBoxLayout()
        for label, column, checked in (
            ("Убрать выбранные из новых", 4, True),
            ("Вернуть выбранные в новые", 4, False),
            ("Поставить тег «новая»", 3, True),
            ("Снять тег", 3, False),
        ):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, col=column, value=checked: self._set_selected(col, value))
            actions.addWidget(button)
        root.addLayout(actions)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)
        note = QLabel("Изменения сохраняются кнопкой ниже. Старые вставки обновляются отдельно кнопкой «Добавить/обновить».")
        note.setWordWrap(True)
        root.addWidget(note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)
        self.mode_combo.currentIndexChanged.connect(self._refresh_preview)
        self.min_id_spin.valueChanged.connect(self._refresh_preview)
        self.search_edit.textChanged.connect(self._refresh_preview)
        self.only_pool_check.toggled.connect(self._refresh_preview)
        self.table.itemChanged.connect(self._refresh_preview)
        self._refresh_preview()

    def _draft_row(self, index: int) -> dict:
        return {
            **self._rows[index],
            "ad_title": self.table.item(index, 2).text().strip(),
            "ads_is_new": int(self.table.item(index, 3).checkState() == Qt.CheckState.Checked),
            "ads_new_excluded": int(self.table.item(index, 4).checkState() == Qt.CheckState.Checked),
        }

    def _set_selected(self, column: int, checked: bool) -> None:
        self.table.blockSignals(True)
        try:
            for index in self.table.selectionModel().selectedRows():
                if not self.table.isRowHidden(index.row()):
                    self.table.item(index.row(), column).setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                    )
        finally:
            self.table.blockSignals(False)
        self._refresh_preview()

    def _refresh_preview(self, *_args) -> None:
        mode = str(self.mode_combo.currentData())
        minimum = self.min_id_spin.value()
        self.min_id_spin.setEnabled(mode == "new")
        query = self.search_edit.text().strip().casefold()
        ready = waiting = 0
        self.table.blockSignals(True)
        try:
            for index in range(len(self._rows)):
                row = self._draft_row(index)
                reason = ad_pool_reason(row, mode=mode, min_book_id=minimum)
                member = not ad_pool_reason(row, mode=mode, min_book_id=minimum, require_cover=False)
                ready += int(not reason)
                waiting += int(member and bool(reason))
                item = self.table.item(index, 5)
                item.setText(reason or "В пуле")
                item.setToolTip(reason or "Готова к рекламе в других книгах аккаунта")
                item.setForeground(QColor("#9a6700") if member and reason else QColor("#137333") if not reason else QColor("#666666"))
                haystack = f'{row["rulate_book_id"]} {row["title_ru"]} {row["ad_title"]}'.casefold()
                self.table.setRowHidden(index, (bool(query) and query not in haystack) or (self.only_pool_check.isChecked() and not member))
        finally:
            self.table.blockSignals(False)
        self.summary_label.setText(
            f"В пуле: {ready} готовых · {waiting} ожидают обложку · всего книг аккаунта: {len(self._rows)}. "
            + ("Пул пуст — реклама из других режимов подставляться не будет." if ready == 0 else "В одну вставку попадает до 4 книг.")
        )

    def accept(self) -> None:
        changes = []
        for index, original in enumerate(self._rows):
            row = self._draft_row(index)
            patch = {key: row[key] for key in ("ad_title", "ads_is_new", "ads_new_excluded") if row[key] != original[key]}
            if patch:
                changes.append({"id": row["id"], **patch})
        try:
            self._store.save_account_ad_settings(
                self._account_id,
                pool_mode=str(self.mode_combo.currentData()), min_book_id=self.min_id_spin.value(),
                project_changes=changes,
            )
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Рекламный пул", str(exc))
            return
        super().accept()


class AdBookSettingsWidget(QWidget):
    settings_saved = pyqtSignal()

    def __init__(self, *, project_store, project_id: int, account_id: int, parent=None):
        super().__init__(parent)
        self._store = project_store
        self._project_id = project_id
        self._account_id = account_id
        self._dirty = False
        self._summary = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Не задано — использовать полное название")
        form.addRow("Короткое название для рекламы:", self.title_edit)
        root.addLayout(form)
        row = QHBoxLayout()
        self.new_check = QCheckBox("Тег «новая»")
        self.new_check.setToolTip("Добавляет книгу в пул новых, даже если её ID ниже порога.")
        self.excluded_check = QCheckBox("Убрать из новых книг")
        self.excluded_check.setToolTip("Имеет приоритет над тегом и ID. На режим «Все книги» не влияет.")
        row.addWidget(self.new_check)
        row.addWidget(self.excluded_check)
        row.addStretch()
        self.save_button = QPushButton("Сохранить книгу")
        self.save_button.setEnabled(False)
        self.pool_button = QPushButton("Настроить пул аккаунта…")
        row.addWidget(self.save_button)
        row.addWidget(self.pool_button)
        root.addLayout(row)
        self.mode_label = QLabel()
        self.mode_label.setWordWrap(True)
        root.addWidget(self.mode_label)
        self.title_edit.textChanged.connect(self._mark_dirty)
        self.new_check.toggled.connect(self._mark_dirty)
        self.excluded_check.toggled.connect(self._mark_dirty)
        self.save_button.clicked.connect(self._save)
        self.pool_button.clicked.connect(self._open_pool)
        self.setEnabled(project_store is not None and account_id > 0)

    def _draft(self) -> dict:
        return {"id": self._project_id, "ad_title": self.title_edit.text().strip(),
                "ads_is_new": self.new_check.isChecked(), "ads_new_excluded": self.excluded_check.isChecked()}

    def _mark_dirty(self, *_args) -> None:
        self._dirty = True
        self.save_button.setEnabled(True)

    def set_summary(self, summary: dict) -> None:
        if not self._dirty:
            self._summary = dict(summary)
            for control in (self.title_edit, self.new_check, self.excluded_check):
                control.blockSignals(True)
            self.title_edit.setText(str(summary.get("ad_title") or ""))
            self.new_check.setChecked(bool(summary.get("ads_is_new")))
            self.excluded_check.setChecked(bool(summary.get("ads_new_excluded")))
            for control in (self.title_edit, self.new_check, self.excluded_check):
                control.blockSignals(False)
        mode = "Все книги"
        if summary.get("ads_pool_mode") == "new":
            minimum = int(summary.get("ads_new_min_book_id") or 0)
            mode = f"Новые книги · ID Rulate от {minimum} или тег «новая»" if minimum else "Новые книги · только тег «новая»"
        self.mode_label.setText(f"Пул аккаунта: {mode}")

    def _saved(self) -> None:
        self._dirty = False
        self.save_button.setEnabled(False)
        self.set_summary(self._store.get_project_ad_summary(self._project_id))
        self.settings_saved.emit()

    def _save(self) -> None:
        patch = {key: value for key, value in self._draft().items() if key != "id" and value != self._summary.get(key)}
        try:
            self._store.save_project_ad_settings(self._project_id, **patch)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Реклама", str(exc))
            return
        self._saved()

    def _open_pool(self) -> None:
        try:
            dialog = AdPoolDialog(project_store=self._store, account_id=self._account_id,
                                  draft=self._draft() if self._dirty else None, parent=self)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Рекламный пул", str(exc))
            return
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._saved()
