from __future__ import annotations

import re
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import QDialog, QMessageBox, QTextEdit
from full_cycle_app.quality.ui.highlight import qc_highlight_ranges
from full_cycle_app.sources.chapter_titles import extract_translated_title_from_html, strip_leading_translated_title

class PersistenceEditorActions:
    def _editor_for_tab(self, index: int):
        # Возвращает текстовый редактор заданной вкладки или None для режима сопоставления.
        if int(index) == 0:
            return self.preview_edit
        if int(index) == 1:
            return self.rich_edit
        if int(index) == 2:
            return self.code_edit
        return None

    def _capture_editor_scroll_ratio(self, editor) -> float:
        # Сохраняет вертикальную позицию как долю документа, чтобы переносить её между разными представлениями.
        if editor is None:
            return self._editor_scroll_ratio
        scroll = editor.verticalScrollBar()
        maximum = int(scroll.maximum() or 0)
        if maximum <= 0:
            return 0.0
        return max(0.0, min(1.0, float(scroll.value()) / float(maximum)))

    def _restore_editor_scroll_ratio(self, tab_index: int, ratio: float) -> None:
        # Восстанавливает эквивалентное место только если пользователь всё ещё находится на целевой вкладке.
        if self.editor_tabs.currentIndex() != int(tab_index):
            return
        editor = self._editor_for_tab(tab_index)
        if editor is None:
            return
        scroll = editor.verticalScrollBar()
        maximum = int(scroll.maximum() or 0)
        scroll.setValue(int(round(maximum * max(0.0, min(1.0, float(ratio))))))

    def _on_editor_tab_changed(self, index: int) -> None:
        # Материализует выбранный lazy-view и переносит вертикальную позицию между представлениями.
        previous_editor = self._editor_for_tab(self._last_editor_tab_index)
        if previous_editor is not None:
            self._editor_scroll_ratio = self._capture_editor_scroll_ratio(previous_editor)
        self._last_editor_tab_index = int(index)
        self._invalidate_inactive_editor_tabs(index)
        self._materialize_editor_tab(index)
        self._clear_foreign_highlight()
        if self._suppress_editor_scroll_restore_once:
            self._suppress_editor_scroll_restore_once = False
            return
        if self._editor_for_tab(index) is not None:
            ratio = self._editor_scroll_ratio
            QTimer.singleShot(0, lambda tab_index=int(index), value=ratio: self._restore_editor_scroll_ratio(tab_index, value))

    def _active_text_edit(self):
        # Возвращает QTextEdit/QPlainTextEdit активной вкладки для поиска и подсветки чужих символов.
        editor = self._editor_for_tab(self.editor_tabs.currentIndex())
        return editor if editor is not None else self.code_edit

    def _find_foreign(self) -> None:
        # Ищет латиницу/CJK в активном представлении и подсвечивает найденные позиции как reimport live-editor.
        editor = self._active_text_edit()
        text = editor.toPlainText() or ""
        patterns: list[tuple[str, re.Pattern]] = []
        if self.check_latin.isChecked():
            patterns.append(("latin", self.LATIN_RE))
        if self.check_cjk.isChecked():
            patterns.append(("cjk", self.CJK_RE))
        matches: list[tuple[int, int, str]] = []
        for kind, pattern in patterns:
            matches.extend((match.start(), match.end(), kind) for match in pattern.finditer(text))
        matches.sort(key=lambda item: item[0])
        self._foreign_matches = matches
        self._foreign_index = 0 if matches else -1
        self._apply_foreign_highlights()
        if matches:
            self._focus_foreign()
        else:
            self.foreign_status.setText("Найдено: 0")

    def _qc_body_for_highlight(self) -> str:
        # Возвращает тот же body без ведущего заголовка, относительно которого QC сохраняет позиции проблем.
        if self._current_chapter_index <= 0:
            return ""
        plain_text = self._current_plain_text()
        raw_title = extract_translated_title_from_html(self._current_html(), plain_text) or self.title_edit.text()
        return strip_leading_translated_title(plain_text, raw_title)

    def _apply_qc_highlights(self, qc: dict) -> None:
        # Сохраняет постоянные жёлтые строки всех локализуемых QC-проблем и обновляет оба текстовых представления.
        issues = [item for item in ((qc or {}).get("issues") or []) if isinstance(item, dict)]
        body = self._qc_body_for_highlight()
        self._qc_highlight_ranges = qc_highlight_ranges(self.rich_edit.toPlainText() or "", body, issues)
        self._apply_combined_highlights()

    def _qc_selections_for(self, editor) -> list:
        # Строит жёлтые ExtraSelection для текущего QTextEdit, не меняя пользовательское выделение и курсор.
        if editor not in {self.preview_edit, self.rich_edit}:
            return []
        target_text = editor.toPlainText() or ""
        body = self._qc_body_for_highlight()
        issues = [item for item in ((self._current_live_qc or self._qc_from_chapter(self._current_chapter)).get("issues") or []) if isinstance(item, dict)]
        ranges = qc_highlight_ranges(target_text, body, issues)
        selections = []
        for start, end in ranges:
            selection = QTextEdit.ExtraSelection()
            cursor = editor.textCursor()
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection.cursor = cursor
            fmt = QTextCharFormat()
            fmt.setBackground(QColor("#FFF59D"))
            selection.format = fmt
            selections.append(selection)
        return selections

    def _foreign_selections_for(self, editor) -> list:
        # Строит временную подсветку поиска латиницы/CJK только для активного представления.
        if editor is not self._active_text_edit():
            return []
        selections = []
        for start, end, kind in self._foreign_matches[:8000]:
            selection = QTextEdit.ExtraSelection()
            cursor = editor.textCursor()
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection.cursor = cursor
            fmt = QTextCharFormat()
            fmt.setBackground(QColor("#FFF59D") if kind == "latin" else QColor("#FFCDD2"))
            selection.format = fmt
            selections.append(selection)
        return selections

    def _apply_combined_highlights(self) -> None:
        # Объединяет постоянный QC-слой и временный поиск, чтобы setExtraSelections не стирал один другим.
        for editor in (self.preview_edit, self.rich_edit, self.code_edit):
            editor.setExtraSelections(self._qc_selections_for(editor) + self._foreign_selections_for(editor))

    def _apply_foreign_highlights(self) -> None:
        # Обновляет временный слой поиска, сохраняя постоянную жёлтую QC-подсветку.
        self._apply_combined_highlights()

    def _focus_foreign(self) -> None:
        # Прокручивает активный редактор к текущему найденному символу и обновляет счётчик.
        if not self._foreign_matches or self._foreign_index < 0:
            return
        editor = self._active_text_edit()
        start, end, _kind = self._foreign_matches[self._foreign_index]
        cursor = editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.ensureCursorVisible()
        latin = sum(1 for _start, _end, kind in self._foreign_matches if kind == "latin")
        cjk = len(self._foreign_matches) - latin
        self.foreign_status.setText(f"{self._foreign_index + 1}/{len(self._foreign_matches)} | лат:{latin} cjk:{cjk}")

    def _goto_next_foreign(self) -> None:
        # Переходит к следующему найденному чужому символу по кругу.
        if not self._foreign_matches:
            return
        self._foreign_index = (self._foreign_index + 1) % len(self._foreign_matches)
        self._focus_foreign()

    def _goto_prev_foreign(self) -> None:
        # Переходит к предыдущему найденному чужому символу по кругу.
        if not self._foreign_matches:
            return
        self._foreign_index = (self._foreign_index - 1) % len(self._foreign_matches)
        self._focus_foreign()

    def _clear_foreign_highlight(self) -> None:
        # Сбрасывает только временный поиск и немедленно восстанавливает постоянный QC-слой.
        self._foreign_matches = []
        self._foreign_index = -1
        self.foreign_status.clear()
        ready = True
        for name in ("preview_edit", "rich_edit", "code_edit"):
            editor = getattr(self, name, None)
            if editor is None:
                ready = False
                break
        if ready:
            self._apply_combined_highlights()

    def reject(self) -> None:
        # Запрашивает подтверждение закрытия окна, если текущая глава имеет несохранённые правки.
        if getattr(self, "_alice_selection_thread", None) is not None:
            QMessageBox.information(self, "Alice", "Сначала дождитесь завершения или остановите текущий Alice-запрос")
            return
        if self._dirty:
            answer = QMessageBox.question(
                self,
                "Несохранённые изменения",
                "Закрыть редактор и потерять несохранённые изменения?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        QDialog.reject(self)

