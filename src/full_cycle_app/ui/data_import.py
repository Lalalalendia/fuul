from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.config.paths import (
    DataMigrationInsufficientSpace,
    app_data_dir,
    cancel_pending_legacy_import,
    inspect_legacy_program_folder,
    pending_legacy_import_info,
    stage_legacy_program_import,
)


def _format_bytes(value: int) -> str:
    size = float(max(0, int(value or 0)))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            break
        size /= 1024.0
    if unit == "B":
        return f"{int(size)} {unit}"
    return f"{size:.1f} {unit}"


class LegacyDataImportWidget(QWidget):
    """Manual, deterministic import of a previous FullCycleApp installation."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._last_selected = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        intro = QLabel(
            "Выбери папку старой программы. Приложение само найдёт внутри неё рабочий каталог data, "
            "перенесёт актуальные БД, настройки, исходники и состояние переводов, но не будет копировать "
            "старые backup/recovery и тяжёлые diagnostics.\n\n"
            "Импорт подготавливается безопасно и применяется при следующем запуске до открытия SQLite."
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        current_box = QGroupBox("Текущие данные")
        current_layout = QGridLayout(current_box)
        current_layout.addWidget(QLabel("Папка data:"), 0, 0)
        self.current_path = QLabel(str(app_data_dir()))
        self.current_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.current_path.setWordWrap(True)
        current_layout.addWidget(self.current_path, 0, 1)
        root.addWidget(current_box)

        buttons = QGridLayout()
        self.choose_button = QPushButton("📂 Выбрать старую программу и импортировать")
        self.choose_button.clicked.connect(self._choose_and_stage)
        buttons.addWidget(self.choose_button, 0, 0)
        self.cancel_button = QPushButton("Отменить подготовленный импорт")
        self.cancel_button.clicked.connect(self._cancel_pending)
        buttons.addWidget(self.cancel_button, 0, 1)
        root.addLayout(buttons)

        self.status = QPlainTextEdit(self)
        self.status.setReadOnly(True)
        self.status.setMinimumHeight(220)
        root.addWidget(self.status, 1)
        self._refresh_pending_status()

    def _refresh_pending_status(self) -> None:
        pending = pending_legacy_import_info()
        if not pending:
            self.cancel_button.setEnabled(False)
            if not self.status.toPlainText().strip():
                self.status.setPlainText("Подготовленного импорта нет.")
            return
        self.cancel_button.setEnabled(True)
        if pending.get("error"):
            self.status.setPlainText(str(pending.get("error")))
            return
        lines = [
            "ИМПОРТ ПОДГОТОВЛЕН И БУДЕТ ПРИМЕНЁН ПРИ СЛЕДУЮЩЕМ ЗАПУСКЕ.",
            "",
            f"Источник: {pending.get('source') or '-'}",
            f"Файлов: {int(pending.get('files') or 0)}",
            f"Размер: {_format_bytes(int(pending.get('bytes') or 0))}",
            f"Пропущено истории: {int(pending.get('skipped_files') or 0)} файлов / "
            f"{_format_bytes(int(pending.get('skipped_bytes') or 0))}",
            "",
            "Закрой программу и запусти её снова. Текущая папка data будет сохранена рядом как "
            "data_before_legacy_import_YYYYMMDD_HHMMSS.",
        ]
        self.status.setPlainText("\n".join(lines))

    def _choose_and_stage(self) -> None:
        start = self._last_selected or str(Path.home())
        selected = QFileDialog.getExistingDirectory(
            self,
            "Выбери папку старой FullCycleApp",
            start,
            QFileDialog.Option.ShowDirsOnly,
        )
        if not selected:
            return
        self._last_selected = selected

        try:
            info = inspect_legacy_program_folder(selected)
        except Exception as exc:
            QMessageBox.warning(self, "Импорт старых данных", f"Не удалось распознать старую программу:\n{exc}")
            return

        markers = dict(info.get("markers") or {})
        found = []
        labels = {
            "projects_db": "projects.sqlite3",
            "diagnostics_db": "diagnostics.sqlite3",
            "source_db": "source_parser/china_projects.db",
            "gemini_settings": "Gemini settings",
            "gemini_ledger": "Gemini RPD ledger",
            "ui_preferences": "UI preferences",
        }
        for key, label in labels.items():
            if markers.get(key):
                found.append(label)
        found_text = ", ".join(found) if found else "рабочие файлы приложения"

        message = (
            f"Найдена старая папка данных:\n{info['source_data_dir']}\n\n"
            f"Будет перенесено: {int(info['files'])} файлов, {_format_bytes(int(info['bytes']))}.\n"
            f"Gemini-проектов: {int(info.get('gemini_projects') or 0)}.\n"
            f"Найдено: {found_text}.\n\n"
            f"Не будет перенесено: {int(info['skipped_files'])} исторических backup/recovery/diagnostic файлов "
            f"({_format_bytes(int(info['skipped_bytes']))}).\n\n"
            "Текущие данные не будут заменены сейчас. Импорт применится только при следующем запуске, "
            "а прежняя папка data будет сохранена как rollback-копия.\n\nПродолжить?"
        )
        answer = QMessageBox.question(
            self,
            "Импорт старой программы",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = stage_legacy_program_import(selected)
        except DataMigrationInsufficientSpace as exc:
            QMessageBox.critical(
                self,
                "Недостаточно места",
                "Не хватает свободного места для безопасной подготовительной копии.\n\n"
                f"Нужно: {_format_bytes(exc.required_bytes)}\n"
                f"Свободно: {_format_bytes(exc.free_bytes)}\n\n"
                "Текущие данные не изменены.",
            )
            return
        except Exception as exc:
            QMessageBox.critical(self, "Импорт старых данных", f"Не удалось подготовить импорт:\n{exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()

        self._refresh_pending_status()
        QMessageBox.information(
            self,
            "Импорт подготовлен",
            "Старые данные проверены и подготовлены.\n\n"
            "Закрой FullCycleApp и запусти снова. На следующем запуске приложение само установит "
            "подготовленные данные до открытия БД.\n\n"
            f"Источник: {result.get('source')}",
        )

    def _cancel_pending(self) -> None:
        if not pending_legacy_import_info():
            self._refresh_pending_status()
            return
        answer = QMessageBox.question(
            self,
            "Отмена импорта",
            "Удалить подготовленную копию старых данных? Текущие данные приложения не изменятся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        cancel_pending_legacy_import()
        self.status.clear()
        self._refresh_pending_status()
