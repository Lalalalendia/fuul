from __future__ import annotations

from datetime import date

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.advertising import estimate_project_ad_price


class AdsPurchaseDialog(QDialog):
    """Explicit confirmation dialog for buying Rulate recommendation ads."""

    def __init__(self, *, project_store: ProjectStore, rows: list[dict], parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self._rows = [dict(row) for row in (rows or [])]
        self._price_rows: list[dict] = []
        self.setWindowTitle("Покупка рекламы")
        self.resize(760, 500)
        self._build_ui()
        self._reload_prices()
        self._recalc()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        title = QLabel("Рекомендации Rulate — период и итоговый бюджет")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        root.addWidget(title)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("С:"))
        self.date_start = QDateEdit()
        self.date_start.setCalendarPopup(True)
        self.date_start.setDisplayFormat("yyyy-MM-dd")
        controls.addWidget(self.date_start)
        controls.addWidget(QLabel("По:"))
        self.date_end = QDateEdit()
        self.date_end.setCalendarPopup(True)
        self.date_end.setDisplayFormat("yyyy-MM-dd")
        controls.addWidget(self.date_end)
        for days in (1, 2, 3, 7):
            button = QPushButton(f"{days} д")
            button.clicked.connect(lambda _checked=False, n=days: self._apply_days(n))
            controls.addWidget(button)
        controls.addStretch(1)
        root.addLayout(controls)

        tomorrow = QDate.currentDate().addDays(1)
        self.date_start.setDate(tomorrow)
        self.date_end.setDate(tomorrow)
        self.date_start.dateChanged.connect(self._recalc)
        self.date_end.dateChanged.connect(self._recalc)

        self.info = QLabel("")
        self.info.setWordWrap(True)
        root.addWidget(self.info)

        self.books = QListWidget()
        self.books.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        root.addWidget(self.books, 1)

        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(130)
        root.addWidget(self.summary)

        buttons = QDialogButtonBox()
        self.buy_button = buttons.addButton("Купить", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _reload_prices(self) -> None:
        self._price_rows.clear()
        self.books.clear()
        for project in self._rows:
            price = estimate_project_ad_price(self.project_store, project)
            item = dict(project)
            item.update(price)
            self._price_rows.append(item)
            title = str(project.get("title_ru") or f"Проект {project.get('id') or ''}")
            days_since = int(price.get("days_since_registration") or 0)
            source = str(price.get("date_source") or "unknown")
            age_text = f"{days_since} дн." if source != "unknown" else "возраст неизвестен"
            self.books.addItem(QListWidgetItem(
                f"{title} · {age_text} · ~{int(price.get('price_per_day') or 0)} руб/день"
            ))

    def _apply_days(self, days: int) -> None:
        days = max(1, int(days or 1))
        self.date_end.setDate(self.date_start.date().addDays(days - 1))
        self._recalc()

    def _days_count(self) -> int:
        start = self.date_start.date()
        end = self.date_end.date()
        start_py = date(start.year(), start.month(), start.day())
        end_py = date(end.year(), end.month(), end.day())
        if end_py < start_py:
            return 0
        return (end_py - start_py).days + 1

    def _recalc(self) -> None:
        if self.date_end.date() < self.date_start.date():
            self.date_end.blockSignals(True)
            self.date_end.setDate(self.date_start.date())
            self.date_end.blockSignals(False)
        days = self._days_count()
        total = 0.0
        cheap = expensive = unknown = 0
        lines = []
        for item in self._price_rows:
            per_day = float(item.get("price_per_day") or 0)
            subtotal = per_day * days
            total += subtotal
            source = str(item.get("date_source") or "unknown")
            if source == "unknown":
                unknown += 1
            if per_day <= 70:
                cheap += 1
            else:
                expensive += 1
            title = str(item.get("title_ru") or f"Проект {item.get('id') or ''}")
            lines.append(f"{title}: ~{subtotal:.0f} руб.")
        self.info.setText(
            f"Книг: {len(self._price_rows)} · дней: {days} · 70 руб/день: {cheap} · "
            f"110 руб/день: {expensive} · примерный бюджет: {total:.0f} руб."
            + (f" · без полной даты: {unknown}" if unknown else "")
        )
        self.summary.setPlainText("\n".join(lines))
        self.buy_button.setEnabled(bool(self._price_rows) and days > 0)

    def get_payload(self) -> dict:
        start = self.date_start.date()
        end = self.date_end.date()
        return {
            "start_date": f"{start.year():04d}-{start.month():02d}-{start.day():02d}",
            "end_date": f"{end.year():04d}-{end.month():02d}-{end.day():02d}",
            "days_count": self._days_count(),
        }
