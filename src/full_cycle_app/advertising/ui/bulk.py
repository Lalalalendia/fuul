from __future__ import annotations

"""Manual multi-book advertising picker for the main projects table."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
)

from full_cycle_app.advertising.bulk import prepare_bulk_chapter_ads
from full_cycle_app.advertising.policy import ad_pool_reason, advertising_title
from full_cycle_app.ui.preferences import ui_preferences


class BulkChapterAdsDialog(QDialog):
    def __init__(self, *, project_store, account_id: int, owner_projects: list[dict], parent=None):
        super().__init__(parent)
        self.store = project_store
        self.account_id = int(account_id)
        self.owner_projects = [dict(p) for p in owner_projects]
        self.owner_ids = list(dict.fromkeys(int(p["id"]) for p in self.owner_projects))
        self.position: str | None = None
        self.prepared: dict | None = None
        self.delay_sec: float = 3.0
        self.setWindowTitle("Реклама — размещение в выбранных книгах")
        self.resize(870, 620)
        root = QVBoxLayout(self)

        owner_titles = [str(p.get("title_ru") or f"ID {p['id']}") for p in self.owner_projects]
        self.targets_label = QLabel(
            f"Книг для размещения: {len(self.owner_ids)}. "
            "В каждой будет изменена только первая или последняя Rulate-глава.\n"
            + "; ".join(owner_titles[:5])
            + (f"; ещё {len(owner_titles) - 5}…" if len(owner_titles) > 5 else "")
        )
        self.targets_label.setWordWrap(True)
        root.addWidget(self.targets_label)

        root.addWidget(QLabel("Выберите книги, которые будут рекламироваться (не более 4):"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Поиск по названию или Rulate ID")
        root.addWidget(self.search_input)
        self.book_list = QListWidget()
        self.book_list.setAlternatingRowColors(True)
        all_rows = project_store.list_account_ad_pool_projects(self.account_id)
        self._eligible_count = 0
        self._disabled_reasons: list[str] = []
        for row in sorted(all_rows, key=lambda p: str(p.get("title_ru") or "").casefold()):
            reason = ad_pool_reason(row, mode="all")
            title = advertising_title(row)
            label = f"{title}  ·  Rulate {int(row.get('rulate_book_id') or 0)}"
            if reason:
                label += f"  —  {reason}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, int(row["id"]))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(str(row.get("title_ru") or title))
            if reason:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self._disabled_reasons.append(reason)
            else:
                self._eligible_count += 1
            self.book_list.addItem(item)
        root.addWidget(self.book_list, 1)
        self.selection_label = QLabel("Выбрано: 0 из 4")
        root.addWidget(self.selection_label)

        delay_row = QHBoxLayout()
        delay_row.addWidget(QLabel("Пауза между главами:"))
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setDecimals(1)
        self.delay_spin.setRange(0.0, 120.0)
        self.delay_spin.setSingleStep(0.5)
        self.delay_spin.setSuffix(" с")
        self.delay_spin.setValue(max(0.0, min(120.0, ui_preferences.get_float("main.ads.bulk_delay_sec", 3.0))))
        delay_row.addWidget(self.delay_spin)
        delay_row.addStretch(1)
        root.addLayout(delay_row)

        note = QLabel(
            "Реклама добавляется отдельным фрагментом в конце выбранной главы. "
            "Если последний фрагмент уже рекламный, его содержимое заменяется. "
            "Название, текст и настройки платности главы не меняются. "
            "Книга не рекламируется внутри самой себя. "
            "Ручной выбор не зависит от режима автоматического рекламного пула."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        buttons = QHBoxLayout()
        self.last_button = QPushButton("Добавить в последнюю главу")
        self.first_button = QPushButton("В первую главу (заменить рекламу)")
        self.cancel_button = QPushButton("Отмена")
        buttons.addWidget(self.last_button)
        buttons.addWidget(self.first_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        root.addLayout(buttons)

        self.book_list.itemChanged.connect(self._on_selection_changed)
        self.search_input.textChanged.connect(self._apply_search)
        self.first_button.clicked.connect(lambda: self._choose_position("first"))
        self.last_button.clicked.connect(lambda: self._choose_position("last"))
        self.cancel_button.clicked.connect(self.reject)
        self._on_selection_changed()

    def _apply_search(self, text: str) -> None:
        pattern = str(text or "").strip().casefold()
        for idx in range(self.book_list.count()):
            item = self.book_list.item(idx)
            item.setHidden(bool(pattern) and pattern not in item.text().casefold())

    def selected_advertised_ids(self) -> list[int]:
        return [
            int(self.book_list.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.book_list.count())
            if self.book_list.item(i).checkState() == Qt.CheckState.Checked
        ]

    def _on_selection_changed(self, changed_item=None) -> None:
        selected = self.selected_advertised_ids()
        if len(selected) > 4 and changed_item is not None:
            self.book_list.blockSignals(True)
            try:
                changed_item.setCheckState(Qt.CheckState.Unchecked)
            finally:
                self.book_list.blockSignals(False)
            selected = self.selected_advertised_ids()
            QMessageBox.information(self, "Реклама", "Можно выбрать не больше четырёх рекламируемых книг")
        self.selection_label.setText(f"Выбрано: {len(selected)} из 4; доступно: {self._eligible_count}")
        self.first_button.setEnabled(bool(selected))
        self.last_button.setEnabled(bool(selected))

    def _choose_position(self, position: str) -> None:
        selected = self.selected_advertised_ids()
        try:
            prepared = prepare_bulk_chapter_ads(
                self.store,
                account_id=self.account_id,
                owner_project_ids=self.owner_ids,
                advertised_project_ids=selected,
                position=position,
            )
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self, "Размещение рекламы", str(exc))
            return
        tasks = prepared["tasks"]
        skipped = prepared["skipped"]
        examples = "\n".join(
            f"• {task['owner_project_title']} → {task['chapter_title']}"
            for task in tasks[:7]
        )
        if len(tasks) > 7:
            examples += f"\n… и ещё {len(tasks) - 7}"
        skipped_text = ""
        if skipped:
            skipped_text = "\n\nПропущены (не будут изменены):\n" + "\n".join(
                f"• {item['title']}: {item['reason']}" for item in skipped[:8]
            )
        where = "первые" if position == "first" else "последние"
        message = (
            f"Будут изменены {where} главы {len(tasks)} книг.\n"
            f"Рекламируемых книг выбрано: {len(selected)}. "
            f"Пауза: {self.delay_spin.value():.1f} с.\n\n"
            + examples + skipped_text
            + "\n\nОтправить изменения на Rulate?"
        )
        accepted = QMessageBox.question(
            self,
            "Подтвердить массовую рекламу",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if accepted != QMessageBox.StandardButton.Yes:
            return
        self.position = position
        self.prepared = prepared
        self.delay_sec = float(self.delay_spin.value())
        ui_preferences.set("main.ads.bulk_delay_sec", self.delay_sec)
        self.accept()
