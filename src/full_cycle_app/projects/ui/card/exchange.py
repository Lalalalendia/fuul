from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import QFileDialog, QMessageBox

from full_cycle_app.rulate.book_rescue import BookRescueError, export_rulate_book_archive

from full_cycle_app.projects.chapter_docx import (
    ChapterDocumentError,
    document_matches_source,
    export_source_document,
    export_translation_document,
    import_document,
    inspect_document,
    suggested_document_name,
)
from full_cycle_app.projects.chapter_exchange import (
    KIND_SOURCE,
    KIND_TRANSLATION,
    ChapterExchangeError,
    archive_matches_source,
    export_source_archive,
    export_translation_archive,
    import_archive,
    inspect_archive,
    suggested_archive_name,
)


_DOCX_FILTER = "DOCX — Word / LibreOffice (*.docx)"
_ZIP_FILTER = "Точный ZIP backup (*.zip)"


class ChapterExchangeProjectCardActions:
    def _chapter_exchange_selected_source(self) -> dict | None:
        source = self._selected_source()
        if not source or int(source.get("id") or 0) <= 0:
            QMessageBox.information(self, "Экспорт/импорт глав", "Сначала выберите сохранённый источник проекта")
            return None
        if self._project_store is None:
            QMessageBox.warning(self, "Экспорт/импорт глав", "ProjectStore недоступен")
            return None
        return dict(source)

    def _chapter_exchange_is_busy(self) -> bool:
        return bool(
            getattr(self, "_source_toc_busy", False)
            or getattr(self, "_rulate_sync_busy", False)
            or self.stop_text_button.isEnabled()
            or self.stop_translation_button.isEnabled()
            or self.stop_publish_button.isEnabled()
        )

    def _chapter_exchange_guard_idle(self) -> bool:
        if not self._chapter_exchange_is_busy():
            return True
        QMessageBox.information(
            self,
            "Экспорт/импорт глав",
            "Сначала завершите текущий сбор, перевод, публикацию или синхронизацию.",
        )
        return False

    def _chapter_exchange_default_name(self, source: dict, *, kind: str, docx: bool = True) -> str:
        kwargs = {
            "project_title": self._project_title or f"project_{self._project_id}",
            "source_domain": str(source.get("domain") or source.get("source_domain") or "source"),
            "kind": kind,
        }
        return suggested_document_name(**kwargs) if docx else suggested_archive_name(**kwargs)

    @staticmethod
    def _chapter_exchange_output_path(path: str, selected_filter: str) -> tuple[str, str]:
        clean = str(path or "").strip()
        if not clean:
            return "", ""
        lower = clean.lower()
        wants_zip = selected_filter == _ZIP_FILTER or lower.endswith(".zip")
        if wants_zip:
            if not lower.endswith(".zip"):
                clean += ".zip"
            return clean, "zip"
        if not lower.endswith(".docx"):
            clean += ".docx"
        return clean, "docx"

    def _export_rulate_book_archive(self) -> None:
        if not self._chapter_exchange_guard_idle():
            return
        if self._project_store is None or self._project_id <= 0:
            QMessageBox.warning(self, "Архив Rulate", "Сначала откройте проект Rulate")
            return
        project = self._project_store.get_project(self._project_id)
        if not project:
            QMessageBox.warning(self, "Архив Rulate", "Проект не найден")
            return
        book_id = int(project.get("rulate_book_id") or 0)
        output_path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить личную копию книги Rulate", f"rulate-{book_id}.zip",
            "Архив книги Rulate (*.zip)",
        )
        if not output_path:
            return
        if not output_path.lower().endswith(".zip"):
            output_path += ".zip"
        try:
            result = export_rulate_book_archive(self._project_store, self._project_id, output_path)
        except (BookRescueError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Архив Rulate", str(exc))
            return
        saved = int(result.get("chapters_saved") or 0)
        missing = int(result.get("chapters_missing") or 0)
        cover_saved = bool(result.get("cover_saved"))
        status = "ПОЛНЫЙ" if result.get("complete") else "НЕПОЛНЫЙ"
        message = (
            f"Статус: {status}\n"
            f"Тексты глав: {saved}\n"
            f"Отсутствуют тексты: {missing}\n"
            f"Обложка: {'сохранена' if cover_saved else 'не скачана'}\n"
            f"Жанры / теги: {result.get('genres')} / {result.get('tags')}\n"
            f"Метаданные проверены: {'да' if result.get('metadata_complete') else 'нет'}\n\n{output_path}"
        )
        self.set_operation_status(f"Архив Rulate: {saved} глав, {missing} отсутствуют → {output_path}")
        QMessageBox.information(self, "Архив Rulate", message)

    def _export_all_source_chapters(self) -> None:
        if not self._chapter_exchange_guard_idle():
            return
        source = self._chapter_exchange_selected_source()
        if not source:
            return
        default_name = self._chapter_exchange_default_name(source, kind=KIND_SOURCE, docx=True)
        out_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Экспорт всех собранных глав",
            default_name,
            f"{_DOCX_FILTER};;{_ZIP_FILTER}",
            _DOCX_FILTER,
        )
        out_path, format_name = self._chapter_exchange_output_path(out_path, selected_filter)
        if not out_path:
            return
        try:
            if format_name == "zip":
                result = export_source_archive(self._project_store, int(source.get("id") or 0), out_path)
            else:
                result = export_source_document(self._project_store, int(source.get("id") or 0), out_path)
        except (ChapterExchangeError, ChapterDocumentError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Экспорт исходников", str(exc))
            return
        count = int(result.get("chapter_count") or 0)
        label = "DOCX" if format_name == "docx" else "ZIP"
        self.set_operation_status(f"Экспортировано source-глав: {count} → {out_path}")
        QMessageBox.information(
            self,
            "Экспорт исходников",
            f"Экспортировано глав: {count}\nФормат: {label}\n\n{out_path}",
        )

    def _export_all_translated_chapters(self) -> None:
        if not self._chapter_exchange_guard_idle():
            return
        source = self._chapter_exchange_selected_source()
        if not source:
            return
        default_name = self._chapter_exchange_default_name(source, kind=KIND_TRANSLATION, docx=True)
        out_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Экспорт всех переведённых глав",
            default_name,
            f"{_DOCX_FILTER};;{_ZIP_FILTER}",
            _DOCX_FILTER,
        )
        out_path, format_name = self._chapter_exchange_output_path(out_path, selected_filter)
        if not out_path:
            return
        try:
            if format_name == "zip":
                result = export_translation_archive(self._project_store, int(source.get("id") or 0), out_path)
            else:
                result = export_translation_document(self._project_store, int(source.get("id") or 0), out_path)
        except (ChapterExchangeError, ChapterDocumentError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Экспорт переводов", str(exc))
            return
        count = int(result.get("chapter_count") or 0)
        label = "DOCX" if format_name == "docx" else "ZIP"
        self.set_operation_status(f"Экспортировано переводов: {count} → {out_path}")
        QMessageBox.information(
            self,
            "Экспорт переводов",
            f"Экспортировано переводов: {count}\nФормат: {label}\n\n{out_path}",
        )

    def _reimport_chapter_archive(self) -> None:
        if not self._chapter_exchange_guard_idle():
            return
        source = self._chapter_exchange_selected_source()
        if not source:
            return
        input_path, _ = QFileDialog.getOpenFileName(
            self,
            "Реимпорт глав",
            "",
            "DOCX / ZIP (*.docx *.zip);;DOCX — Word / LibreOffice (*.docx);;Chapter exchange ZIP (*.zip)",
        )
        if not input_path:
            return
        is_docx = str(input_path).lower().endswith(".docx")
        try:
            manifest = inspect_document(input_path) if is_docx else inspect_archive(input_path)
        except (ChapterExchangeError, ChapterDocumentError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Реимпорт", str(exc))
            return

        kind = str(manifest.get("kind") or "")
        count = int(manifest.get("chapter_count") or len(manifest.get("chapters") or []))
        label = "собранные исходники" if kind == KIND_SOURCE else "переводы"
        if is_docx:
            mismatch = not document_matches_source(manifest, source)
            archive_identity = "DOCX-привязка к другому источнику" if mismatch else "совпадает по source fingerprint"
        else:
            archive_source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
            archive_identity = f"{archive_source.get('domain') or '—'} / {archive_source.get('external_book_id') or '—'}"
            mismatch = not archive_matches_source(manifest, source)
        current_identity = f"{source.get('domain') or source.get('source_domain') or '—'} / {source.get('external_book_id') or '—'}"
        warning = "\n\n⚠ Источник файла НЕ совпадает с выбранным источником." if mismatch else ""

        if kind == KIND_SOURCE:
            if is_docx:
                effect = (
                    "DOCX используется как редактируемая рабочая копия: parser-original остаётся текущим в БД, "
                    "а изменённый текст станет edited-копией. Изменившиеся главы пометят существующие переводы stale. "
                    "Для полного восстановления parser-original используйте ZIP."
                )
            else:
                effect = (
                    "Будут восстановлены parser-original и edited-копии. "
                    "Если рабочий исходный текст изменится, существующий перевод этой главы будет помечен stale."
                )
        else:
            if is_docx:
                effect = (
                    "Текст глав будет прочитан из документа. Изменённые главы станут edited, HTML будет пересобран из текста, "
                    "а старые QC/quality/provenance этих версий будут сброшены."
                )
            else:
                effect = (
                    "Переводы будут восстановлены из архива. Неизменённые файлы сохранят исходный translation status; "
                    "внешне изменённые TXT/HTML станут edited. Старые QC/quality/provenance для импортируемых версий будут сброшены."
                )
        answer = QMessageBox.question(
            self,
            "Подтверждение реимпорта",
            f"Формат: {'DOCX' if is_docx else 'ZIP'}\n"
            f"Данные: {label}, глав: {count}\n"
            f"Источник файла: {archive_identity}\n"
            f"Выбранный источник: {current_identity}{warning}\n\n"
            f"{effect}\n\nПродолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            if is_docx:
                result = import_document(self._project_store, int(source.get("id") or 0), Path(input_path))
            else:
                result = import_archive(self._project_store, int(source.get("id") or 0), Path(input_path))
        except (ChapterExchangeError, ChapterDocumentError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Реимпорт", str(exc))
            return

        indexes = list(result.get("chapter_indexes") or [])
        if indexes:
            updates = self._project_store.list_source_chapter_metadata_for_indexes(
                int(source.get("id") or 0), indexes
            )
            self.update_toc_entries(updates)
        if kind == KIND_TRANSLATION:
            if self.project_term_consistency is not None:
                self.project_term_consistency.mark_dirty()
            if getattr(self, "project_post_review", None) is not None:
                self.project_post_review.mark_dirty()

        imported = int(result.get("imported") or result.get("chapter_count") or 0)
        extra = ""
        if kind == KIND_SOURCE and int(result.get("stale_translations") or 0):
            extra = f"; переводов помечено stale: {int(result.get('stale_translations') or 0)}"
        if kind == KIND_TRANSLATION and int(result.get("created_source_rows") or 0):
            extra = f"; создано отсутствующих TOC-строк: {int(result.get('created_source_rows') or 0)}"
        self.set_operation_status(f"Реимпортировано глав: {imported}{extra}")
        QMessageBox.information(self, "Реимпорт", f"Готово. Реимпортировано глав: {imported}{extra}")
