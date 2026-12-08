from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from full_cycle_app.storage.store import ProjectStore


class SourceChapterEditorDialog(QDialog):
    def __init__(self, *, store: ProjectStore, chapter: dict, parent=None):
        # Открывает source-главу из БД и редактирует только отдельную пользовательскую копию.
        super().__init__(parent)
        self._store = store
        self._chapter = dict(chapter)
        self._project_source_id = int(chapter.get("project_source_id") or 0)
        self._chapter_index = int(chapter.get("chapter_index") or 0)
        self._chapter_indexes: list[int] = []
        self._recollect_index = 0
        self._build_ui()
        self._reload_navigation_indexes()
        self._load_chapter()

    @property
    def recollect_chapter_index(self) -> int:
        """Номер главы, которую пользователь попросил заново собрать после закрытия редактора."""
        return int(self._recollect_index or 0)

    def _build_ui(self) -> None:
        # Редактор китайского текста: навигация по сохранённым главам, пересбор исходника, copy/edit/export.
        self.resize(1050, 760)
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        title_row = QHBoxLayout()
        self.prev_button = QPushButton("←")
        self.prev_button.setFixedWidth(42)
        self.prev_button.setToolTip("Предыдущая собранная source-глава")
        self.prev_button.clicked.connect(lambda: self._navigate(-1))
        self.next_button = QPushButton("→")
        self.next_button.setFixedWidth(42)
        self.next_button.setToolTip("Следующая собранная source-глава")
        self.next_button.clicked.connect(lambda: self._navigate(1))
        self.title_label = QLabel()
        font = self.title_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        self.title_label.setFont(font)
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_row.addWidget(self.prev_button)
        title_row.addWidget(self.next_button)
        title_row.addWidget(self.title_label, 1)
        root.addLayout(title_row)

        meta_row = QHBoxLayout()
        self.meta_label = QLabel()
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.recollect_button = QPushButton("↻ Пересобрать эту главу из источника")
        self.recollect_button.setToolTip(
            "Закрыть редактор и заново скачать исходный текст только этой главы. "
            "Ручная edited-копия в БД не удаляется."
        )
        self.recollect_button.clicked.connect(self._request_recollect)
        meta_row.addWidget(self.meta_label, 1)
        meta_row.addWidget(self.recollect_button)
        root.addLayout(meta_row)

        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.editor.textChanged.connect(self._update_status)
        root.addWidget(self.editor, 1)

        self.status_label = QLabel()
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Сохранить копию")
        self.save_button.clicked.connect(self._save_copy)
        self.export_button = QPushButton("Экспорт TXT")
        self.export_button.clicked.connect(self._export_txt)
        self.reset_button = QPushButton("Вернуть оригинал")
        self.reset_button.clicked.connect(self._restore_original_in_editor)
        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        actions.addWidget(self.export_button)
        actions.addWidget(self.reset_button)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        root.addLayout(actions)

    def _reload_navigation_indexes(self) -> None:
        rows = self._store.list_source_chapter_metadata(self._project_source_id)
        self._chapter_indexes = sorted({
            int(row.get("chapter_index") or 0)
            for row in rows
            if int(row.get("chapter_index") or 0) > 0
            and (int(row.get("text_len") or 0) > 0 or int(row.get("edited_text_len") or 0) > 0)
        })
        if self._chapter_index > 0 and self._chapter_index not in self._chapter_indexes:
            self._chapter_indexes.append(self._chapter_index)
            self._chapter_indexes.sort()
        self._update_navigation_state()

    def _update_navigation_state(self) -> None:
        try:
            pos = self._chapter_indexes.index(self._chapter_index)
        except ValueError:
            pos = -1
        self.prev_button.setEnabled(pos > 0)
        self.next_button.setEnabled(0 <= pos < len(self._chapter_indexes) - 1)

    def _load_chapter(self) -> None:
        # Загружает сохранённую копию при её наличии, иначе показывает неизменённый parser source_text.
        title = str(self._chapter.get("chapter_title") or f"Глава {self._chapter_index}")
        url = str(self._chapter.get("chapter_url") or "")
        original = str(self._chapter.get("source_text") or "")
        normalized = str(self._chapter.get("normalized_source_text") or "")
        edited_at = str(self._chapter.get("edited_at") or "").strip()
        edited = str(self._chapter.get("edited_source_text") or "")
        current = edited if edited_at else (normalized or original)
        self.setWindowTitle(f"Источник #{self._chapter_index} — {title}")
        self.title_label.setText(title)
        self.meta_label.setText(f"Глава #{self._chapter_index} | {url or 'URL не указан'}")
        self.editor.setPlainText(current)
        self.editor.document().setModified(False)
        self._update_navigation_state()
        self._update_status()

    def _confirm_leave_current(self) -> bool:
        if not self.editor.document().isModified():
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Несохранённые изменения")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("В текущей source-главе есть несохранённые изменения.")
        save_btn = box.addButton("Сохранить копию", QMessageBox.ButtonRole.AcceptRole)
        discard_btn = box.addButton("Не сохранять", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_btn)
        box.exec()
        if box.clickedButton() == save_btn:
            return bool(self._save_copy(show_message=False))
        return box.clickedButton() == discard_btn

    def _navigate(self, direction: int) -> None:
        if not self._chapter_indexes or not self._confirm_leave_current():
            return
        try:
            pos = self._chapter_indexes.index(self._chapter_index)
        except ValueError:
            return
        target_pos = pos + (-1 if int(direction) < 0 else 1)
        if not (0 <= target_pos < len(self._chapter_indexes)):
            return
        target_index = int(self._chapter_indexes[target_pos])
        chapter = self._store.get_source_chapter(self._project_source_id, target_index)
        if not chapter:
            QMessageBox.warning(self, "Источник", f"Source-глава #{target_index} не найдена в БД")
            self._reload_navigation_indexes()
            return
        self._chapter = dict(chapter)
        self._chapter_index = target_index
        self._load_chapter()

    def _request_recollect(self) -> None:
        if not self._confirm_leave_current():
            return
        self._recollect_index = int(self._chapter_index)
        self.accept()

    def _save_copy(self, *, show_message: bool = True) -> bool:
        # Сохраняет текущий текст в edited_source_text, не изменяя исходный source_text parser-а.
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Источник", "Нельзя сохранить пустую отредактированную копию")
            return False
        self._store.save_source_chapter_edit(
            project_source_id=self._project_source_id,
            chapter_index=self._chapter_index,
            edited_text=text,
        )
        updated = self._store.get_source_chapter(self._project_source_id, self._chapter_index)
        if updated:
            self._chapter = dict(updated)
        self.editor.document().setModified(False)
        self._update_status()
        if show_message:
            QMessageBox.information(self, "Источник", "Отредактированная копия сохранена в БД")
        return True

    def _export_txt(self) -> None:
        # Экспортирует текущий текст редактора в UTF-8 TXT без изменения данных в БД.
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.information(self, "Источник", "Текст главы пуст")
            return
        default_name = self._build_txt_filename()
        out_path, _ = QFileDialog.getSaveFileName(self, "Экспорт source-главы в TXT", default_name, "Text files (*.txt)")
        if not out_path:
            return
        try:
            Path(out_path).write_text(text, encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Экспорт TXT", f"Не удалось сохранить TXT:\n{exc}")
            return
        self.status_label.setText(f"TXT сохранён: {out_path}")

    def _restore_original_in_editor(self) -> None:
        # Возвращает в поле редактора оригинальный parser source_text, не удаляя сохранённую копию из БД.
        original = str(self._chapter.get("source_text") or "")
        self.editor.setPlainText(original)
        self.editor.document().setModified(True)
        self._update_status()

    def _build_txt_filename(self) -> str:
        # Строит безопасное имя TXT из номера и названия source-главы.
        title = str(self._chapter.get("chapter_title") or "").strip()
        safe_title = re.sub(r'[<>:"/\\|?*]+', "_", title).strip(" ._")
        if not safe_title:
            safe_title = f"chapter_{self._chapter_index}"
        return f"{self._chapter_index:04d} - {safe_title}.txt"

    def _update_status(self) -> None:
        # Показывает длину текущего текста, наличие сохранённой копии и несохранённые правки.
        chars = len(self.editor.toPlainText())
        edited_at = str(self._chapter.get("edited_at") or "").strip()
        normalized_status = str(self._chapter.get("normalization_status") or "").strip()
        if edited_at:
            copy_state = "ручная копия сохранена"
        elif str(self._chapter.get("normalized_source_text") or "").strip():
            copy_state = f"нормализованная рабочая копия ({normalized_status or 'normalized'})"
        else:
            copy_state = "parser-original"
        dirty = " | есть несохранённые изменения" if self.editor.document().isModified() else ""
        self.status_label.setText(f"Символов: {chars} | {copy_state}{dirty}")


class ManualSourceChapterEditorDialog(QDialog):
    """Paste/save Chinese source text for one TOC chapter without running the parser."""

    def __init__(
        self,
        *,
        store: ProjectStore,
        project_source_id: int,
        chapter_index: int,
        chapter_title: str,
        chapter_url: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._store = store
        self._project_source_id = int(project_source_id or 0)
        self._chapter_index = int(chapter_index or 0)
        self._chapter_title = str(chapter_title or f"Глава {self._chapter_index}").strip()
        self._chapter_url = str(chapter_url or "").strip()
        self.saved = False
        self._build_ui()
        self._load_existing_text()

    def _build_ui(self) -> None:
        self.resize(1050, 760)
        self.setWindowTitle(f"Ручной китайский текст — глава #{self._chapter_index}")
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        title = QLabel(self._chapter_title)
        font = title.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        title.setFont(font)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(title)

        meta = QLabel(
            f"Глава #{self._chapter_index} | {self._chapter_url or 'URL не указан'}\n"
            "Вставьте только китайский текст главы. Название берётся из TOC."
        )
        meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(meta)

        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.editor.setPlaceholderText("Вставьте китайский текст главы сюда…")
        self.editor.textChanged.connect(self._update_status)
        root.addWidget(self.editor, 1)

        self.status_label = QLabel()
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Сохранить текст")
        self.save_button.clicked.connect(self._save)
        close_button = QPushButton("Отмена")
        close_button.clicked.connect(self.reject)
        actions.addWidget(self.save_button)
        actions.addStretch(1)
        actions.addWidget(close_button)
        root.addLayout(actions)

    def _load_existing_text(self) -> None:
        chapter = self._store.get_source_chapter(self._project_source_id, self._chapter_index)
        if chapter:
            edited_at = str(chapter.get("edited_at") or "").strip()
            text = (
                str(chapter.get("edited_source_text") or "")
                if edited_at
                else str(chapter.get("normalized_source_text") or chapter.get("source_text") or "")
            )
            if text:
                self.editor.setPlainText(text)
                self.editor.selectAll()
        self.editor.document().setModified(False)
        self._update_status()

    def _save(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Ручной текст", "Нельзя сохранить пустой текст главы")
            return
        existing = self._store.get_source_chapter(self._project_source_id, self._chapter_index)
        if existing and (str(existing.get("source_text") or "").strip() or str(existing.get("edited_at") or "").strip()):
            # Preserve parser original and make the pasted text the explicit working override.
            self._store.save_source_chapter_edit(
                project_source_id=self._project_source_id,
                chapter_index=self._chapter_index,
                edited_text=text,
            )
        else:
            # Missing/error TOC row: manual paste becomes the source payload and is immediately usable by translation.
            self._store.save_source_chapters(
                project_source_id=self._project_source_id,
                chapters=[
                    {
                        "chapter_index": self._chapter_index,
                        "chapter_title": self._chapter_title,
                        "chapter_url": self._chapter_url,
                        "source_text": text,
                        "parse_status": "saved",
                        "parse_error": "",
                    }
                ],
            )
        self.saved = True
        self.editor.document().setModified(False)
        self.accept()

    def _update_status(self) -> None:
        self.status_label.setText(f"Символов: {len(self.editor.toPlainText())}")
