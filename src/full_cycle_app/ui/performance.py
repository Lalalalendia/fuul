from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QTimer, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from full_cycle_app.common.performance import PerformanceProfiler


def _fmt_duration(ms: float) -> str:
    ms = max(0.0, float(ms or 0.0))
    if ms >= 60_000:
        return f"{ms / 60_000:.1f} мин"
    if ms >= 1_000:
        return f"{ms / 1_000:.2f} с"
    return f"{ms:.1f} мс"


def _fmt_mb(value: float) -> str:
    # Форматирует системную память/размеры SQLite компактно для profiler summary.
    value = max(0.0, float(value or 0.0))
    if value >= 1024.0:
        return f"{value / 1024.0:.2f} GB"
    return f"{value:.1f} MB"


def _fmt_units(value: float) -> str:
    value = float(value or 0.0)
    if abs(value - round(value)) < 0.001:
        return f"{int(round(value)):,}".replace(",", " ")
    return f"{value:,.1f}".replace(",", " ")


def _fmt_started(value: str) -> str:
    try:
        return datetime.fromisoformat(str(value or "")).astimezone().strftime("%d.%m %H:%M:%S")
    except Exception:
        return str(value or "")


class _NumericItem(QTableWidgetItem):
    def __init__(self, text: str, numeric: float | int):
        super().__init__(text)
        self.setData(Qt.ItemDataRole.UserRole, float(numeric or 0.0))

    def __lt__(self, other) -> bool:
        if isinstance(other, QTableWidgetItem):
            left = self.data(Qt.ItemDataRole.UserRole)
            right = other.data(Qt.ItemDataRole.UserRole)
            if left is not None and right is not None:
                try:
                    return float(left) < float(right)
                except (TypeError, ValueError):
                    pass
        return super().__lt__(other)


class PerformanceDiagnosticsDialog(QDialog):
    def __init__(self, *, profiler: PerformanceProfiler, parent=None, embedded: bool = False) -> None:
        # Строит профиль производительности как окно или встроенную страницу настроек.
        super().__init__(parent)
        self.profiler = profiler
        self._embedded = bool(embedded)
        if not self._embedded:
            self.setWindowTitle("Диагностика производительности")
            self.resize(1180, 720)
        self._build_ui()
        self._load_sessions(select_current=True)
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._refresh_if_current)
        self._timer.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Сессия:"))
        self.session_combo = QComboBox()
        self.session_combo.setMinimumWidth(280)
        self.session_combo.currentIndexChanged.connect(self._refresh)
        toolbar.addWidget(self.session_combo)
        self.refresh_button = QPushButton("↻ Обновить")
        self.refresh_button.clicked.connect(self._refresh)
        toolbar.addWidget(self.refresh_button)
        self.export_button = QPushButton("Экспорт CSV")
        self.export_button.clicked.connect(self._export_csv)
        toolbar.addWidget(self.export_button)
        self.open_folder_button = QPushButton("Открыть папку")
        self.open_folder_button.clicked.connect(self._open_folder)
        toolbar.addWidget(self.open_folder_button)
        self.reset_button = QPushButton("Новая сессия")
        self.reset_button.setToolTip("Закрыть текущую измерительную сессию и начать новую, не перезапуская программу")
        self.reset_button.clicked.connect(self._reset_session)
        toolbar.addWidget(self.reset_button)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)
        self.system_summary = QLabel()
        self.system_summary.setWordWrap(True)
        self.system_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.system_summary)

        hint = QLabel(
            "Собираются агрегаты без текста книг и без API-ключей. SQL, Chrome, API wait/provider, QC и тяжёлые аудиты "
            "пишутся в data/performance/performance.sqlite3. Вложенные измерения могут пересекаться, поэтому строки "
            "нужно сравнивать между собой, а не складывать как абсолютное время приложения."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "Категория", "Операция", "Проект", "Вызовов", "Всего",
            "Среднее", "Максимум", "Единиц", "Ошибок", "Детали",
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(2, 75)
        self.table.setColumnWidth(3, 85)
        self.table.setColumnWidth(4, 95)
        self.table.setColumnWidth(5, 95)
        self.table.setColumnWidth(6, 95)
        self.table.setColumnWidth(7, 90)
        self.table.setColumnWidth(8, 70)
        root.addWidget(self.table, 1)

    def _load_sessions(self, *, select_current: bool = False) -> None:
        current = self.profiler.session_id
        old_selected = self.session_combo.currentData()
        sessions = self.profiler.list_sessions(limit=60)
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        selected_index = 0
        for idx, session in enumerate(sessions):
            session_id = str(session.get("session_id") or "")
            suffix = " — текущая" if session_id == current else ""
            label = (
                f"{_fmt_started(str(session.get('started_at') or ''))}"
                f" · {int(session.get('event_count') or 0):,} событий"
                f"{suffix}"
            ).replace(",", " ")
            self.session_combo.addItem(label, session_id)
            wanted = current if select_current else old_selected
            if session_id == wanted:
                selected_index = idx
        self.session_combo.setCurrentIndex(selected_index if self.session_combo.count() else -1)
        self.session_combo.blockSignals(False)
        self._refresh()

    def _selected_session_id(self) -> str:
        return str(self.session_combo.currentData() or self.profiler.session_id)

    def _refresh_if_current(self) -> None:
        if self.isVisible() and self._selected_session_id() == self.profiler.session_id:
            self._refresh()

    def _refresh(self) -> None:
        session_id = self._selected_session_id()
        # load_session(current) returns an in-memory snapshot. Flushing SQLite here
        # would block Qt on every three-second refresh and when Settings opens.
        snapshot = self.profiler.load_session(session_id)
        rows = list(snapshot.get("rows") or [])
        elapsed = float(snapshot.get("elapsed_seconds") or 0.0)
        event_count = int(snapshot.get("event_count") or 0)
        total_measured = sum(float(row.get("total_ms") or 0.0) for row in rows)
        browser_ms = sum(float(row.get("total_ms") or 0.0) for row in rows if row.get("category") == "browser.goto")
        api_ms = sum(float(row.get("total_ms") or 0.0) for row in rows if row.get("category") == "api.provider")
        sql_count = sum(int(row.get("count") or 0) for row in rows if str(row.get("category") or "") in {"db.read", "db.write", "db.tx"})
        self.summary.setText(
            f"Сессия {str(snapshot.get('session_id') or '')} · длительность {_fmt_duration(elapsed * 1000)} · "
            f"событий {event_count:,} · SQL операций {sql_count:,} · "
            f"Chrome {_fmt_duration(browser_ms)} · provider API {_fmt_duration(api_ms)} · "
            f"сумма измеренных spans {_fmt_duration(total_measured)}"
            .replace(",", " ")
        )
        system = dict(snapshot.get("system") or {})
        if system:
            prep_entries = sum(
                int(system.get(name) or 0)
                for name in ("prep_source_entries", "prep_provider_entries", "prep_glossary_entries", "prep_target_entries")
            )
            self.system_summary.setText(
                f"Система: приложение {_fmt_mb(system.get('app_rss_mb') or 0)} RAM / "
                f"{float(system.get('app_cpu_percent') or 0):.1f}% CPU · "
                f"браузер: {int(system.get('browser_count') or 0)} процессов, "
                f"{_fmt_mb(system.get('browser_rss_mb') or 0)} RAM / "
                f"{float(system.get('browser_cpu_percent') or 0):.1f}% CPU · "
                f"потоки OS/Python: {int(system.get('os_threads') or 0)}/{int(system.get('python_threads') or 0)} · "
                f"projects DB/WAL {_fmt_mb(system.get('projects_db_mb') or 0)}/{_fmt_mb(system.get('projects_wal_mb') or 0)} · "
                f"diagnostics DB/WAL {_fmt_mb(system.get('diagnostics_db_mb') or 0)}/{_fmt_mb(system.get('diagnostics_wal_mb') or 0)} · "
                f"Prepared cache: {prep_entries} объектов "
                f"(S {int(system.get('prep_source_entries') or 0)} / P {int(system.get('prep_provider_entries') or 0)} / "
                f"G {int(system.get('prep_glossary_entries') or 0)} / T {int(system.get('prep_target_entries') or 0)})"
            )
        else:
            self.system_summary.setText("Системные метрики ещё не сняты.")

        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for row_no, row in enumerate(rows):
            details = row.get("details") or {}
            details_text = json.dumps(details, ensure_ascii=False, separators=(",", ":")) if details else ""
            values = [
                QTableWidgetItem(str(row.get("category") or "")),
                QTableWidgetItem(str(row.get("operation") or "")),
                _NumericItem(str(int(row.get("project_id") or 0) or "—"), int(row.get("project_id") or 0)),
                _NumericItem(str(int(row.get("count") or 0)), int(row.get("count") or 0)),
                _NumericItem(_fmt_duration(float(row.get("total_ms") or 0.0)), float(row.get("total_ms") or 0.0)),
                _NumericItem(_fmt_duration(float(row.get("avg_ms") or 0.0)), float(row.get("avg_ms") or 0.0)),
                _NumericItem(_fmt_duration(float(row.get("max_ms") or 0.0)), float(row.get("max_ms") or 0.0)),
                _NumericItem(_fmt_units(float(row.get("total_units") or 0.0)), float(row.get("total_units") or 0.0)),
                _NumericItem(str(int(row.get("errors") or 0)), int(row.get("errors") or 0)),
                QTableWidgetItem(details_text),
            ]
            for col, item in enumerate(values):
                self.table.setItem(row_no, col, item)
        self.table.setSortingEnabled(sorting)
        if sorting:
            self.table.sortItems(4, Qt.SortOrder.DescendingOrder)

    def _export_csv(self) -> None:
        session_id = self._selected_session_id()
        default_dir = self.profiler.report_dir or Path.cwd()
        default_name = default_dir / f"performance_{session_id}.csv"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт диагностики производительности",
            str(default_name),
            "CSV (*.csv)",
        )
        if not filename:
            return
        try:
            path = self.profiler.export_csv(filename, session_id=session_id)
        except Exception as exc:
            QMessageBox.warning(self, "Диагностика производительности", f"Не удалось экспортировать CSV:\n{exc}")
            return
        QMessageBox.information(self, "Диагностика производительности", f"Сохранено:\n{path}")

    def _open_folder(self) -> None:
        folder = self.profiler.report_dir
        if folder is None:
            return
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _reset_session(self) -> None:
        answer = QMessageBox.question(
            self,
            "Новая измерительная сессия",
            "Закрыть текущую сессию профилирования и начать новую? Старые данные сохранятся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.profiler.reset_session()
        except Exception as exc:
            QMessageBox.warning(self, "Диагностика производительности", str(exc))
            return
        self._load_sessions(select_current=True)
