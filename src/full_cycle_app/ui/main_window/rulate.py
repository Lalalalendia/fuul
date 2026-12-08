from __future__ import annotations
import sqlite3
import tempfile
from pathlib import Path
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.rulate.chapter_sync import RulateChapterSyncWorker
from full_cycle_app.rulate.bulk_collect import RulateBulkCollectWorker
class RulateRuntimeMainWindowActions:
    def _reupload_rulate_chapters_from_file(self, payload: object) -> None:
        """Reimport prepared chapters directly into selected existing Rulate records."""
        from full_cycle_app.projects.translation_file_import import (
            TranslationFileImportError, load_translation_documents_as_chapters, load_translation_epub,
        )
        from full_cycle_app.projects.ui.file_reupload import (
            FileReuploadMappingDialog, FileReuploadSelectionDialog,
        )
        from full_cycle_app.sources.importers.n21_documents import prepare_document_txt_for_wizard

        data = dict(payload) if isinstance(payload, dict) else {}
        pid = int(data.get("project_id") or 0)
        aid = int(data.get("account_id") or 0)
        ids = list(dict.fromkeys(int(value) for value in (data.get("rulate_chapter_ids") or []) if int(value or 0) > 0))
        card = self._project_card
        if card is None or card.project_id != pid or aid <= 0 or not ids:
            QMessageBox.warning(self, "Перевыкладка", "Выберите главы в карточке проекта Rulate")
            return
        if (self._chapter_maintenance_controller.is_running() or self._publisher_is_running()
                or self._chapter_ads_controller.is_running() or self._source_is_running()
                or self._is_translation_running()
                or (self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning())):
            QMessageBox.warning(card, "Перевыкладка", "Завершите другие операции с проектом")
            return
        try:
            project = self._project_store.get_project(pid)
            if not project or int(project.get("account_id") or 0) != aid:
                raise ValueError("Проект не принадлежит выбранному Rulate-аккаунту")
            by_id = {
                int(item.get("rulate_chapter_id") or 0): item
                for item in self._project_store.list_rulate_chapters(pid)
            }
            if any(rid not in by_id for rid in ids):
                raise ValueError("Некоторые выбранные главы отсутствуют в локальном Rulate-оглавлении")
            selected_remote = [by_id[rid] for rid in ids]
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(card, "Перевыкладка", str(exc))
            return

        filenames, _ = QFileDialog.getOpenFileNames(
            card, "Выберите файл с главами для перевыкладки", "",
            "Книги и главы (*.epub *.txt *.docx *.html *.htm *.fb2 *.zip);;"
            "EPUB (*.epub);;TXT (*.txt);;Word (*.docx);;HTML (*.html *.htm);;FB2 (*.fb2);;ZIP с DOCX (*.zip)",
        )
        if not filenames:
            return
        paths = [Path(filename) for filename in filenames]
        try:
            if any(path.suffix.lower() not in {".epub", ".txt", ".docx", ".html", ".htm", ".fb2", ".zip"} for path in paths):
                raise TranslationFileImportError("Неподдерживаемый тип файла")
            if len(paths) == 1 and paths[0].suffix.lower() == ".epub":
                candidates = load_translation_epub(paths[0])
            elif len(paths) > 1:
                candidates = load_translation_documents_as_chapters(paths)
            else:
                choice = QMessageBox.question(
                    card, "Разметка глав", "Этот файл содержит несколько глав?\n\n"
                    "Да — открыть мастер распознавания границ и названий.\n"
                    "Нет — весь файл является одной главой.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes,
                )
                if choice == QMessageBox.StandardButton.Cancel:
                    return
                if choice == QMessageBox.StandardButton.No:
                    candidates = load_translation_documents_as_chapters(paths)
                else:
                    from full_cycle_app.translation.gemini.utils.txt_importer import TxtImportWizardDialog
                    with tempfile.TemporaryDirectory(prefix="full_cycle_file_reupload_") as temporary:
                        wizard_txt, _converted, _temporary = prepare_document_txt_for_wizard(paths[0], temporary)
                        wizard = TxtImportWizardDialog(str(wizard_txt), temporary, card)
                        if wizard.exec() != QDialog.DialogCode.Accepted:
                            return
                        epub_path = wizard.get_generated_epub_path()
                        if not epub_path:
                            return
                        candidates = load_translation_epub(epub_path)
            if not candidates:
                raise TranslationFileImportError("В файле не найдены главы с текстом")
            from full_cycle_app.publishing.file_reupload import prepare_file_reupload_chapters
            candidates = prepare_file_reupload_chapters(candidates)
        except (ValueError, RuntimeError, OSError, TypeError) as exc:
            QMessageBox.warning(card, "Перевыкладка", f"Не удалось разобрать файл: {exc}")
            return

        selector = FileReuploadSelectionDialog(candidates=candidates, parent=card)
        if selector.exec() != QDialog.DialogCode.Accepted:
            return
        mapping = FileReuploadMappingDialog(
            rulate_chapters=selected_remote, file_chapters=selector.selected_chapters(),
            delay_sec=float(card.publish_delay_spin.value()) if hasattr(card, "publish_delay_spin") else 0.5,
            ads_free=bool(card.publish_ads_free_check.isChecked()) if hasattr(card, "publish_ads_free_check") else True,
            ads_paid=bool(card.publish_ads_paid_check.isChecked()) if hasattr(card, "publish_ads_paid_check") else False,
            parent=card,
        )
        if mapping.exec() != QDialog.DialogCode.Accepted:
            return
        pairs = mapping.confirmed_pairs()
        new_chapters = mapping.confirmed_new_chapters()
        delay_sec = mapping.confirmed_delay_sec()
        ads_free, ads_paid = mapping.confirmed_ad_options()
        # Fail closed if a future new-chapter title already occurs in this book.
        # A partial rerun must not silently recreate an already-published chapter.
        replaced_ids = {int(item["rulate_chapter_id"]) for item in pairs}
        future_titles = {
            str(item.get("chapter_title") or "").strip().casefold()
            for item in by_id.values()
            if int(item.get("rulate_chapter_id") or 0) not in replaced_ids
        }
        future_titles.update(str(item.get("new_title") or "").strip().casefold() for item in pairs)
        collisions = [str(item.get("new_title") or "") for item in new_chapters
                      if str(item.get("new_title") or "").strip().casefold() in future_titles]
        new_titles = [str(item.get("new_title") or "").strip().casefold() for item in new_chapters]
        if len(set(new_titles)) != len(new_titles):
            collisions.append("повторные заголовки среди новых глав")
        if collisions:
            QMessageBox.warning(
                card, "Новые главы — возможные дубли",
                "Найдены названия новых глав, которые уже есть в Rulate-оглавлении "
                "или повторяются внутри выбранного файла:\n\n"
                + "\n".join(collisions[:8])
                + "\n\nУберите эти строки из новой выкладки, иначе возможны дубли.",
            )
            return
        summary = "\n".join(
            f"{index}. {str(pair.get('old_title') or '')} → {pair['new_title']}"
            for index, pair in enumerate(pairs[:8], 1)
        )
        if len(pairs) > 8:
            summary += f"\n…и ещё {len(pairs) - 8}"
        missing_backup = sum(not str(by_id[pair["rulate_chapter_id"]].get("chapter_html") or "").strip() for pair in pairs)
        paid_count = sum(bool(row.get("is_paid")) for row in new_chapters)
        delayed_count = sum(bool(row.get("is_delayed")) for row in new_chapters)
        warning = (
            f"ЗАМЕНИТЬ: {len(pairs)} существующих глав Rulate (название и текст). "
            "Настройки заменяемых глав не меняются.\n"
            f"СОЗДАТЬ НОВЫХ: {len(new_chapters)} глав из оставшейся части файла. "
            f"Платных: {paid_count}, с отложенной публикацией: {delayed_count}.\n"
            f"Реклама: в бесплатные={'да' if ads_free else 'нет'}, "
            f"в платные={'да' if ads_paid else 'нет'}.\n"
            f"Пауза между главами: {delay_sec:.1f} с.\n\n"
            f"{summary}\n\n"
            "Сначала выполняются ВСЕ замены. Новые главы начнут создаваться только "
            "после успешной замены каждой выбранной главы. При ошибке замены "
            "новые главы останутся локально подготовленными, но НЕ будут опубликованы.\n\n"
            "До начала перезаписи будет сохранён локальный снимок доступного старого текста."
        )
        if missing_backup:
            warning += (
                f"\n\nВНИМАНИЕ: у {missing_backup} глав старый текст отсутствует в локальной базе! "
                "Восстановить его из снимка не получится. Лучше сначала собрать тексты Rulate."
            )
        answer = QMessageBox.warning(
            card, "Подтвердить перевыкладку из файла", warning,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        pending_new = None
        if new_chapters:
            try:
                # Reuse the normal publisher's durable source/pending/remote-ID
                # machinery; do not launch a second ad-hoc browser uploader.
                from full_cycle_app.publishing.file_reupload import prepare_new_file_publish_import
                source_id = self._ensure_imported_translation_source(pid)
                next_index = self._project_store.next_source_chapter_index(source_id)
                prepared = prepare_new_file_publish_import(new_chapters, start_index=next_index)
                imported = self._project_store.import_prepared_chapter_translations(
                    project_source_id=source_id, translations=prepared,
                )
                if int(imported.get("imported") or 0) != len(prepared):
                    raise RuntimeError("Не все новые главы были подготовлены в SQLite; замена отменена")
                pending_new = {
                    "project_id": pid, "account_id": aid, "project_source_id": source_id,
                    "chapter_indexes": tuple(int(item["chapter_index"]) for item in prepared),
                    "chapter_options": tuple(
                        (int(item["chapter_index"]), bool(original.get("is_paid")), bool(original.get("is_delayed")))
                        for item, original in zip(prepared, new_chapters)
                    ),
                    "replaced_expected": len(pairs), "ready": False,
                    "delay_sec": delay_sec,
                    "ads_free": ads_free, "ads_paid": ads_paid,
                }
                self._append_log(
                    f"[MIXED REUPLOAD] В базу подготовлены {len(prepared)} новых глав; "
                    "выкладка начнётся ТОЛЬКО после успешной перевыкладки."
                )
            except (OSError, ValueError, RuntimeError, TypeError, sqlite3.Error) as exc:
                QMessageBox.warning(card, "Подготовка новых глав", f"Операция не начата: {exc}")
                return
        self._pending_mixed_file_publish = pending_new
        ok = self._run_rulate_chapter_maintenance({
            "project_id": pid, "account_id": aid,
            "rulate_chapter_ids": [pair["rulate_chapter_id"] for pair in pairs],
            "file_pairs": pairs,
            "delay_sec": delay_sec,
            "ads_free": ads_free, "ads_paid": ads_paid,
        }, "reupload_file")
        if not ok:
            self._pending_mixed_file_publish = None
            if pending_new is not None:
                self._append_log("[MIXED REUPLOAD] Новые главы подготовлены локально; автоматическая выкладка не запускалась")

    def _start_pending_file_new_publishing(self) -> None:
        """Continue a confirmed mixed batch after Chrome profile lock is released."""
        pending = getattr(self, "_pending_mixed_file_publish", None)
        if not pending or not pending.get("ready"):
            return
        if self._chapter_maintenance_controller.is_running():
            return  # thread.finished/busy(False) will trigger continuation
        self._pending_mixed_file_publish = None  # exactly one automatic start
        pid = int(pending["project_id"])
        self._active_publisher_project_id = pid
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_publish_busy(True)
            card.set_operation_status("Замена выполнена. Начинаю обычную выкладку новых глав…")
        try:
            from full_cycle_app.publishing.controller import PublishRequest
            self._publisher_controller.start(PublishRequest(
                project_id=pid,
                project_source_id=int(pending["project_source_id"]),
                account_id=int(pending["account_id"]),
                chapter_indexes=tuple(pending["chapter_indexes"]),
                chapter_options=tuple(pending["chapter_options"]),
                subscription=False, delayed=False,
                delay_sec=float(pending.get("delay_sec", 0.5)),
                ads_free=bool(pending.get("ads_free", False)),
                ads_paid=bool(pending.get("ads_paid", False)),
            ))
            self._mixed_file_publish_started = {
                "project_id": pid,
                "replaced": int(pending["replaced_expected"]),
                "new_total": len(pending["chapter_indexes"]),
            }
            self._append_log(
                f"[MIXED REUPLOAD] Заменено: {pending['replaced_expected']}; "
                f"запущена обычная выкладка новых: {len(pending['chapter_indexes'])}"
            )
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self._active_publisher_project_id = None
            if card is not None and card.project_id == pid:
                card.set_publish_busy(False)
                card.set_operation_status(f"Новые главы готовы локально, но запуск выкладки не удался: {exc}")
            self._append_log(f"[MIXED REUPLOAD ERROR] Не запущено добавление новых глав: {exc}")
            QMessageBox.warning(card or self, "Выкладка новых глав", str(exc))

    def _start_rulate_bulk_collect(self, mode: str) -> None:
        """Collect selected table rows, not every book in the account."""
        if mode not in {"chapters", "metadata"}:
            raise ValueError(f"Неизвестный режим сбора: {mode}")
        selected = self._selected_projects()
        eligible = [
            row for row in selected
            if int(row.get("rulate_book_id") or 0) > 0 and int(row.get("account_id") or 0) > 0
        ]
        if not eligible:
            QMessageBox.information(self, "Массовый сбор Rulate", "Выделите книги Rulate в таблице проектов (Ctrl/Shift + клик)")
            return
        active = self._rulate_sync_worker
        if active is not None and active.isRunning():
            QMessageBox.information(self, "Массовый сбор Rulate", "Другая синхронизация Rulate уже выполняется")
            return
        if self._bulk_rulate_project_ids:
            QMessageBox.information(self, "Массовый сбор Rulate", "Предыдущий массовый сбор ещё завершается")
            return
        if self._full_sync_running or self._auto_running:
            QMessageBox.information(self, "Массовый сбор Rulate", "Сначала завершите полную синхронизацию или Авторежим")
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            QMessageBox.information(self, "Массовый сбор Rulate", "Сначала завершите синхронизацию аккаунта")
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Массовый сбор Rulate", "Сначала завершите авторизацию аккаунта")
            return
        if self._source_discovery_worker is not None and self._source_discovery_worker.isRunning():
            QMessageBox.information(self, "Массовый сбор Rulate", "Сначала завершите поиск источников")
            return
        if (self._source_toc_batch_thread is not None or self._source_is_running()
                or self._publisher_is_running() or self._is_translation_running()
                or self._chapter_ads_controller.is_running() or self._chapter_maintenance_controller.is_running()
                or self._project_delete_thread is not None):
            QMessageBox.information(self, "Массовый сбор Rulate", "Сначала завершите другие операции с проектами")
            return
        ids = [int(row["id"]) for row in eligible]
        self._bulk_rulate_project_ids = set(ids)
        worker = RulateBulkCollectWorker(
            project_store=self._project_store, project_ids=ids, mode=mode, parent=self,
        )
        self._rulate_sync_worker = worker
        self._active_rulate_sync_project_id = None
        worker.status.connect(self._on_bulk_rulate_status)
        worker.progress.connect(self._on_bulk_rulate_progress)
        worker.project_finished.connect(self._on_bulk_rulate_project_finished)
        worker.completed.connect(self._on_bulk_rulate_completed)
        worker.failed.connect(self._on_bulk_rulate_failed)
        worker.finished.connect(self._cleanup_bulk_rulate_worker)
        label = "глав" if mode == "chapters" else "жанров и тегов"
        self.status.setText(f"Массовый сбор {label}: 0/{len(ids)}")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._update_project_actions()
        skipped = len(selected) - len(ids)
        if skipped:
            self._append_log(f"[RULATE_BULK] пропущено проектов без Rulate ID/аккаунта: {skipped}")
        self._append_log(f"[RULATE_BULK] старт | mode={mode} | выбранных книг={len(ids)}")
        worker.start()

    def _stop_rulate_bulk_collect(self) -> None:
        worker = self._rulate_sync_worker
        if isinstance(worker, RulateBulkCollectWorker) and worker.isRunning():
            worker.stop()
            self.status.setText("Останавливаю массовый сбор Rulate после текущего запроса…")
            self.bulk_rulate_stop_button.setEnabled(False)

    def _on_bulk_rulate_status(self, message: str) -> None:
        text = str(message or "")
        if text:
            self.status.setText(text)
            self._append_log(text)

    def _on_bulk_rulate_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, int(value or 0))))

    def _on_bulk_rulate_project_finished(self, project_id: int, _result: object) -> None:
        pid = int(project_id or 0)
        if pid:
            self._refresh_project_row(pid)
            self._refresh_project_card(pid)

    def _on_bulk_rulate_completed(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        total = int(data.get("total") or 0)
        processed = int(data.get("processed") or 0)
        complete = int(data.get("complete") or 0)
        partial = int(data.get("partial") or 0)
        failed = int(data.get("failed") or 0)
        stopped = bool(data.get("stopped"))
        complete_label = (
            "все главы из текущего TOC сохранены"
            if data.get("mode") == "chapters" else "оба поля собраны"
        )
        summary = (
            f"Книг обработано: {processed}/{total}. {complete_label}: {complete}, "
            f"частично: {partial}, ошибок: {failed}."
        )
        if data.get("mode") == "chapters":
            summary += (
                f"\nЭтап 1 — оглавления: {int(data.get('toc_collected') or 0)}/{processed}; "
                f"ошибок: {int(data.get('toc_failed') or 0)}; "
                f"повторов: {int(data.get('toc_retry_processed') or 0)}/"
                f"{int(data.get('toc_retry_candidates') or 0)}."
                f"\nЭтап 2 — тексты: обработано книг {int(data.get('text_processed') or 0)}/"
                f"{int(data.get('toc_collected') or 0)}; "
                f"повторов: {int(data.get('text_retry_processed') or 0)}/"
                f"{int(data.get('text_retry_candidates') or 0)}."
                f"\nНовых глав: {int(data.get('chapters_downloaded') or 0)}; "
                f"уже сохранено: {int(data.get('chapters_skipped') or 0)}; "
                f"осталось без текста: {int(data.get('chapters_missing') or 0)}."
            )
            retry_candidates = int(data.get("retry_candidates") or 0)
            if retry_candidates:
                summary += (
                    f"\nВсего повторно обработано: {int(data.get('retry_processed') or 0)}/"
                    f"{retry_candidates} проблемных книг; "
                    f"восстановлено полностью: {int(data.get('retry_recovered') or 0)}."
                )
        else:
            summary += (
                f"\nНайдено жанров: {int(data.get('genres_found') or 0)}; "
                f"тегов: {int(data.get('tags_found') or 0)}."
            )
        pace = data.get("rate_control") or {}
        if pace:
            summary += (
                f"\nКонтролируемых обращений: {int(pace.get('requests') or 0)}; "
                f"HTTP-ограничений: {int(pace.get('rate_limits') or 0)}; "
                f"текущий интервал: {float(pace.get('interval_seconds') or 0):.2f} с."
            )
            if float(pace.get("cooldown_remaining") or 0) > 0:
                summary += f" Ожидание перед следующим запросом: {float(pace['cooldown_remaining']):.0f} с."
        if stopped:
            summary = "Остановлено пользователем.\n" + summary
        problems = [row for row in data.get("books", []) if row.get("status") not in {"complete", "stopped"}]
        for row in problems:
            self._append_log(
                f"[RULATE_BULK] НЕ ПОЛНОСТЬЮ | project={row.get('project_id')} "
                f"| {row.get('title')} | {row.get('error')}"
            )
        if problems:
            summary += "\n\nПроблемы:\n" + "\n".join(
                f"• {row.get('title')}: {row.get('error')}" for row in problems[:8]
            )
            if len(problems) > 8:
                summary += f"\n…и ещё {len(problems) - 8} (подробности в журнале)."
        self.progress.setVisible(False)
        self.status.setText(summary.split("\n", 1)[0])
        self._append_log("[RULATE_BULK] завершение | " + summary.replace("\n", " | "))
        QMessageBox.information(self, "Массовый сбор Rulate", summary)

    def _on_bulk_rulate_failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self.status.setText("Ошибка массового сбора Rulate")
        self._append_log(f"[RULATE_BULK ERROR] {message}")
        QMessageBox.warning(self, "Массовый сбор Rulate", str(message))

    def _cleanup_bulk_rulate_worker(self) -> None:
        worker = self._rulate_sync_worker
        if isinstance(worker, RulateBulkCollectWorker):
            worker.deleteLater()
            self._rulate_sync_worker = None
            self._active_rulate_sync_project_id = None
        self._bulk_rulate_project_ids.clear()
        self._update_project_actions()

    def _sync_rulate_toc(self, project_id: int) -> None:
        # Запускает application-style сбор Rulate chapter_row snapshot для выбранного проекта.
        self._start_rulate_sync(int(project_id or 0), mode="toc")
    def _sync_rulate_texts(self, project_id: int) -> None:
        # Докачивает только отсутствующие/ошибочные тексты из сохранённого Rulate TOC.
        self._start_rulate_sync(int(project_id or 0), mode="text")
    def _start_rulate_sync(self, project_id: int, *, mode: str) -> None:
        # Валидирует общий pipeline state и запускает ровно один Rulate browser worker.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self._project_card or self, "Rulate", "Синхронизация Rulate уже выполняется")
            return
        if self._account_sync_worker is not None and self._account_sync_worker.isRunning():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите синхронизацию проектов аккаунта")
            return
        if self._source_is_running():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите source-операцию")
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите Gemini Translator")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите выкладку")
            return
        if self._chapter_ads_controller.is_running():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите обновление рекламы")
            return
        if self._chapter_maintenance_controller.is_running():
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала завершите перевыкладку/удаление выбранной главы")
            return
        project = self._project_store.get_project(pid)
        if not project or int(project.get("account_id") or 0) <= 0:
            QMessageBox.warning(self._project_card or self, "Rulate", "Проект не привязан к Rulate-аккаунту")
            return
        if str(mode) == "text" and self._project_store.rulate_sync_counts(pid)["total"] <= 0:
            QMessageBox.information(self._project_card or self, "Rulate", "Сначала соберите оглавление Rulate")
            return
        self._active_rulate_sync_project_id = pid
        self._rulate_sync_worker = RulateChapterSyncWorker(
            project_store=self._project_store, project_id=pid, mode=str(mode), parent=self
        )
        self._rulate_sync_worker.status.connect(self._on_rulate_sync_status)
        self._rulate_sync_worker.progress.connect(self._on_rulate_sync_progress)
        self._rulate_sync_worker.completed.connect(self._on_rulate_sync_finished)
        self._rulate_sync_worker.failed.connect(self._on_rulate_sync_failed)
        self._rulate_sync_worker.finished.connect(self._cleanup_rulate_sync_worker)
        context = PipelineContext.create(str(pid))
        self._diagnostics.record(
            context, PipelineStage.ORCHESTRATOR, f"rulate_{mode}_started",
            "Rulate chapter synchronization started", details={"mode": str(mode)},
        )
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.clear_operation_log()
            card.set_rulate_sync_busy(True, mode=str(mode))
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._rulate_sync_worker.start()
    def _stop_rulate_sync(self) -> None:
        # Передаёт cooperative stop активному Rulate chapter sync worker.
        if self._rulate_sync_worker is not None:
            self._rulate_sync_worker.stop()
    def _on_rulate_sync_status(self, message: str) -> None:
        # Направляет Rulate sync diagnostics в общий лог и открытую карточку проекта.
        self._append_log(str(message or ""))
    def _on_rulate_sync_progress(self, value: int) -> None:
        # Синхронизирует progress массового Rulate fetch с общей полосой и карточкой.
        progress = max(0, min(100, int(value or 0)))
        self.progress.setValue(progress)
        card = self._project_card
        if card is not None and card.project_id == int(self._active_rulate_sync_project_id or 0):
            card.set_progress(progress)
    def _on_rulate_sync_finished(self, payload: object) -> None:
        # Обновляет durable counters/project card после terminal TOC/text sync или cooperative stop.
        data = dict(payload) if isinstance(payload, dict) else {}
        pid = int(data.get("project_id") or self._active_rulate_sync_project_id or 0)
        mode = str(data.get("mode") or "")
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_rulate_sync_busy(False)
            card.set_rulate_sync_counts(self._project_store.rulate_sync_counts(pid))
            if data.get("stopped"):
                card.set_operation_status("Rulate sync остановлен")
            elif mode == "toc":
                card.set_operation_status(f"Rulate TOC синхронизирован: {int(data.get('chapters') or 0)} глав")
            else:
                done = int(data.get("done") or 0)
                failed = int(data.get("failed") or 0)
                skipped = int(data.get("skipped") or 0)
                total = int(data.get("total") or 0)
                card.set_operation_status(
                    f"Rulate тексты: новых {done}, уже было {skipped}, ошибок {failed} | всего {total}"
                )
        if pid > 0:
            context = PipelineContext.create(str(pid))
            self._diagnostics.record(
                context, PipelineStage.ORCHESTRATOR, f"rulate_{mode or 'sync'}_finished",
                "Rulate chapter synchronization finished", details=data,
            )
        if pid > 0:
            self._refresh_project_row(pid)
            self._select_project_by_id(pid)
            self._refresh_project_card(pid)
        self.progress.setVisible(False)
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == pid and mode == "toc":
            if data.get("stopped"):
                self._auto_pause("Rulate TOC sync остановлен")
            else:
                ambiguous = self._auto_ambiguous_rulate_after_cursor(auto_plan)
                if ambiguous:
                    titles = [str(row.get("chapter_title") or row.get("rulate_chapter_id") or "") for row in ambiguous[:6]]
                    suffix = " …" if len(ambiguous) > 6 else ""
                    self._auto_pause(
                        "После последней главы авторежима на Rulate появились несвязанные главы: "
                        + "; ".join(titles) + suffix
                        + ". Автоматическая выкладка остановлена, чтобы не создать дубликат. "
                          "Свяжите главы в карточке проекта или скорректируйте продолжение."
                    )
                else:
                    self._auto_log(
                        f"Rulate TOC синхронизирован: {int(data.get('chapters') or 0)} глав",
                        project_id=pid,
                        stage="rulate_sync",
                    )
                    self._auto_set_stage("source_scan")
                    self._auto_schedule_continue()
    def _on_rulate_sync_failed(self, message: str) -> None:
        # Возвращает UI после terminal Rulate sync failure и сохраняет диагностический event.
        pid = int(self._active_rulate_sync_project_id or 0)
        text = str(message or "Ошибка синхронизации Rulate")
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_rulate_sync_busy(False)
            card.set_operation_status(text)
        if pid > 0:
            context = PipelineContext.create(str(pid))
            self._diagnostics.record(
                context, PipelineStage.ORCHESTRATOR, "rulate_sync_failed", text, details={"error": text},
            )
        self._append_log(f"[RULATE_SYNC ERROR] {text}")
        self.progress.setVisible(False)
        auto_plan = self._auto_current_plan()
        if self._auto_running and auto_plan is not None and int(auto_plan.get("project_id") or 0) == pid:
            self._auto_pause(text)
            return
        QMessageBox.warning(self._project_card or self, "Rulate", text)
    def _cleanup_rulate_sync_worker(self) -> None:
        # Освобождает terminal QThread reference после завершения Rulate sync run.
        worker = self._rulate_sync_worker
        if worker is not None:
            worker.deleteLater()
        self._rulate_sync_worker = None
        self._active_rulate_sync_project_id = None
    def _set_project_ads_excluded(self, project_id: int, excluded: bool) -> None:
        # Исключение проекта инвалидирует только сохранённые mappings, где он действительно рекламируется.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        summary = self._project_store.get_project_ad_summary(pid)
        usage = int(summary.get("usage_count") or 0)
        if bool(excluded) and usage > 0:
            answer = QMessageBox.question(
                self._project_card or self,
                "Исключить из рекламы",
                f"Эта книга сейчас используется в рекламе в {usage} главах.\n\n"
                "Исключить её из пула и пометить только эти главы на обновление?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            result = self._project_store.set_project_ads_excluded(pid, bool(excluded))
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self._project_card or self, "Реклама", str(exc))
            return
        self._refresh_project_row(pid)
        self._select_project_by_id(pid)
        self._refresh_project_card(pid)
        if bool(excluded):
            QMessageBox.information(
                self._project_card or self,
                "Реклама",
                f"Книга исключена из рекламного пула.\n"
                f"Использований: {int(result.get('usage_count') or 0)}.\n"
                f"Глав помечено needs_regen: {int(result.get('marked_regen') or 0)}.",
            )
    def _run_rulate_chapter_maintenance(self, payload: object, action: str) -> bool:
        # Запускает одиночный delete либо batch reupload выделенных Rulate-глав; массовое удаление остаётся запрещено.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        account_id = int(data.get("account_id") or 0)
        rulate_chapter_id = int(data.get("rulate_chapter_id") or 0)
        rulate_chapter_ids = list(dict.fromkeys(
            int(value) for value in (data.get("rulate_chapter_ids") or []) if int(value or 0) > 0
        ))
        if not rulate_chapter_ids and rulate_chapter_id > 0:
            rulate_chapter_ids = [rulate_chapter_id]
        normalized = str(action or "").strip().lower()
        if project_id <= 0 or account_id <= 0 or not rulate_chapter_ids:
            QMessageBox.warning(self._project_card or self, "Rulate-глава", "Не выбраны главы или аккаунт проекта")
            return False
        if normalized == "delete" and len(rulate_chapter_ids) != 1:
            QMessageBox.warning(self._project_card or self, "Rulate-глава", "Массовое удаление глав запрещено")
            return False
        if self._chapter_maintenance_controller.is_running():
            QMessageBox.information(self._project_card or self, "Rulate-глава", "Другая операция с главой уже выполняется")
            return False
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Rulate-глава", "Сначала завершите выкладку")
            return False
        if self._chapter_ads_controller.is_running():
            QMessageBox.information(self._project_card or self, "Rulate-глава", "Сначала завершите обновление рекламы")
            return False
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self._project_card or self, "Rulate-глава", "Сначала завершите синхронизацию Rulate")
            return False
        if self._source_is_running() or self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Rulate-глава", "Сначала завершите source/translation операцию")
            return False
        self._active_chapter_maintenance_project_id = project_id
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.clear_operation_log()
            card.set_chapter_maintenance_busy(True)
        try:
            if normalized == "reupload_file":
                self._chapter_maintenance_controller.start_reupload_from_file(
                    project_id=project_id, account_id=account_id,
                    file_pairs=list(data.get("file_pairs") or []),
                    delay_sec=float(data.get("delay_sec", 0.5)),
                    ads_free=bool(data.get("ads_free", False)),
                    ads_paid=bool(data.get("ads_paid", False)),
                )
            elif normalized == "reupload" and len(rulate_chapter_ids) > 1:
                self._chapter_maintenance_controller.start_reupload_many(
                    project_id=project_id,
                    account_id=account_id,
                    rulate_chapter_ids=rulate_chapter_ids,
                )
            else:
                self._chapter_maintenance_controller.start(
                    project_id=project_id,
                    account_id=account_id,
                    rulate_chapter_id=rulate_chapter_ids[0],
                    action=normalized,
                )
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self._active_chapter_maintenance_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_chapter_maintenance_busy(False)
            QMessageBox.warning(self._project_card or self, "Rulate-глава", str(exc))
            return False
        return True
    def _on_chapter_maintenance_log(self, message: str) -> None:
        self._append_log(str(message or ""))
    def _on_chapter_maintenance_progress(self, value: int) -> None:
        normalized = max(0, min(100, int(value or 0)))
        project_id = int(self._active_chapter_maintenance_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_progress(normalized)
        self.progress.setRange(0, 100)
        self.progress.setValue(normalized)
        self.progress.setVisible(True)
    def _on_chapter_maintenance_busy(self, busy: bool) -> None:
        # Отражает busy-state общей browser-сессии chapter maintenance в карточке и глобальном статусе.
        project_id = int(self._active_chapter_maintenance_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_maintenance_busy(bool(busy))
        if busy:
            self.status.setText(f"Проект {project_id}: операция с Rulate-главами")
            self.progress.setVisible(True)
        else:
            self.progress.setVisible(False)
            pending = getattr(self, "_pending_mixed_file_publish", None)
            if pending is not None and pending.get("ready"):
                # Wait for QThread.finished; this callback runs in GUI, not Chrome.
                QTimer.singleShot(0, self._start_pending_file_new_publishing)
    def _on_chapter_maintenance_finished(self, result: object) -> None:
        # Показывает delete либо aggregate результат массовой перевыкладки с partial failures.
        data = dict(result) if isinstance(result, dict) else {}
        project_id = int(data.get("project_id") or self._active_chapter_maintenance_project_id or 0)
        action = str(data.get("action") or "")
        succeeded = len([value for value in (data.get("rulate_chapter_ids") or []) if int(value or 0) > 0])
        failed = len([item for item in (data.get("failed_chapters") or []) if isinstance(item, dict)])
        total = max(succeeded + failed, int(data.get("total") or 0))
        pending = getattr(self, "_pending_mixed_file_publish", None)
        if pending is not None and int(pending.get("project_id") or 0) == project_id:
            if (action == "reupload" and failed == 0
                    and succeeded == int(pending.get("replaced_expected") or 0)):
                pending["ready"] = True
                self._append_log("[MIXED REUPLOAD] Все замены выполнены; ожидание освобождения Chrome для новых глав")
            else:
                self._pending_mixed_file_publish = None
                self._append_log(
                    "[MIXED REUPLOAD] Новые главы НЕ опубликованы из-за ошибок замены. "
                    "Они сохранены в источнике готовых переводов для ручной проверки."
                )
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_maintenance_busy(False)
            if action == "delete":
                card.set_operation_status("Rulate: одна глава удалена; локальный перевод сохранён")
            else:
                card.set_operation_status(f"Rulate: перевыложено {succeeded}/{total or succeeded}, ошибок {failed}")
        self._refresh_project_row(project_id)
        self._select_project_by_id(project_id)
        self._refresh_project_card(project_id)
        self.status.setText(
            "Глава удалена с Rulate"
            if action == "delete"
            else f"Rulate: перевыложено {succeeded}/{total or succeeded}, ошибок {failed}"
        )
        self.progress.setVisible(False)
        self._active_chapter_maintenance_project_id = None
    def _on_chapter_maintenance_failed(self, message: str) -> None:
        if getattr(self, "_pending_mixed_file_publish", None) is not None:
            self._pending_mixed_file_publish = None
            self._append_log("[MIXED REUPLOAD] Новые главы не отправлены. Они остались подготовленными в SQLite")
        project_id = int(self._active_chapter_maintenance_project_id or 0)
        text = str(message or "Ошибка операции с Rulate-главой")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_maintenance_busy(False)
            card.set_operation_status(text)
        self.progress.setVisible(False)
        self._active_chapter_maintenance_project_id = None
        QMessageBox.warning(self._project_card or self, "Rulate-глава", text)
    def _refresh_project_chapter_ads(self, payload: object) -> None:
        # Запускает old-program style add/replace только для mappings, которые реально изменились.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        account_id = int(data.get("account_id") or 0)
        if project_id <= 0 or account_id <= 0:
            return
        if self._chapter_ads_controller.is_running():
            QMessageBox.information(self._project_card or self, "Реклама", "Обновление рекламы уже выполняется")
            return
        if self._chapter_maintenance_controller.is_running():
            QMessageBox.information(self._project_card or self, "Реклама", "Сначала завершите операцию с выбранной Rulate-главой")
            return
        if self._publisher_is_running():
            QMessageBox.information(self._project_card or self, "Реклама", "Сначала завершите выкладку глав")
            return
        if self._source_is_running() or self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Реклама", "Сначала завершите source/translation операцию")
            return
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning():
            QMessageBox.information(self._project_card or self, "Реклама", "Сначала завершите синхронизацию Rulate")
            return
        self._active_chapter_ads_project_id = project_id
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.clear_operation_log()
            card.set_chapter_ads_busy(True)
        try:
            prepared = self._chapter_ads_controller.start(
                project_id=project_id,
                account_id=account_id,
                mode=str(data.get("mode") or "regen"),
                rulate_chapter_ids=list(data.get("rulate_chapter_ids") or []),
                delay_sec=max(0.0, float(data.get("delay_sec") or 0.5)),
            )
            if card is not None and card.project_id == project_id:
                card.append_log(
                    f"[ADS] подготовлено: изменилось={int(prepared.get('changed') or 0)}, "
                    f"актуально={int(prepared.get('skipped_same') or 0)}"
                )
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self._active_chapter_ads_project_id = None
            if card is not None and card.project_id == project_id:
                card.set_chapter_ads_busy(False)
                card.set_chapter_ad_summary(self._project_store.get_project_ad_summary(project_id))
            QMessageBox.information(self._project_card or self, "Реклама в главах", str(exc))
    def _stop_project_chapter_ads(self) -> None:
        self._chapter_ads_controller.stop()
    def _on_chapter_ads_log(self, message: str) -> None:
        self._append_log(str(message or ""))
    def _on_chapter_ads_progress(self, value: int) -> None:
        normalized = max(0, min(100, int(value or 0)))
        project_id = int(self._active_chapter_ads_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_progress(normalized)
        self.progress.setRange(0, 100)
        self.progress.setValue(normalized)
        self.progress.setVisible(True)
    def _on_chapter_ads_busy(self, busy: bool) -> None:
        if getattr(self, "_active_bulk_ads_project_ids", []):
            self.progress.setVisible(bool(busy))
            self.status.setText("Массовое размещение рекламы…" if busy else "Размещение рекламы завершено")
            self._update_project_actions()
            return
        project_id = int(self._active_chapter_ads_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_ads_busy(bool(busy))
        if busy:
            self.status.setText(f"Проект {project_id}: реклама в главах")
            self.progress.setVisible(True)
        else:
            self.progress.setVisible(False)
    def _on_chapter_ads_finished(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        if getattr(self, "_active_bulk_ads_project_ids", []):
            self._active_bulk_ads_project_ids = []
            for pid in data.get("project_ids") or []:
                self._refresh_project_row(int(pid))
            summary = (f"Массовая реклама: обновлено {int(data.get('updated') or 0)}, "
                       f"ошибок {int(data.get('failed') or 0)}, "
                       f"пропущено {int(data.get('skipped') or 0)}"
                       + ("; остановлено" if data.get("stopped") else ""))
            self.status.setText(summary)
            self._append_log("[ADS BULK] " + summary)
            self.progress.setVisible(False)
            self._update_project_actions()
            return
        project_id = int(data.get("project_id") or self._active_chapter_ads_project_id or 0)
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_ads_busy(False)
            card.set_chapter_ad_summary(self._project_store.get_project_ad_summary(project_id))
            card.set_operation_status(
                f"Реклама: обновлено {int(data.get('updated') or 0)}, ошибок {int(data.get('failed') or 0)}"
                + ("; остановлено" if data.get("stopped") else "")
            )
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self.status.setText("Обновление рекламы остановлено" if data.get("stopped") else "Реклама обновлена")
        self.progress.setVisible(False)
        self._active_chapter_ads_project_id = None
    def _on_chapter_ads_failed(self, message: str) -> None:
        if getattr(self, "_active_bulk_ads_project_ids", []):
            affected = list(self._active_bulk_ads_project_ids)
            self._active_bulk_ads_project_ids = []
            for pid in affected:
                self._refresh_project_row(int(pid))
            self.progress.setVisible(False)
            self.status.setText("Ошибка массовой рекламы")
            self._update_project_actions()
            QMessageBox.warning(self, "Массовая реклама", str(message or "Ошибка Rulate"))
            return
        project_id = int(self._active_chapter_ads_project_id or 0)
        text = str(message or "Ошибка обновления рекламы")
        card = self._project_card
        if card is not None and card.project_id == project_id:
            card.set_chapter_ads_busy(False)
            card.set_chapter_ad_summary(self._project_store.get_project_ad_summary(project_id))
            card.set_operation_status(text)
        if project_id > 0:
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            self._refresh_project_card(project_id)
        self.progress.setVisible(False)
        self._active_chapter_ads_project_id = None
        QMessageBox.warning(self._project_card or self, "Реклама в главах", text)
