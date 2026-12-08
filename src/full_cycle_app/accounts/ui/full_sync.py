from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QVBoxLayout,
)

from full_cycle_app.ui.preferences import ui_preferences


STAGES = (
    ("books", "Книги аккаунта"),
    ("rulate", "Rulate TOC + статус"),
    ("sources", "Ссылки на оригиналы"),
    ("source_toc", "Оглавления источников"),
    ("stats", "Статистика"),
)


class AccountFullSyncSetupDialog(QDialog):
    def __init__(self, *, account: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Полная синхронизация аккаунта")
        self.resize(520, 430)
        root = QVBoxLayout(self)
        title = QLabel(f"Rulate-аккаунт: {str(account.get('login') or '')}")
        font = title.font(); font.setBold(True); title.setFont(font)
        root.addWidget(title)

        life = QGroupBox("Проекты")
        life_row = QHBoxLayout(life)
        self.active = QCheckBox("Активные"); self.active.setChecked(True)
        self.completed = QCheckBox("Завершённые"); self.completed.setChecked(True)
        self.archive = QCheckBox("Архив"); self.archive.setChecked(False)
        if ui_preferences.has("full_sync.lifecycle.active"):
            self.active.setChecked(ui_preferences.get_bool("full_sync.lifecycle.active", True))
        if ui_preferences.has("full_sync.lifecycle.completed"):
            self.completed.setChecked(ui_preferences.get_bool("full_sync.lifecycle.completed", True))
        if ui_preferences.has("full_sync.lifecycle.archive"):
            self.archive.setChecked(ui_preferences.get_bool("full_sync.lifecycle.archive", False))
        life_row.addWidget(self.active); life_row.addWidget(self.completed); life_row.addWidget(self.archive); life_row.addStretch(1)
        root.addWidget(life)

        stages_box = QGroupBox("Этапы")
        stages_layout = QFormLayout(stages_box)
        self.stage_checks: dict[str, QCheckBox] = {}
        for key, label in STAGES:
            chk = QCheckBox(label); chk.setChecked(True)
            if ui_preferences.has(f"full_sync.stage.{key}"):
                chk.setChecked(ui_preferences.get_bool(f"full_sync.stage.{key}", True))
            self.stage_checks[key] = chk
            stages_layout.addRow(chk)
        root.addWidget(stages_box)

        mode = QGroupBox("Режим")
        mode_layout = QVBoxLayout(mode)
        self.smart = QRadioButton("Умный — пропускать уже свежие/готовые этапы")
        self.force = QRadioButton("Принудительный — обновить выбранные этапы")
        self.smart.setChecked(True)
        if ui_preferences.has("full_sync.force"):
            force_mode = ui_preferences.get_bool("full_sync.force", False)
            self.force.setChecked(force_mode)
            self.smart.setChecked(not force_mode)
        mode_layout.addWidget(self.smart); mode_layout.addWidget(self.force)
        root.addWidget(mode)

        hint = QLabel(
            "Пайплайн выполняется последовательно. Ошибка одной книги внутри этапа не останавливает аккаунт. "
            "Текущий этап сохраняется в SQLite, поэтому незавершённый запуск можно продолжить после перезапуска."
        )
        hint.setWordWrap(True); hint.setStyleSheet("color:#666;")
        root.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Запустить")
        buttons.accepted.connect(self._accept_checked); buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _accept_checked(self) -> None:
        if not any(chk.isChecked() for chk in self.stage_checks.values()):
            return
        if not (self.active.isChecked() or self.completed.isChecked() or self.archive.isChecked()):
            return
        values = {
            "full_sync.lifecycle.active": self.active.isChecked(),
            "full_sync.lifecycle.completed": self.completed.isChecked(),
            "full_sync.lifecycle.archive": self.archive.isChecked(),
            "full_sync.force": self.force.isChecked(),
        }
        values.update({f"full_sync.stage.{key}": self.stage_checks[key].isChecked() for key, _label in STAGES})
        ui_preferences.update(values)
        self.accept()

    def options(self) -> dict:
        lifecycles = []
        if self.active.isChecked(): lifecycles.append("active")
        if self.completed.isChecked(): lifecycles.append("completed")
        if self.archive.isChecked(): lifecycles.append("archive")
        return {
            "lifecycles": lifecycles,
            "stages": [key for key, _label in STAGES if self.stage_checks[key].isChecked()],
            "force": bool(self.force.isChecked()),
        }
