"""Read-only, offline preview of a single Rulate chapter saved in SQLite."""
from __future__ import annotations
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QTextBrowser, QVBoxLayout


class RulateLocalChapterViewer(QDialog):
    def __init__(self, *, chapter_title: str, chapter_html: str, fetched_at: str = "", previous_error: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Собранная глава Rulate — {chapter_title}")
        self.resize(900, 670)
        layout = QVBoxLayout(self)
        heading = QLabel(chapter_title, self)
        heading.setWordWrap(True)
        heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(heading)
        note = "Локальная копия из базы данных. Интернет не требуется."
        if fetched_at:
            note += f"  Собрана: {fetched_at}."
        if previous_error:
            note += "  Последняя попытка обновления завершилась ошибкой."
        note_label = QLabel(note, self)
        note_label.setWordWrap(True)
        layout.addWidget(note_label)
        self.reader = QTextBrowser(self)
        self.reader.setOpenLinks(False)
        self.reader.setOpenExternalLinks(False)
        self.reader.setHtml(chapter_html)
        layout.addWidget(self.reader, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
