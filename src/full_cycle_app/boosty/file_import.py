from __future__ import annotations

import tempfile
from pathlib import Path

from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

from full_cycle_app.projects.translation_file_import import (
    import_translations_as_html, load_translation_documents_as_chapters, load_translation_epub,
)
from full_cycle_app.projects.ui.translation_import import TranslationImportConflictsDialog, TranslationImportPreviewDialog
from full_cycle_app.sources.importers.n21_documents import prepare_document_txt_for_wizard


class BoostyFileImportActions:
    def _import_ready_file(self) -> None:
        project_id = self._current_project_id()
        if project_id <= 0 or self.controller.is_running():
            return
        names, _ = QFileDialog.getOpenFileNames(
            self, "Готовые главы для Boosty", "",
            "Книги и главы (*.epub *.txt *.docx *.html *.htm *.fb2 *.zip)",
        )
        if not names:
            return
        try:
            paths = [Path(name) for name in names]
            if len(paths) == 1 and paths[0].suffix.lower() == ".epub":
                candidates = load_translation_epub(paths[0])
            elif len(paths) > 1:
                candidates = load_translation_documents_as_chapters(paths)
            else:
                choice = QMessageBox.question(
                    self, "Разметка готовой книги",
                    "Этот файл содержит несколько глав?\n\n"
                    "Да — открыть мастер распознавания границ.\n"
                    "Нет — считать файл одной готовой главой.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes,
                )
                if choice == QMessageBox.StandardButton.Cancel:
                    return
                if choice == QMessageBox.StandardButton.No:
                    candidates = load_translation_documents_as_chapters(paths)
                else:
                    from full_cycle_app.translation.gemini.utils.txt_importer import TxtImportWizardDialog
                    with tempfile.TemporaryDirectory(prefix="boosty_ready_book_") as folder:
                        txt, _converted, _temporary = prepare_document_txt_for_wizard(paths[0], folder)
                        wizard = TxtImportWizardDialog(str(txt), folder, self)
                        if wizard.exec() != QDialog.DialogCode.Accepted:
                            return
                        epub = wizard.get_generated_epub_path()
                        if not epub:
                            return
                        candidates = load_translation_epub(epub)
            if not candidates:
                raise ValueError("В файле не найдены непустые главы")
            existing_source = next((source for source in self.store.list_sources(project_id)
                                    if source.get("domain") == "file" and source.get("external_book_id") == f"prepared-translations-project-{project_id}"), None)
            existing_id = int(existing_source["id"]) if existing_source else 0
            states = self.store.list_source_chapter_metadata(existing_id) if existing_id else []
            preview = TranslationImportPreviewDialog(
                candidates=candidates,
                sources=[{"source_id": 0, "label": "Готовые главы из файла", "allowed_indexes": None,
                          "states": {int(row["chapter_index"]): row for row in states}}],
                parent=self,
            )
            if preview.exec() != QDialog.DialogCode.Accepted:
                return
            chosen = preview.selected_chapters()
            conflicts = []
            for item in chosen:
                old = self.store.get_source_chapter(existing_id, int(item["chapter_index"])) if existing_id else None
                if old is None:
                    continue
                if old.get("publish_status") in {"published", "publishing"}:
                    raise ValueError(f"Глава {item['chapter_index']} уже опубликована или публикуется на Rulate; её замена защищена.")
                old_text = str(old.get("translated_text") or "")
                if old_text.strip() and old_text.strip() != str(item["translated_text"]).strip():
                    conflicts.append({**item, "old_text": old_text})
            if conflicts:
                dialog = TranslationImportConflictsDialog(conflicts, self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                decisions = dialog.decisions()
                for item in chosen:
                    item.update(decisions.get(int(item["chapter_index"]), {}))
            payload = import_translations_as_html(chosen)
            source_id = self.service.ensure_file_source(project_id)
            result = self.store.import_prepared_chapter_translations(project_source_id=source_id, translations=payload)
            self._append_log(
                f"Готовые главы загружены: {result['imported']}; без изменений: {result['unchanged']}; "
                f"сохранены прежние: {result['skipped_conflicts']}. Нажмите «Сформировать / обновить очередь»."
            )
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — файл книги", str(exc))
