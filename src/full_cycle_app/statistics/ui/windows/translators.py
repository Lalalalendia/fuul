from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.storage.store import ProjectStore


def _money(value) -> str:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        number = 0.0
    return f"{number:,.2f}".replace(",", " ")


def _share(value) -> str:
    if value is None:
        return "?"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    if number.is_integer():
        return f"{int(number)}%"
    return f"{number:.2f}".rstrip("0").rstrip(".") + "%"


class TranslatorsWindow(QMainWindow):
    """Book ownership/team view backed by dated /members snapshots."""

    def __init__(self, *, project_store: ProjectStore, parent=None) -> None:
        super().__init__(parent)
        self.project_store = project_store
        self._selected_translator_id = 0
        self.setWindowTitle("Переводчики и распределение доходов")
        self.setMinimumSize(980, 620)
        self.resize(1350, 820)
        self._build_ui()
        self.refresh_accounts()

    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Rulate-аккаунт:"))
        self.account_combo = QComboBox()
        self.account_combo.currentIndexChanged.connect(self.reload)
        toolbar.addWidget(self.account_combo)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(self.reload)
        toolbar.addWidget(self.refresh_button)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        self.summary_label = QLabel("—")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        hint = QLabel(
            "Состав и профили обновляются вместе с «Собрать статистику» / полной синхронизацией. "
            "Доход распределяется только по фактически сохранённым долям. "
            "Неизвестные проценты не додумываются; доход до первого снимка состава книги остаётся нераспределённым."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)

        upper = QWidget()
        upper_root = QVBoxLayout(upper)
        upper_root.setContentsMargins(0, 0, 0, 0)
        upper_root.addWidget(QLabel("Переводчики"))
        self.overview_table = QTableWidget(0, 8)
        self.overview_table.setHorizontalHeaderLabels([
            "Переводчик", "Книг", "Активных", "Сегодня", "30 дней", "Распределено всего", "Первый расчёт", "Последний расчёт",
        ])
        self.overview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.overview_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.overview_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.overview_table.setAlternatingRowColors(True)
        self.overview_table.verticalHeader().setVisible(False)
        header = self.overview_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, self.overview_table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.overview_table.itemSelectionChanged.connect(self._reload_selected_translator)
        upper_root.addWidget(self.overview_table, 1)
        splitter.addWidget(upper)

        lower = QWidget()
        lower_root = QVBoxLayout(lower)
        lower_root.setContentsMargins(0, 0, 0, 0)
        self.books_label = QLabel("Книги выбранного переводчика")
        lower_root.addWidget(self.books_label)
        self.books_table = QTableWidget(0, 9)
        self.books_table.setHorizontalHeaderLabels([
            "Книга", "Rulate ID", "Состояние", "Текущая доля", "Источник доли", "Роль", "Снимок", "30 дней", "Распределено всего",
        ])
        self.books_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.books_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.books_table.setAlternatingRowColors(True)
        self.books_table.verticalHeader().setVisible(False)
        books_header = self.books_table.horizontalHeader()
        books_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, self.books_table.columnCount()):
            books_header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lower_root.addWidget(self.books_table, 1)
        splitter.addWidget(lower)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

        self.setCentralWidget(central)

    def refresh_accounts(self, preferred_account_id: int | None = None) -> None:
        current = int(preferred_account_id or 0)
        if current <= 0 and self.account_combo.count():
            current = int(self.account_combo.currentData() or 0)
        accounts = self.project_store.list_accounts()
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for account in accounts:
            aid = int(account.get("id") or 0)
            self.account_combo.addItem(str(account.get("login") or f"Аккаунт {aid}"), aid)
        if self.account_combo.count():
            idx = self.account_combo.findData(current)
            self.account_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.account_combo.blockSignals(False)
        self.reload()

    def reload(self, *_args) -> None:
        account_id = int(self.account_combo.currentData() or 0)
        self._selected_translator_id = 0
        self.books_table.setRowCount(0)
        self.books_label.setText("Книги выбранного переводчика")
        if account_id <= 0:
            self.overview_table.setRowCount(0)
            self.summary_label.setText("Нет выбранного Rulate-аккаунта")
            return

        rows = self.project_store.list_translator_overview(account_id)
        totals = self.project_store.get_account_translator_distribution_summary(account_id)
        income_all = float(totals.get("income_all") or 0.0)
        allocated_all = float(totals.get("allocated_income") or 0.0)
        income_30d = float(totals.get("income_30d") or 0.0)
        allocated_30d = float(totals.get("allocated_income_30d") or 0.0)
        pct_all = (allocated_all / income_all * 100.0) if income_all else 0.0
        pct_30d = (allocated_30d / income_30d * 100.0) if income_30d else 0.0
        self.summary_label.setText(
            f"Переводчиков: {len(rows)} · доход 30д: {_money(income_30d)} · распределено: {_money(allocated_30d)} ({pct_30d:.1f}%) · "
            f"доход всего: {_money(income_all)} · распределено по известной истории долей: {_money(allocated_all)} ({pct_all:.1f}%)"
        )

        self.overview_table.setUpdatesEnabled(False)
        try:
            self.overview_table.setRowCount(len(rows))
            for row_idx, row in enumerate(rows):
                translator_id = int(row.get("translator_id") or 0)
                name = str(row.get("display_name") or row.get("login") or f"#{translator_id}")
                values = [
                    name,
                    str(int(row.get("book_count") or 0)),
                    str(int(row.get("active_book_count") or 0)),
                    _money(row.get("income_today")),
                    _money(row.get("income_30d")),
                    _money(row.get("income_all")),
                    str(row.get("first_allocated_date") or "—"),
                    str(row.get("last_allocated_date") or "—"),
                ]
                tooltip = str(row.get("profile_url") or "")
                if row.get("site_user_id"):
                    tooltip = (tooltip + "\n" if tooltip else "") + f"Rulate user ID: {int(row.get('site_user_id') or 0)}"
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, translator_id)
                    if tooltip:
                        item.setToolTip(tooltip)
                    if col != 0:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.overview_table.setItem(row_idx, col, item)
        finally:
            self.overview_table.setUpdatesEnabled(True)
        if rows:
            self.overview_table.selectRow(0)

    def _reload_selected_translator(self) -> None:
        row_idx = self.overview_table.currentRow()
        if row_idx < 0:
            self.books_table.setRowCount(0)
            return
        item = self.overview_table.item(row_idx, 0)
        if item is None:
            return
        translator_id = int(item.data(Qt.ItemDataRole.UserRole) or 0)
        if translator_id <= 0:
            return
        self._selected_translator_id = translator_id
        name = item.text().strip() or f"#{translator_id}"
        account_id = int(self.account_combo.currentData() or 0)
        rows = self.project_store.list_translator_books(account_id, translator_id)
        self.books_label.setText(f"Книги: {name} · {len(rows)}")
        self.books_table.setRowCount(len(rows))
        status_labels = {"active": "Активная", "completed": "Завершена", "archive": "Архив"}
        source_labels = {"site": "Rulate", "manual": "Вручную", "unknown": "Неизвестно"}
        role_labels = {"creator": "Создатель", "translator": "Переводчик", "editor": "Редактор", "moderator": "Модератор"}
        share_status_labels = {"complete": "100% известно", "partial": "частично", "unknown": "доли неизвестны", "invalid": "ошибка суммы долей"}
        for r, row in enumerate(rows):
            role = str(row.get("role") or "")
            if bool(row.get("is_creator")):
                role = "creator"
            values = [
                str(row.get("title_ru") or f"Проект {row.get('project_id') or ''}"),
                str(int(row.get("rulate_book_id") or 0)),
                status_labels.get(str(row.get("lifecycle_status") or ""), str(row.get("lifecycle_status") or "—")),
                _share(row.get("share_percent")),
                source_labels.get(str(row.get("share_source") or "unknown"), str(row.get("share_source") or "unknown")),
                role_labels.get(role, role or "—"),
                str(row.get("observed_date") or "—"),
                _money(row.get("income_30d")),
                _money(row.get("income_all")),
            ]
            tooltip = f"Состояние долей снимка: {share_status_labels.get(str(row.get('share_status') or ''), str(row.get('share_status') or '—'))}"
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, int(row.get("project_id") or 0))
                cell.setToolTip(tooltip)
                if col != 0:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.books_table.setItem(r, col, cell)


__all__ = ["TranslatorsWindow"]
