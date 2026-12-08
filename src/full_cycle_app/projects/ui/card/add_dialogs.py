from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
)
from full_cycle_app.common.utils import detect_chrome_exe
from pathlib import Path

class AddProjectDialog(QDialog):
    def __init__(self, *, account_login: str, parent=None):
        # Создаёт проект внутри уже выбранного Rulate-аккаунта без возможности сменить владельца в диалоге.
        super().__init__(parent)
        self.setWindowTitle("Добавить проект")
        self.setModal(True)
        self.resize(620, 160)

        layout = QFormLayout(self)
        owner = QLabel(str(account_login or "—"))
        owner_font = owner.font()
        owner_font.setBold(True)
        owner.setFont(owner_font)
        layout.addRow("Аккаунт Rulate:", owner)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://tl.rulate.ru/book/150269")
        layout.addRow("Книга Rulate:", self.url_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def get_url(self) -> str:
        # Возвращает введённую ссылку без дополнительной интерпретации UI-слоем.
        return (self.url_edit.text() or "").strip()


class AddSourceDialog(QDialog):
    def __init__(self, parent=None):
        # Создаёт диалог добавления source URL к выбранному Rulate-проекту.
        super().__init__(parent)
        self.setWindowTitle("Добавить источник")
        self.setModal(True)
        self.resize(720, 220)

        layout = QFormLayout(self)
        self.source_url = QLineEdit()
        self.source_url.setPlaceholderText("https://101kks.com/book/8011.html")
        layout.addRow("Источник:", self.source_url)

        self.chrome_exe = QLineEdit(detect_chrome_exe() or "")
        chrome_row = QHBoxLayout()
        chrome_row.addWidget(self.chrome_exe, 1)
        pick = QPushButton("Обзор")
        pick.clicked.connect(self._pick_chrome)
        chrome_row.addWidget(pick)
        layout.addRow("Chrome:", chrome_row)

        self.profile_dir = QLineEdit(str(Path.cwd() / "data" / "china_scan_profile"))
        layout.addRow("Chrome profile:", self.profile_dir)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Собрать TOC")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _pick_chrome(self) -> None:
        # Позволяет выбрать chrome.exe для existing external Chrome session.
        path, _ = QFileDialog.getOpenFileName(self, "Выбери chrome.exe", "", "Chrome (chrome.exe);;All files (*.*)")
        if path:
            self.chrome_exe.setText(path)

    def get_data(self) -> dict:
        # Возвращает параметры source scan выбранного проекта.
        return {
            "source_url": (self.source_url.text() or "").strip(),
            "chrome_exe": (self.chrome_exe.text() or "").strip(),
            "profile_dir": (self.profile_dir.text() or "").strip(),
        }


__all__ = [name for name in globals() if not name.startswith('__')]
