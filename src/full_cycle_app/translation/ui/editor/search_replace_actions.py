from __future__ import annotations

from PyQt6.QtCore import QThread, Qt
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QListWidgetItem, QMessageBox
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.quality import STRUCTURE_QC_KEYS
from full_cycle_app.quality.fingerprint import build_qc_fingerprint, glossary_revision, qc_is_current
from full_cycle_app.sources.chapter_titles import (
    editor_chapter_title,
    extract_translated_title_from_html,
    strip_leading_translated_title,
)
from .qc_worker import _ProjectQcWorker

class SearchReplaceEditorActions:
    def _refresh_global_qc_panel(self, chapters: list[dict]) -> None:
        # В начале показывает все source-главы без русского target, затем обычные межглавные builder-QC проблемы.
        if not hasattr(self, "global_qc_issue_list"):
            return
        self.global_qc_issue_list.clear()
        global_keys = set(STRUCTURE_QC_KEYS) | {"duplicate_body", "len_outlier"}
        added = 0
        for chapter in chapters:
            chapter_index = int(chapter.get("chapter_index") or 0)
            if int(chapter.get("translated_text_len") or 0) <= 0:
                failed = str(chapter.get("translation_status") or "") == "failed"
                label = "ошибка автоперевода — можно вставить вручную" if failed else "нет перевода — можно вставить вручную"
                item = QListWidgetItem(f"#{chapter_index} [{label}]")
                item.setData(Qt.ItemDataRole.UserRole, {"chapter_index": chapter_index})
                self.global_qc_issue_list.addItem(item)
                added += 1
            qc = self._qc_from_chapter(chapter)
            for issue in (qc.get("issues") or []):
                if not isinstance(issue, dict):
                    continue
                key = str(issue.get("key") or "")
                if key not in global_keys:
                    continue
                hit = str(issue.get("hit") or key).strip()
                item = QListWidgetItem(f"#{chapter_index} [{key}] {hit}")
                item.setData(Qt.ItemDataRole.UserRole, {"chapter_index": chapter_index})
                self.global_qc_issue_list.addItem(item)
                added += 1
        if added == 0:
            self.global_qc_issue_list.addItem("Глобальных проблем нет")

    def _on_qc_issue_clicked(self, item: QListWidgetItem) -> None:
        # Переводит rich-редактор к месту выбранной QC-проблемы текущей главы.
        if item is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict):
            return
        if self.editor_tabs.currentIndex() != 1:
            self._suppress_editor_scroll_restore_once = True
            self.editor_tabs.setCurrentIndex(1)
        text = self.rich_edit.toPlainText() or ""
        hit = str(payload.get("hit") or "").strip()
        pos = payload.get("pos")
        start = text.find(hit) if hit else -1
        end = start + len(hit) if start >= 0 else -1
        if start < 0 and isinstance(pos, int):
            start = max(0, min(pos, len(text)))
            end = min(len(text), start + 1)
        if start < 0:
            return
        cursor = self.rich_edit.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(max(start, end), QTextCursor.MoveMode.KeepAnchor)
        self.rich_edit.setTextCursor(cursor)
        self.rich_edit.ensureCursorVisible()

    def _on_global_qc_issue_clicked(self, item: QListWidgetItem) -> None:
        # Выбирает главу, к которой относится межглавная QC-проблема.
        if item is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict):
            return
        chapter_index = int(payload.get("chapter_index") or 0)
        if chapter_index > 0:
            self._select_chapter(chapter_index)

    def _project_qc_snapshot(self) -> list[dict]:
        # Читает lightweight DB snapshot и добавляет deterministic fingerprint для incremental auto-QC.
        rows = self._store.list_translated_chapters_for_qc(self._project_source_id)
        glossary_rev = glossary_revision(self._store.list_project_glossary(self._project_id))
        chapters: list[dict] = []
        for row in rows:
            body = str(row.get("translated_text") or "")
            chapter_index = int(row.get("chapter_index") or 0)
            if chapter_index <= 0 or not body.strip():
                continue
            raw_title = extract_translated_title_from_html(
                str(row.get("translated_html_head") or ""),
                body,
            ) or editor_chapter_title(chapter_index, str(row.get("chapter_title") or ""), translated_text=body)
            chapters.append(
                {
                    "id": chapter_index,
                    "chapter_no": chapter_index,
                    "title": raw_title,
                    "body": strip_leading_translated_title(body, raw_title),
                    "qc_fast": self._qc_from_chapter(row),
                    "_fingerprint": build_qc_fingerprint(body, glossary_revision_value=glossary_rev),
                }
            )
        return chapters

    def _start_project_qc_worker(self, chapters: list[dict], *, stale_ids: set[int] | None, automatic: bool) -> None:
        # Запускает один background QC worker и фиксирует activity-state для остальных idle jobs.
        self._qc_automatic = bool(automatic)
        self.check_project_button.setEnabled(False)
        checked = len(chapters) if stale_ids is None else len(stale_ids)
        self.status_label.setText(f"🧪 {'Авто ' if automatic else ''}QC: проверка {checked} stale из {len(chapters)} глав...")
        self._qc_thread = QThread(self)
        self._qc_worker = _ProjectQcWorker(chapters, stale_ids=stale_ids)
        self._qc_worker.moveToThread(self._qc_thread)
        self._qc_thread.started.connect(self._qc_worker.run)
        self._qc_worker.finished.connect(self._on_project_qc_finished)
        self._qc_worker.failed.connect(self._on_project_qc_failed)
        self._qc_worker.finished.connect(self._qc_thread.quit)
        self._qc_worker.failed.connect(self._qc_thread.quit)
        self._qc_thread.finished.connect(self._qc_worker.deleteLater)
        self._qc_thread.finished.connect(self._qc_thread.deleteLater)
        self._qc_thread.finished.connect(self._finish_project_qc_worker)
        activity_registry.set_active("qc", True)
        self._qc_thread.start()

    def _run_project_qc(self) -> None:
        # Сохраняет текущую правку и запускает принудительный полный builder-QC книги.
        if self._qc_thread is not None and self._qc_thread.isRunning():
            QMessageBox.information(self, "QC", "Проверка книги уже выполняется")
            return
        if self._dirty and not self._save_current_to_db(show_status=False):
            return
        chapters = self._project_qc_snapshot()
        if not chapters:
            QMessageBox.information(self, "QC", "В БД нет переведённых глав для проверки")
            return
        self._start_project_qc_worker(chapters, stale_ids=None, automatic=False)

    def _run_periodic_project_qc(self) -> None:
        # Проверяет только stale-главы по fingerprint и откладывается во время тяжёлых операций приложения.
        if not self._auto_qc_enabled or (self._qc_thread is not None and self._qc_thread.isRunning()):
            return
        if activity_registry.is_busy("translation", "source", "publish", "statistics", "backup", "chrome"):
            return
        chapters = self._project_qc_snapshot()
        if not chapters:
            return
        stale_ids = {
            int(chapter.get("id") or 0)
            for chapter in chapters
            if not qc_is_current(dict(chapter.get("qc_fast") or {}), dict(chapter.get("_fingerprint") or {}))
        }
        if self._dirty and self._current_chapter_index > 0:
            stale_ids.discard(self._current_chapter_index)
        if not stale_ids:
            return
        self._start_project_qc_worker(chapters, stale_ids=stale_ids, automatic=True)

    def _on_project_qc_finished(self, qc_by_chapter_index: dict) -> None:
        # Сохраняет только реально изменившиеся QC rows и обновляет model без перезагрузки текста редактора.
        result = qc_by_chapter_index if isinstance(qc_by_chapter_index, dict) else {}
        old_by_index = {int(chapter.get("chapter_index") or 0): self._qc_from_chapter(chapter) for chapter in self._chapters}
        changed = {index: qc for index, qc in result.items() if old_by_index.get(int(index or 0), {}) != qc}
        try:
            saved = self._store.save_translation_qc_batch(
                project_source_id=self._project_source_id,
                qc_by_chapter_index=changed,
            ) if changed else 0
        except ValueError as exc:
            self._on_project_qc_failed(str(exc))
            return
        for chapter in self._chapters:
            chapter_index = int(chapter.get("chapter_index") or 0)
            if chapter_index in result:
                chapter["translation_qc_json"] = result[chapter_index]
        self._chapters_model.update_qc(result)
        self._refresh_global_qc_panel(self._chapters)
        current_qc = result.get(self._current_chapter_index)
        if isinstance(current_qc, dict) and not self._dirty:
            if isinstance(self._current_chapter, dict):
                self._current_chapter["translation_qc_json"] = current_qc
            self._current_live_qc = current_qc
            self._refresh_current_qc_panel(current_qc)
        errors = sum(1 for qc in result.values() if isinstance(qc, dict) and qc.get("severity") == "error")
        warnings = sum(1 for qc in result.values() if isinstance(qc, dict) and qc.get("severity") == "warn")
        prefix = "Авто QC" if self._qc_automatic else "Builder QC"
        self.status_label.setText(f"🧪 {prefix} готов: проверено {len(result)} | обновлено {saved} | ошибок: {errors} | предупреждений: {warnings}")

    def _on_project_qc_failed(self, message: str) -> None:
        # Показывает modal error только для ручного QC, а periodic failure оставляет в status без interruption.
        self.check_project_button.setEnabled(True)
        self.status_label.setText(f"QC ошибка: {message}")
        if not self._qc_automatic:
            QMessageBox.critical(self, "Ошибка QC", str(message or "Неизвестная ошибка QC"))

    def _finish_project_qc_worker(self) -> None:
        # Освобождает QC worker/thread, снимает activity-state и разблокирует повторный запуск.
        self._qc_worker = None
        self._qc_thread = None
        self.check_project_button.setEnabled(True)
        activity_registry.set_active("qc", False)
        self._qc_automatic = False

    def _save_current_to_db(self, *, show_status: bool, advance_after_save: bool = False) -> bool:
        # Сохраняет перевод+QC. Метод одинаково работает и для уже переведённой, и для пустой красной главы.
        if self._current_chapter_index <= 0:
            if show_status:
                QMessageBox.information(self, "Редактор", "Сначала выберите главу")
            return False
        content = self._current_html()
        text = self._current_plain_text()
        if not text.strip():
            if show_status:
                QMessageBox.warning(self, "Редактор", "Нельзя сохранить пустой перевод")
            return False
        base_qc = self._qc_from_chapter(self._current_chapter)
        try:
            self._store.save_chapter_translation_edit(
                project_source_id=self._project_source_id,
                chapter_index=self._current_chapter_index,
                translated_html=content,
                translated_text=text,
            )
            qc = self._compute_current_qc(base_qc=base_qc)
            self._store.save_translation_qc(
                project_source_id=self._project_source_id,
                chapter_index=self._current_chapter_index,
                qc=qc,
            )
        except ValueError as exc:
            if show_status:
                QMessageBox.warning(self, "Редактор", str(exc))
            return False
        current = self._current_chapter_index
        self._dirty = False
        self._current_live_qc = qc
        self._initial_chapter_index = current
        self._load_chapters()
        target = current
        if advance_after_save:
            current_row = self._chapters_model.row_for_chapter(current)
            next_row = current_row + 1
            if current_row >= 0 and next_row < self._chapters_model.rowCount():
                target = self._chapters_model.chapter_index_at(next_row)
        self._initial_chapter_index = target
        self._select_chapter(target)
        if show_status:
            if target != current:
                self.status_label.setText(
                    f"💾 Глава #{current} сохранена | {self._qc_status_text(qc)} · → глава #{target}"
                )
            else:
                self.status_label.setText(
                    f"💾 Глава #{current} сохранена в БД | {self._qc_status_text(qc)} · последняя глава"
                )
        return True

