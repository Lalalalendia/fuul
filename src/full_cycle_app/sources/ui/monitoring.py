from __future__ import annotations

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.sources.monitoring import PREF_BATCH_SIZE, PREF_ENABLED, PREF_INTERVAL_HOURS
from full_cycle_app.ui.preferences import ui_preferences


class SourceMonitoringSettingsWidget(QWidget):
    """Workstation-level policy for conservative background source TOC checks."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        policy_group = QGroupBox("Автопроверка новых глав", self)
        form = QFormLayout(policy_group)

        self.enabled_checkbox = QCheckBox("Проверять источники автоматически", policy_group)
        self.enabled_checkbox.setChecked(ui_preferences.get_bool(PREF_ENABLED, True))
        form.addRow(self.enabled_checkbox)

        self.interval_combo = QComboBox(policy_group)
        for hours, label in (
            (1, "1 час"),
            (3, "3 часа"),
            (6, "6 часов"),
            (12, "12 часов"),
            (24, "24 часа"),
        ):
            self.interval_combo.addItem(label, hours)
        wanted_interval = max(1, ui_preferences.get_int(PREF_INTERVAL_HOURS, 6))
        index = self.interval_combo.findData(wanted_interval)
        self.interval_combo.setCurrentIndex(index if index >= 0 else self.interval_combo.findData(6))
        form.addRow("Интервал:", self.interval_combo)

        self.batch_size_spin = QSpinBox(policy_group)
        self.batch_size_spin.setRange(1, 10)
        self.batch_size_spin.setValue(max(1, min(10, ui_preferences.get_int(PREF_BATCH_SIZE, 3))))
        self.batch_size_spin.setToolTip(
            "Сколько просроченных источников можно проверить за один фоновый проход. "
            "Между проходами планировщик делает паузу."
        )
        form.addRow("Источников за проход:", self.batch_size_spin)
        root.addWidget(policy_group)

        note = QLabel(
            "Проверяется только оглавление (TOC): сначала обычный HTTP, затем browser fetch и только при необходимости Chrome.\n"
            "Фоновая проверка не собирает текст, не запускает перевод и не публикует главы. "
            "Завершённые и архивные проекты пропускаются. Ошибки получают увеличивающуюся паузу перед повтором.\n"
            "В карточке проекта можно отключить автопроверку отдельно для конкретного источника.",
            self,
        )
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        self.enabled_checkbox.toggled.connect(lambda value: ui_preferences.set(PREF_ENABLED, bool(value)))
        self.interval_combo.currentIndexChanged.connect(self._save_interval)
        self.batch_size_spin.valueChanged.connect(lambda value: ui_preferences.set(PREF_BATCH_SIZE, int(value)))

    def _save_interval(self, _index: int) -> None:
        ui_preferences.set(PREF_INTERVAL_HOURS, int(self.interval_combo.currentData() or 6))


__all__ = [
    "PREF_BATCH_SIZE",
    "PREF_ENABLED",
    "PREF_INTERVAL_HOURS",
    "SourceMonitoringSettingsWidget",
]
