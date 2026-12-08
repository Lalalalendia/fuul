from __future__ import annotations

import re
from PyQt6.QtGui import QFont as QtGuiFont, QTextCharFormat
from PyQt6.QtWidgets import QFileDialog, QMessageBox
from full_cycle_app.sources.chapter_titles import editor_chapter_title
from full_cycle_app.translation.text_replace import TextReplaceOptions, count_text_matches, replace_visible_html_text
from pathlib import Path
from .search_replace import _SearchReplaceDialog

class QcEditorActions:
    def _delete_current_translation(self) -> None:
        # Удаляет текущий локальный перевод после подтверждения и оставляет source/Rulate данные нетронутыми.
        chapter_index = int(self._current_chapter_index or 0)
        if chapter_index <= 0:
            QMessageBox.information(self, "Удаление главы", "Сначала выберите переведённую главу")
            return
        if int((self._current_chapter or {}).get("translated_text_len") or 0) <= 0:
            QMessageBox.information(self, "Удаление главы", "У выбранной главы пока нет локального перевода")
            return
        answer = QMessageBox.warning(
            self,
            "Удалить главу из редактора?",
            f"Удалить локальный перевод главы #{chapter_index}?\n\n"
            "Исходный текст останется в БД, глава на Rulate не изменится. "
            "Несохранённые правки этой главы будут потеряны.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._store.clear_chapter_translation(
                project_source_id=self._project_source_id,
                chapter_index=chapter_index,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Удаление главы", str(exc))
            return
        self._dirty = False
        self._current_chapter_index = 0
        self._current_chapter = None
        self._initial_chapter_index = chapter_index
        self._load_chapters()
        self._select_chapter(chapter_index)
        self.status_label.setText(
            f"🗑 Локальный перевод главы #{chapter_index} удалён; строка оставлена красной для ручного заполнения"
        )

    def _selected_text_for_search_replace(self) -> str:
        # Забирает текущее пользовательское выделение из активного preview/rich/code редактора.
        editor = self._active_text_edit()
        cursor = editor.textCursor()
        if not cursor.hasSelection():
            return ""
        selected = cursor.selectedText().replace("\u2029", " ").replace("\u2028", " ")
        return " ".join(selected.split()).strip()

    def _open_search_replace(self) -> None:
        # Открывает единственное немодальное окно поиска/замены и подставляет выделенный текст в поле поиска.
        selected_text = self._selected_text_for_search_replace()
        dialog = self._search_replace_dialog
        if dialog is not None and dialog.isVisible():
            if selected_text:
                dialog.search_edit.setText(selected_text)
                dialog.search_edit.selectAll()
            dialog.raise_()
            dialog.activateWindow()
            dialog.search_edit.setFocus()
            return
        dialog = _SearchReplaceDialog(self)
        if selected_text:
            dialog.search_edit.setText(selected_text)
            dialog.search_edit.selectAll()
        dialog.destroyed.connect(lambda _obj=None: setattr(self, "_search_replace_dialog", None))
        self._search_replace_dialog = dialog
        dialog.show()
        dialog.search_edit.setFocus()

    def _search_translation_matches(self, options: TextReplaceOptions, *, entire_book: bool) -> list[dict]:
        # Ищет совпадения по plain-text snapshot и учитывает несохранённую текущую главу без записи в БД.
        count_text_matches("", options)
        if not entire_book:
            if self._current_chapter_index <= 0:
                return []
            count = count_text_matches(self._current_plain_text(), options)
            if count <= 0:
                return []
            chapter = self._current_chapter or {}
            return [{
                "chapter_index": self._current_chapter_index,
                "chapter_title": self.title_edit.text() or editor_chapter_title(
                    self._current_chapter_index,
                    str(chapter.get("chapter_title") or ""),
                    str(chapter.get("translated_html") or ""),
                    str(chapter.get("translated_text") or ""),
                ),
                "count": count,
            }]
        rows = self._store.list_translated_chapter_texts(self._project_source_id)
        results: list[dict] = []
        for row in rows:
            chapter_index = int(row.get("chapter_index") or 0)
            text = str(row.get("translated_text") or "")
            if self._dirty and chapter_index == self._current_chapter_index:
                text = self._current_plain_text()
            count = count_text_matches(text, options)
            if count > 0:
                results.append({
                    "chapter_index": chapter_index,
                    "chapter_title": editor_chapter_title(
                        chapter_index,
                        str(row.get("chapter_title") or ""),
                        str(row.get("translated_html_head") or ""),
                        text,
                    ),
                    "count": count,
                })
        return results

    def _replace_translation_matches(self, options: TextReplaceOptions, *, entire_book: bool) -> str | None:
        # Применяет замену либо к editable snapshot текущей главы, либо transaction-ом ко всей книге.
        count_text_matches("", options)
        if not entire_book:
            if self._current_chapter_index <= 0:
                return "Сначала выберите главу"
            new_html, _new_text, replacements = replace_visible_html_text(self._current_html(), options)
            if replacements <= 0:
                return "Совпадений нет"
            self._set_html_everywhere(new_html)
            self._mark_dirty()
            return f"Заменено в текущей главе: {replacements}. Нажмите «Сохранить в БД»."

        matches = self._search_translation_matches(options, entire_book=True)
        if not matches:
            return "Совпадений нет"
        if self._dirty:
            choice = QMessageBox.warning(
                self,
                "Несохранённые изменения",
                "Перед массовой заменой текущая глава содержит несохранённые изменения.\n\n"
                "Сохранить их перед заменой?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if choice == QMessageBox.StandardButton.Cancel:
                return None
            if choice == QMessageBox.StandardButton.Save and not self._save_current_to_db(show_status=False):
                return None
            if choice == QMessageBox.StandardButton.Discard:
                self._dirty = False
        expected = sum(int(row.get("count") or 0) for row in matches)
        answer = QMessageBox.question(
            self,
            "Массовая замена",
            f"Заменить примерно {expected} совпадений в {len(matches)} главах?\n\n"
            "Изменённые главы получат статус «Отредактирована», а их старый QC/provenance будет сброшен.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return None
        current = int(self._current_chapter_index or 0)
        result = self._store.bulk_replace_chapter_translations(
            project_source_id=self._project_source_id,
            search=options.search,
            replacement=options.replacement,
            case_sensitive=options.case_sensitive,
            whole_word=options.whole_word,
            regex=options.regex,
        )
        self._dirty = False
        self._initial_chapter_index = current
        self._load_chapters()
        if current > 0 and self._chapters_model.row_for_chapter(current) >= 0:
            self._select_chapter(current)
        chapters = int(result.get("chapters") or 0)
        replacements = int(result.get("replacements") or 0)
        self.status_label.setText(f"🔁 Массовая замена: {replacements} замен в {chapters} главах")
        return f"Готово: {replacements} замен в {chapters} главах. Для них QC нужно проверить заново."

    def _request_select_chapter(self, chapter_index: int) -> None:
        # Выбирает главу из внешнего результата поиска через обычный selection path с защитой dirty-state.
        row = self._chapters_model.row_for_chapter(int(chapter_index or 0))
        if row < 0:
            return
        self.chapters_table.selectRow(row)
        self.chapters_table.scrollTo(self._chapters_model.index(row, 0))

    def _save_current(self) -> None:
        # Ручное сохранение завершает текущую главу и сразу открывает следующую строку полного source TOC.
        self._save_current_to_db(show_status=True, advance_after_save=True)

    def _reload_current(self) -> None:
        # Отбрасывает несохранённые изменения и снова читает текущую главу из БД.
        if self._current_chapter_index > 0:
            self._load_chapter(self._current_chapter_index)

    def _select_chapter(self, chapter_index: int) -> None:
        # Выбирает строку конкретной главы после reload таблицы и не меняет текущий DB identity.
        self._restoring_selection = True
        try:
            row = self._chapters_model.row_for_chapter(chapter_index)
            if row >= 0:
                self.chapters_table.selectRow(row)
        finally:
            self._restoring_selection = False
        self._load_chapter(chapter_index)

    def _safe_filename(self, suffix: str) -> str:
        # Строит безопасное имя экспортируемой главы из её номера и source-title.
        chapter = self._store.get_source_chapter(self._project_source_id, self._current_chapter_index) or {}
        title = str(chapter.get("chapter_title") or f"chapter_{self._current_chapter_index}")
        safe = re.sub(r'[<>:"/\\|?*]+', "_", title).strip(" ._") or f"chapter_{self._current_chapter_index}"
        return f"{self._current_chapter_index:04d} - {safe}.{suffix}"

    def _export_txt(self) -> None:
        # Экспортирует текущую рабочую версию перевода в UTF-8 TXT без изменения DB-state.
        if self._current_chapter_index <= 0:
            return
        text = self._current_plain_text()
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт перевода в TXT", self._safe_filename("txt"), "Text files (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Экспорт TXT", f"Не удалось сохранить TXT:\n{exc}")
            return
        self.status_label.setText(f"TXT сохранён: {path}")

    def _export_html(self) -> None:
        # Экспортирует текущую рабочую HTML-версию перевода без изменения project SQLite.
        if self._current_chapter_index <= 0:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт перевода в HTML", self._safe_filename("html"), "HTML files (*.html *.htm)")
        if not path:
            return
        try:
            Path(path).write_text(self._current_html(), encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, "Экспорт HTML", f"Не удалось сохранить HTML:\n{exc}")
            return
        self.status_label.setText(f"HTML сохранён: {path}")

    def _merge_char_format(self, fmt: QTextCharFormat) -> None:
        # Применяет rich-format к выделению либо текущему слову в визуальном редакторе.
        cursor = self.rich_edit.textCursor()
        if not cursor.hasSelection():
            cursor.select(cursor.SelectionType.WordUnderCursor)
            self.rich_edit.setTextCursor(cursor)
        cursor.mergeCharFormat(fmt)
        self.rich_edit.mergeCurrentCharFormat(fmt)

    def _toggle_bold(self) -> None:
        # Переключает жирное начертание в rich-редакторе.
        fmt = QTextCharFormat()
        fmt.setFontWeight(QtGuiFont.Weight.Normal if self.rich_edit.fontWeight() == QtGuiFont.Weight.Bold else QtGuiFont.Weight.Bold)
        self._merge_char_format(fmt)

    def _toggle_italic(self) -> None:
        # Переключает курсив в rich-редакторе.
        fmt = QTextCharFormat()
        fmt.setFontItalic(not self.rich_edit.fontItalic())
        self._merge_char_format(fmt)

    def _toggle_underline(self) -> None:
        # Переключает подчёркивание в rich-редакторе.
        fmt = QTextCharFormat()
        fmt.setFontUnderline(not self.rich_edit.fontUnderline())
        self._merge_char_format(fmt)

    def _clear_format(self) -> None:
        # Сбрасывает жирный/курсив/подчёркивание у текущего выделения.
        cursor = self.rich_edit.textCursor()
        if not cursor.hasSelection():
            return
        fmt = QTextCharFormat()
        fmt.setFontWeight(QtGuiFont.Weight.Normal)
        fmt.setFontItalic(False)
        fmt.setFontUnderline(False)
        self._merge_char_format(fmt)

