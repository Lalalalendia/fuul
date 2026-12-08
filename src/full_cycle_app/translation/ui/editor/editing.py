from __future__ import annotations

import html
import json
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QListWidgetItem, QMessageBox
from bs4 import BeautifulSoup
from full_cycle_app.quality import STRUCTURE_QC_KEYS
from full_cycle_app.sources.chapter_titles import (
    editor_chapter_title,
    extract_translated_title_from_html,
    remove_duplicate_leading_translated_title_html,
    strip_leading_translated_title,
)

class EditingEditorActions:
    def _qc_from_chapter(self, chapter: dict | None) -> dict:
        # Разбирает сохранённый builder-QC переводной главы из JSON-колонки project SQLite.
        if not isinstance(chapter, dict):
            return {}
        raw = chapter.get("translation_qc_json")
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(str(raw or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _qc_status_text(self, qc: dict) -> str:
        # Формирует компактный статус QC для колонки оглавления редактора.
        if not qc:
            return "—"
        issues = [item for item in (qc.get("issues") or []) if isinstance(item, dict)]
        severity = str(qc.get("severity") or "ok")
        if severity == "error":
            return f"⛔ {len(issues)}"
        if severity == "warn":
            return f"⚠ {len(issues)}"
        return "OK"

    def _on_chapter_selected(self) -> None:
        # Не даёт потерять локальные правки при переключении и затем загружает выбранную главу из БД.
        if self._restoring_selection:
            return
        if getattr(self, "_alice_selection_thread", None) is not None:
            self._restore_current_selection()
            QMessageBox.information(self, "Alice", "Дождитесь завершения Alice-редакта выделенного фрагмента")
            return
        current = self.chapters_table.currentIndex()
        row = current.row() if current.isValid() else -1
        if row < 0:
            return
        new_index = self._chapters_model.chapter_index_at(row)
        if self._dirty and self._current_chapter_index and new_index != self._current_chapter_index:
            answer = QMessageBox.question(
                self,
                "Несохранённые изменения",
                "Есть несохранённые изменения. Переключить главу без сохранения?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._restore_current_selection()
                return
        self._load_chapter(new_index)

    def _load_chapter(self, chapter_index: int) -> None:
        # Перечитывает source-row из БД. Если target пуст, оставляет главу открытой как editable placeholder,
        # чтобы пользователь мог вручную вставить русский перевод и сохранить его в ту же DB-модель.
        chapter = self._store.get_source_chapter(self._project_source_id, int(chapter_index or 0))
        if not chapter:
            self._clear_editor()
            return
        self._current_chapter_index = int(chapter.get("chapter_index") or 0)
        self._editor_scroll_ratio = 0.0
        source_title = str(chapter.get("chapter_title") or "")
        translated_html = str(chapter.get("translated_html") or "")
        translated_text = str(chapter.get("translated_text") or "")
        has_translation = bool(translated_text.strip())
        if has_translation and not translated_html.strip():
            translated_html = "<p>" + html.escape(translated_text).replace("\n", "<br>") + "</p>"
        cleaned_html, cleaned_text, duplicate_removed = remove_duplicate_leading_translated_title_html(translated_html) if has_translation else (translated_html, translated_text, False)
        if has_translation and duplicate_removed:
            try:
                self._store.save_chapter_translation_cleanup(
                    project_source_id=self._project_source_id,
                    chapter_index=self._current_chapter_index,
                    translated_html=cleaned_html,
                    translated_text=cleaned_text,
                )
            except ValueError:
                duplicate_removed = False
            else:
                translated_html, translated_text = cleaned_html, cleaned_text
                chapter = dict(chapter)
                chapter["translated_html"] = translated_html
                chapter["translated_text"] = translated_text
                chapter["translated_text_len"] = len(translated_text)
                chapter["translation_qc_json"] = {}
        self._current_chapter = dict(chapter)
        self.delete_local_chapter_button.setEnabled(has_translation)
        self.export_txt_button.setEnabled(has_translation)
        self.export_html_button.setEnabled(has_translation)
        self._refresh_rulate_chapter_actions()
        raw_translated_title = extract_translated_title_from_html(translated_html, translated_text)
        display_title = editor_chapter_title(
            self._current_chapter_index,
            source_title,
            translated_html,
            translated_text,
        )
        self._ignore_dirty = True
        self._syncing_editors = True
        try:
            self.title_edit.setText(display_title)
            self.title_edit.setToolTip(
                f"Как пришло от переводчика: {raw_translated_title}\nОригинал: {source_title}"
                if raw_translated_title and raw_translated_title != display_title
                else f"Оригинал: {source_title}"
            )
            self._canonical_html = translated_html
            self._clear_materialized_editors()
            if not has_translation and self.editor_tabs.currentIndex() == 0:
                # Read-only preview пустой главы бесполезен: сразу открываем место, куда можно вставить русский текст.
                self._suppress_editor_scroll_restore_once = True
                self.editor_tabs.setCurrentIndex(1)
            self._materialize_editor_tab(self.editor_tabs.currentIndex())
        finally:
            self._syncing_editors = False
            self._ignore_dirty = False
        self._dirty = False
        self._clear_foreign_highlight()
        if has_translation:
            self._refresh_current_qc_panel(self._qc_from_chapter(chapter))
            self.alignment_review.load_revision(int(chapter.get("translation_revision_id") or 0))
            self.status_label.setText(
                f"Глава #{self._current_chapter_index} | {self._translation_status_text(chapter)} | символов: {int(chapter.get('translated_text_len') or 0)}"
            )
            QTimer.singleShot(0, self._run_live_qc)
        else:
            self.qc_issue_list.clear()
            error = str(chapter.get("translation_error") or "").strip()
            if error:
                self.qc_issue_list.addItem(f"Автоперевод завершился ошибкой: {error}")
            self.qc_issue_list.addItem("Вставьте русский текст во вкладке «Редактор» и нажмите «Сохранить в БД».")
            self.qc_summary_label.setText("QC: нет перевода")
            self.alignment_review.clear("Для главы пока нет перевода. После ручного сохранения можно выполнить QC.")
            self.status_label.setText(
                f"Глава #{self._current_chapter_index} | {self._translation_status_text(chapter)} | вставьте русский текст во вкладке «Редактор»"
            )

    def _translation_status_text(self, chapter: dict) -> str:
        # Возвращает человекочитаемый translation-state текущей DB-главы.
        if int(chapter.get("translated_text_len") or 0) <= 0:
            return "Ошибка автоперевода — ручной текст доступен" if str(chapter.get("translation_status") or "") == "failed" else "Нет перевода — ручной текст доступен"
        status = str(chapter.get("translation_status") or "translated")
        return {
            "translated": "Переведена",
            "edited": "Отредактирована",
            "stale": "Устарела",
            "failed": "Ошибка",
        }.get(status, status or "—")

    def _clear_editor(self) -> None:
        # Очищает правую панель, когда выбранной переведённой главы больше нет.
        self._ignore_dirty = True
        self._syncing_editors = True
        try:
            self.title_edit.clear()
            self._canonical_html = ""
            self._clear_materialized_editors()
            self.alignment_review.clear("Выберите переведённую главу с актуальным provenance.")
        finally:
            self._syncing_editors = False
            self._ignore_dirty = False
        self._current_chapter_index = 0
        self._current_chapter = None
        self._dirty = False
        self.delete_local_chapter_button.setEnabled(False)
        self.export_txt_button.setEnabled(False)
        self.export_html_button.setEnabled(False)
        self._refresh_rulate_chapter_actions()

    def _restore_current_selection(self) -> None:
        # Возвращает выделение таблицы к текущей главе после отмены переключения.
        if self._current_chapter_index <= 0:
            return
        self._restoring_selection = True
        try:
            row = self._chapters_model.row_for_chapter(self._current_chapter_index)
            if row >= 0:
                self.chapters_table.selectRow(row)
        finally:
            self._restoring_selection = False

    def _clear_materialized_editors(self) -> None:
        # Освобождает тяжёлые Qt documents неактивных представлений, сохраняя canonical HTML отдельно.
        self._syncing_editors = True
        try:
            self.code_edit.clear()
            self.preview_edit.clear()
            self.rich_edit.clear()
            self._materialized_editor_tabs.clear()
        finally:
            self._syncing_editors = False

    def _materialize_editor_tab(self, tab_index: int) -> None:
        # Материализует canonical HTML только в открываемое preview/rich/code представление.
        index = int(tab_index)
        if index not in {0, 1, 2} or index in self._materialized_editor_tabs:
            return
        self._syncing_editors = True
        try:
            if index == 0:
                self.preview_edit.setHtml(self._canonical_html)
            elif index == 1:
                self.rich_edit.setHtml(self._canonical_html)
            else:
                self.code_edit.setPlainText(self._canonical_html)
            self._materialized_editor_tabs.add(index)
        finally:
            self._syncing_editors = False

    def _invalidate_inactive_editor_tabs(self, active_index: int) -> None:
        # Очищает устаревшие inactive Qt documents сразу после правки, чтобы они не держали копии большой главы.
        active = int(active_index)
        self._syncing_editors = True
        try:
            if active != 0 and 0 in self._materialized_editor_tabs:
                self.preview_edit.clear()
            if active != 1 and 1 in self._materialized_editor_tabs:
                self.rich_edit.clear()
            if active != 2 and 2 in self._materialized_editor_tabs:
                self.code_edit.clear()
            self._materialized_editor_tabs.intersection_update({active} if active in {0, 1, 2} else set())
        finally:
            self._syncing_editors = False

    def _set_html_everywhere(self, content: str) -> None:
        # Меняет canonical HTML и материализует только активное представление вместо трёх Qt documents.
        self._canonical_html = str(content or "")
        self._clear_materialized_editors()
        self._materialize_editor_tab(self.editor_tabs.currentIndex())

    def _on_code_changed(self) -> None:
        # Обновляет canonical HTML из code-view и помечает остальные представления stale.
        if self._syncing_editors:
            return
        self._canonical_html = self.code_edit.toPlainText()
        self._materialized_editor_tabs.add(2)
        self._invalidate_inactive_editor_tabs(2)
        self._mark_dirty()

    def _on_rich_changed(self) -> None:
        # Обновляет canonical HTML из rich-view и помечает остальные представления stale.
        if self._syncing_editors:
            return
        self._canonical_html = self.rich_edit.toHtml()
        self._materialized_editor_tabs.add(1)
        self._invalidate_inactive_editor_tabs(1)
        self._mark_dirty()

    def _mark_dirty(self) -> None:
        # Помечает текущую переведённую главу изменённой только для пользовательских правок.
        if not self._ignore_dirty:
            self._dirty = True
            self._live_qc_timer.start()
            if self._current_chapter_index > 0:
                self.status_label.setText(f"Глава #{self._current_chapter_index} | есть несохранённые изменения")

    def _current_html(self) -> str:
        # Возвращает canonical HTML независимо от того, какое Qt-представление сейчас materialized.
        return self._canonical_html

    def _current_plain_text(self) -> str:
        # Извлекает читаемый plain text из текущего HTML тем же snapshot, который будет записан в БД.
        content = self._current_html()
        soup = BeautifulSoup(content, "html.parser")
        body = soup.body or soup
        return body.get_text(separator="\n", strip=True)

    def _compute_current_qc(self, *, base_qc: dict | None = None) -> dict:
        # Запускает builder-QC по текущему plain-text snapshot и сохраняет межглавные флаги до полного прогона книги.
        if self._current_chapter_index <= 0:
            return {}
        chapter = self._current_chapter or {}
        plain_text = self._current_plain_text()
        raw_title = extract_translated_title_from_html(self._current_html(), plain_text) or self.title_edit.text()
        local_qc = self._qc_service.run_chapter_checks(
            {
                "id": self._current_chapter_index,
                "chapter_no": self._current_chapter_index,
                "title": raw_title,
                "body": strip_leading_translated_title(plain_text, raw_title),
            }
        )
        old_qc = base_qc if isinstance(base_qc, dict) else self._qc_from_chapter(chapter)
        project_keys = set(STRUCTURE_QC_KEYS) | {"duplicate_body", "len_outlier"}
        project_patch = {
            "issues": [
                issue
                for issue in (old_qc.get("issues") or [])
                if isinstance(issue, dict) and str(issue.get("key") or "") in project_keys
            ],
            "flags": [
                flag
                for flag in (old_qc.get("flags") or [])
                if str(flag or "") in project_keys
            ],
            "metrics": dict(old_qc.get("metrics") or {}),
        }
        return self._qc_service.merge_qc(old_qc, local_qc, project_patch)

    def _run_live_qc(self) -> None:
        # Обновляет QC текущей главы после паузы в редактировании без записи промежуточного результата в БД.
        if self._current_chapter_index <= 0:
            return
        try:
            qc = self._compute_current_qc()
        except (RuntimeError, TypeError, ValueError) as exc:
            self.qc_summary_label.setText(f"QC: ошибка проверки — {exc}")
            return
        self._current_live_qc = qc
        self._refresh_current_qc_panel(qc)

    def _refresh_current_qc_panel(self, qc: dict) -> None:
        # Показывает builder-QC текущей главы и сохраняет позиции проблем для перехода в редактор.
        self.qc_issue_list.clear()
        qc = qc if isinstance(qc, dict) else {}
        issues = [item for item in (qc.get("issues") or []) if isinstance(item, dict)]
        severity = str(qc.get("severity") or "")
        if not qc:
            self.qc_summary_label.setText("QC: —")
        elif severity == "error":
            self.qc_summary_label.setText(f"QC: ⛔ ошибка | проблем: {len(issues)}")
        elif severity == "warn":
            self.qc_summary_label.setText(f"QC: ⚠ предупреждение | проблем: {len(issues)}")
        else:
            self.qc_summary_label.setText("QC: OK")
        for issue in issues:
            key = str(issue.get("key") or "issue").strip() or "issue"
            hit = str(issue.get("hit") or "").strip()
            item = QListWidgetItem(f"[{key}] {hit}" if hit else f"[{key}]")
            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "chapter_index": self._current_chapter_index,
                    "pos": issue.get("pos") if isinstance(issue.get("pos"), int) else None,
                    "hit": hit,
                },
            )
            self.qc_issue_list.addItem(item)
        if not issues:
            self.qc_issue_list.addItem("Проблем не обнаружено")
        self._apply_qc_highlights(qc)

