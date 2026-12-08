from __future__ import annotations

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.ui.preferences import ui_preferences


_AUTO_STAGE_LABELS = {
    "created": "Создан",
    "rulate_sync": "Rulate TOC",
    "rulate_sync_running": "Rulate TOC",
    "source_scan": "Source TOC",
    "source_scan_running": "Source TOC",
    "source_parse": "Сбор Source",
    "source_parse_running": "Сбор Source",
    "glossary": "Глоссарий",
    "glossary_running": "Глоссарий",
    "translation": "Перевод",
    "translation_running": "Перевод",
    "publish": "Выкладка",
    "publish_running": "Выкладка",
    "project_completed": "Проект готов",
    "completed": "Завершено",
    "cancelled": "Отменено",
    "paused": "Пауза",
}


class AutoRunLogDialog(QDialog):
    """Durable журнал autorun: переживает закрытие приложения и показывает, почему этап был выполнен/пропущен."""

    def __init__(self, project_store, *, run_id: int = 0, parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self._preferred_run_id = int(run_id or 0)
        self._last_event_id = 0
        self._title_by_project: dict[int, str] = {}
        self.setWindowTitle("Авторежим — журнал")
        self.resize(1120, 620)
        self._build_ui()
        self._reload_runs()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Запуск:"))
        self.run_combo = QComboBox()
        self.run_combo.currentIndexChanged.connect(self._on_run_changed)
        controls.addWidget(self.run_combo, 1)
        self.summary = QLabel("—")
        controls.addWidget(self.summary, 2)
        root.addLayout(controls)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "Время", "Проект", "Этап", "Глава", "Уровень", "Событие", "ID",
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in (0, 1, 2, 3, 4, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.reject)
        root.addWidget(close_box)

    def _reload_runs(self) -> None:
        runs = self.project_store.list_automation_runs(limit=100)
        current = self.current_run_id() or self._preferred_run_id
        self.run_combo.blockSignals(True)
        self.run_combo.clear()
        selected_index = -1
        for index, run in enumerate(runs):
            rid = int(run.get("id") or 0)
            status = str(run.get("status") or "")
            created = str(run.get("created_at") or "")
            label = f"#{rid} · {status} · {created}"
            self.run_combo.addItem(label, rid)
            if rid == current:
                selected_index = index
        if selected_index < 0 and self.run_combo.count() > 0:
            selected_index = 0
        if selected_index >= 0:
            self.run_combo.setCurrentIndex(selected_index)
        self.run_combo.blockSignals(False)
        self._preferred_run_id = 0
        self.refresh(force=True)

    def current_run_id(self) -> int:
        value = self.run_combo.currentData()
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _on_run_changed(self, _index: int) -> None:
        self._last_event_id = 0
        self._title_by_project = {}
        self.refresh(force=True)

    def _set_run_summary(self, run: dict) -> None:
        stage = str(run.get("current_stage") or "")
        self.summary.setText(
            f"Статус: {run.get('status') or '—'} · "
            f"этап: {_AUTO_STAGE_LABELS.get(stage, stage or '—')} · "
            f"глава: {int(run.get('current_chapter') or 0) or '—'}"
        )

    def _append_events(self, events: list[dict]) -> None:
        if not events:
            return
        for event in events:
            row = self.table.rowCount()
            self.table.insertRow(row)
            pid = int(event.get("project_id") or 0)
            chapter = int(event.get("chapter_index") or 0)
            stage_raw = str(event.get("stage") or "")
            level = str(event.get("level") or "info").upper()
            values = [
                str(event.get("created_at") or ""),
                self._title_by_project.get(pid, str(pid) if pid > 0 else "—"),
                _AUTO_STAGE_LABELS.get(stage_raw, stage_raw or "—"),
                str(chapter) if chapter > 0 else "—",
                level,
                str(event.get("message") or ""),
                str(int(event.get("id") or 0)),
            ]
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
            self._last_event_id = max(self._last_event_id, int(event.get("id") or 0))
        # Keep rendering bounded even for day-long runs. Durable history stays in SQLite.
        while self.table.rowCount() > 2000:
            self.table.removeRow(0)
        self.table.scrollToBottom()

    def refresh(self, *, force: bool = False) -> None:
        rid = self.current_run_id()
        if rid <= 0:
            self.summary.setText("Запусков пока нет")
            self.table.setRowCount(0)
            return

        if force:
            run = self.project_store.get_automation_run(rid) or {}
            self._title_by_project = {}
            for item in run.get("plan") or []:
                if isinstance(item, dict):
                    pid = int(item.get("project_id") or 0)
                    if pid > 0:
                        self._title_by_project[pid] = str(item.get("title") or pid)
            self._set_run_summary(run)
            events = self.project_store.list_automation_events(rid, limit=2000)
            self.table.setRowCount(0)
            self._last_event_id = 0
            self._append_events(events)
            return

        # One tiny status row plus only newly appended journal records each second.
        run = self.project_store.get_automation_run_status(rid) or {}
        self._set_run_summary(run)
        events = self.project_store.list_automation_events_after(rid, self._last_event_id, limit=500)
        self._append_events(events)


class AutoProjectSelectionDialog(QDialog):
    """Шаг 1 авторежима: проекты, количество глав и стартовая глава."""

    def __init__(self, projects: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Авторежим — проекты")
        self.resize(1120, 560)
        self._rows = [dict(item) for item in projects]
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "Выберите проекты и сколько следующих глав обработать. "
            "Если у проекта уже есть история авторежима, старт берётся после последней завершённой главы."
        ))

        self.table = QTableWidget(len(self._rows), 10)
        self.table.setHorizontalHeaderLabels([
            "Вкл.", "Проект", "Аккаунт", "Rulate", "Source TOC",
            "Последняя авто", "Старт", "Глав", "~токены I/O", "~API",
        ])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in range(2, 10):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)

        for row, item in enumerate(self._rows):
            eligible = bool(item.get("eligible"))
            project_id = int(item.get("project_id") or 0)
            checkbox = QCheckBox()
            checkbox.setChecked(eligible)
            pref_key = f"autorun.project.{project_id}.enabled"
            if eligible and ui_preferences.has(pref_key):
                checkbox.setChecked(ui_preferences.get_bool(pref_key, True))
            checkbox.setEnabled(eligible)
            checkbox.setToolTip(str(item.get("reason") or ""))
            box = QHBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(checkbox)
            from PyQt6.QtWidgets import QWidget
            holder = QWidget()
            holder.setLayout(box)
            self.table.setCellWidget(row, 0, holder)
            item["_checkbox"] = checkbox

            title = str(item.get("title") or f"Проект {item.get('project_id')}")
            title_item = QTableWidgetItem(title)
            reason = str(item.get("reason") or "")
            if reason:
                title_item.setToolTip(reason)
            self.table.setItem(row, 1, title_item)
            self.table.setItem(row, 2, QTableWidgetItem(str(item.get("account_login") or "—")))
            self.table.setItem(row, 3, QTableWidgetItem(str(int(item.get("rulate_count") or 0))))
            self.table.setItem(row, 4, QTableWidgetItem(str(int(item.get("source_toc_count") or 0))))

            cursor = int(item.get("last_auto_chapter") or 0)
            self.table.setItem(row, 5, QTableWidgetItem(str(cursor) if cursor > 0 else "—"))

            start_spin = QSpinBox()
            start_spin.setRange(1, 1_000_000)
            start_spin.setValue(max(1, int(item.get("suggested_start") or 1)))
            start_spin.setEnabled(eligible and cursor <= 0)
            start_spin.setToolTip(
                "Первый запуск: выберите главу, с которой продолжить"
                if cursor <= 0 else "Определено последней завершённой главой авторежима"
            )
            self.table.setCellWidget(row, 6, start_spin)
            item["_start_spin"] = start_spin

            count_spin = QSpinBox()
            count_spin.setRange(1, 500)
            default_count = max(1, int(item.get("default_count") or 5))
            saved_count = ui_preferences.get_int(f"autorun.project.{project_id}.chapter_count", default_count)
            count_spin.setValue(max(1, min(500, saved_count)))
            count_spin.setEnabled(eligible)
            self.table.setCellWidget(row, 7, count_spin)
            item["_count_spin"] = count_spin
            token_item = QTableWidgetItem()
            api_item = QTableWidgetItem()
            self.table.setItem(row, 8, token_item)
            self.table.setItem(row, 9, api_item)
            item["_token_item"] = token_item
            item["_api_item"] = api_item
            checkbox.toggled.connect(lambda checked, pid=project_id: ui_preferences.set(f"autorun.project.{pid}.enabled", bool(checked)))
            count_spin.valueChanged.connect(lambda value, pid=project_id: ui_preferences.set(f"autorun.project.{pid}.chapter_count", int(value)))
            count_spin.valueChanged.connect(lambda _value, current=item: self._update_row_estimate(current))
            self._update_row_estimate(item)

        root.addWidget(self.table, 1)
        self.hint = QLabel("Для проекта без истории авторежима поле «Старт» обязательно задаёт Source chapter index.")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Далее")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def _compact_number(value: int) -> str:
        n = max(0, int(value or 0))
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f}M"
        if n >= 1_000:
            return f"{n / 1_000:.0f}k"
        return str(n)

    def _update_row_estimate(self, item: dict) -> None:
        # Cheap linear preview while user changes chapter count; exact selected-range estimate follows on next wizard step.
        spin = item.get("_count_spin")
        count = int(spin.value()) if spin is not None else max(1, int(item.get("default_count") or 1))
        input_tokens = max(0, int(item.get("rough_input_tokens_per_chapter") or 0)) * count
        output_tokens = max(0, int(item.get("rough_output_tokens_per_chapter") or 0)) * count
        base = max(1, int(item.get("rough_base_requests_per_chapter") or 1)) * count
        planned = max(base, int(item.get("rough_planned_requests_per_chapter") or 2) * count)
        token_item = item.get("_token_item")
        api_item = item.get("_api_item")
        if token_item is not None:
            token_item.setText(f"~{self._compact_number(input_tokens)} / {self._compact_number(output_tokens)}")
            token_item.setToolTip("Примерно input / output tokens; для ещё не собранных глав используется средний размер книги")
        if api_item is not None:
            api_item.setText(f"~{base} / {planned}")
            api_item.setToolTip("Базовые provider requests / с conservative recovery-резервом")

    def selected_projects(self) -> list[dict]:
        result: list[dict] = []
        for item in self._rows:
            checkbox = item.get("_checkbox")
            if checkbox is None or not checkbox.isChecked() or not checkbox.isEnabled():
                continue
            start_spin = item.get("_start_spin")
            count_spin = item.get("_count_spin")
            start = int(start_spin.value()) if start_spin is not None else max(1, int(item.get("suggested_start") or 1))
            count = int(count_spin.value()) if count_spin is not None else 1
            result.append({
                "project_id": int(item.get("project_id") or 0),
                "project_source_id": int(item.get("project_source_id") or 0),
                "source_book_id": int(item.get("source_book_id") or 0),
                "account_id": int(item.get("account_id") or 0),
                "start_index": start,
                "chapter_count": count,
                "title": str(item.get("title") or ""),
            })
        return result

    def accept(self) -> None:
        if not self.selected_projects():
            QMessageBox.information(self, "Авторежим", "Выберите хотя бы один доступный проект")
            return
        super().accept()


class AutoRunReviewDialog(QDialog):
    """Финальный deterministic preflight перед созданием durable autorun."""

    def __init__(self, plans: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Авторежим — план")
        self.resize(980, 520)
        self._plans = [dict(item) for item in plans]
        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "Проверьте план. Перед каждым проектом Rulate TOC будет синхронизирован повторно, "
            "поэтому уже существующие на сайте главы не будут созданы второй раз."
        ))
        table = QTableWidget(len(self._plans), 8)
        table.setHorizontalHeaderLabels([
            "Проект", "Диапазон", "Уже собрано", "Нужно собрать", "Переведено", "На Rulate", "Глоссарий", "Оценка перевода",
        ])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 7):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        for row, plan in enumerate(self._plans):
            start = int(plan.get("start_index") or 0)
            end = int(plan.get("end_index") or start)
            usage = dict(plan.get("usage_estimate") or {})
            estimate_text = (
                f"I/O ~{AutoProjectSelectionDialog._compact_number(int(usage.get('input_tokens') or 0))}/"
                f"{AutoProjectSelectionDialog._compact_number(int(usage.get('output_tokens') or 0))} ток.; "
                f"API ~{int(usage.get('base_requests') or 0)}/{int(usage.get('planned_requests') or 0)}"
            )
            values = [
                str(plan.get("title") or plan.get("project_id") or ""),
                f"{start}–{end}",
                str(int(plan.get("collected") or 0)),
                str(int(plan.get("missing_source") or 0)),
                str(int(plan.get("translated") or 0)),
                str(int(plan.get("existing_rulate") or 0)),
                "создать/обновить",
                estimate_text,
            ]
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(value))
        root.addWidget(table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Запустить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
