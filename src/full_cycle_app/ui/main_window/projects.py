from __future__ import annotations
import sqlite3
import re
from datetime import datetime
import tempfile
from PyQt6.QtCore import (
    QModelIndex,
    QThread,
    QTimer,
    Qt,
)
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QMenu,
)
from full_cycle_app.common.performance import profiled_operation
from full_cycle_app.projects.ui.account_load import AccountProjectsLoadThread, is_current_account_result
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.projects.filters import project_ids_for_lifecycles
from full_cycle_app.projects.ui.dialogs import AddProjectDialog, ProjectCardDialog
from full_cycle_app.rulate.metadata_export import (
    build_account_metadata_export,
    write_account_metadata_json,
)
from full_cycle_app.rulate.project_resolver import RulateProjectInfo
from full_cycle_app.rulate.worker import RulateProjectResolveWorker
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.importers.files import (
    document_chapter_url,
    document_source_identity,
    epub_chapter_url,
    epub_source_identity,
    inspect_epub_chapters,
    load_epub_chapters,
    remap_generated_epub_chapters_to_document,
    remap_generated_epub_chapters_to_txt,
    txt_chapter_url,
    txt_source_identity,
)
from full_cycle_app.sources.importers.n21_documents import prepare_document_txt_for_wizard
from full_cycle_app.sources.ui.chapter_editor import (
    ManualSourceChapterEditorDialog,
    SourceChapterEditorDialog,
)
from full_cycle_app.sources.ui.epub_import import EpubChapterImportDialog
from full_cycle_app.translation.ui.editor.window import TranslatedChapterEditorDialog
from full_cycle_app.ui.preferences import ui_preferences
from pathlib import Path
class ProjectsMainWindowActions:
    def _update_project_actions(self) -> None:
        # Показывает обычное создание только внутри real account, а legacy claim только в orphan container.
        account_id = self.accounts_widget.selected_account_id()
        self.add_project_button.setEnabled(account_id > 0 and self._project_thread is None)
        if hasattr(self, "export_account_metadata_button"):
            self.export_account_metadata_button.setEnabled(account_id > 0)
        self.claim_legacy_project_button.setVisible(account_id == 0)
        self.claim_legacy_project_button.setEnabled(account_id == 0 and self._selected_project_id() > 0)
        selected_count = len(self._selected_project_ids())
        delete_busy = self._project_delete_thread is not None
        if hasattr(self, "delete_selected_projects_button"):
            self.delete_selected_projects_button.setEnabled(selected_count > 0 and not delete_busy)
            self.delete_selected_projects_button.setText(
                "🗑 Удаление…" if delete_busy
                else (f"🗑 Удалить ({selected_count})" if selected_count > 1 else "🗑 Удалить")
            )
        if hasattr(self, "bulk_rulate_chapters_button"):
            eligible = [
                row for row in self._selected_projects()
                if int(row.get("rulate_book_id") or 0) > 0 and int(row.get("account_id") or 0) > 0
            ]
            bulk_busy = bool(self._bulk_rulate_project_ids)
            can_start = bool(eligible) and not bulk_busy and not delete_busy
            self.bulk_rulate_chapters_button.setEnabled(can_start)
            self.bulk_rulate_metadata_button.setEnabled(can_start)
            self.bulk_rulate_chapters_button.setText(f"Собрать главы ({len(eligible)})")
            self.bulk_rulate_metadata_button.setText(f"Собрать жанры и теги ({len(eligible)})")
            self.bulk_rulate_stop_button.setEnabled(bulk_busy)
            if hasattr(self, "bulk_ads_button"):
                ads_busy = self._chapter_ads_controller.is_running()
                self.bulk_ads_button.setEnabled(
                    can_start and not ads_busy
                    and not self._chapter_maintenance_controller.is_running()
                    and not self._publisher_is_running()
                )
                self.bulk_ads_button.setText(f"Реклама ({len(eligible)})")
                self.bulk_ads_stop_button.setEnabled(
                    ads_busy and bool(getattr(self, "_active_bulk_ads_project_ids", []))
                )

    def _open_selected_projects_ads(self) -> None:
        from full_cycle_app.advertising.ui.bulk import BulkChapterAdsDialog

        account_id = int(self.accounts_widget.selected_account_id() or 0)
        rows = [dict(row) for row in self._selected_projects()]
        rows = [row for row in rows if int(row.get("account_id") or 0) == account_id
                and int(row.get("rulate_book_id") or 0) > 0]
        if account_id <= 0 or not rows:
            QMessageBox.information(self, "Реклама", "Выделите книги в таблице выбранного Rulate-аккаунта")
            return
        if (self._chapter_ads_controller.is_running()
                or self._chapter_maintenance_controller.is_running()
                or self._publisher_is_running()
                or self._source_is_running()
                or self._is_translation_running()
                or (self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning())
                or bool(self._bulk_rulate_project_ids)):
            QMessageBox.information(self, "Реклама", "Сначала завершите другие операции с Rulate")
            return
        dialog = BulkChapterAdsDialog(
            project_store=self._project_store,
            account_id=account_id,
            owner_projects=rows,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.position:
            return
        ids = [int(row["id"]) for row in rows]
        self._active_bulk_ads_project_ids = ids
        try:
            info = self._chapter_ads_controller.start_bulk(
                account_id=account_id,
                owner_project_ids=ids,
                advertised_project_ids=dialog.selected_advertised_ids(),
                position=dialog.position,
                delay_sec=dialog.delay_sec,
            )
            self._append_log(
                f"[ADS BULK] Подготовлено: {info['changed']} глав; "
                f"пропущено: {info['skipped']}"
            )
            self._update_project_actions()
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self._active_bulk_ads_project_ids = []
            self._update_project_actions()
            QMessageBox.warning(self, "Массовая реклама", str(exc))

    def _stop_selected_projects_ads(self) -> None:
        if self._active_bulk_ads_project_ids:
            self._chapter_ads_controller.stop()

    def _export_account_metadata(self) -> None:
        # Экспортирует всё содержимое выбранного аккаунта из локальной SQLite,
        # не ограничиваясь выделенными книгами и фильтрами таблицы.
        aid = self.accounts_widget.selected_account_id()
        if aid <= 0:
            QMessageBox.information(self, "Экспорт метаданных", "Выберите Rulate-аккаунт")
            return
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Экспорт метаданных", "Rulate-аккаунт не найден")
            return
        safe_login = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(account.get("login") or aid))
        safe_login = safe_login.strip(" .") or str(aid)
        default_name = f"rulate-{safe_login}-metadata-{datetime.now():%Y%m%d-%H%M%S}.json"
        path, _selected_filter = QFileDialog.getSaveFileName(
            self, "Экспорт метаданных аккаунта", str(Path.home() / default_name), "JSON (*.json)"
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".json":
            target = target.with_name(target.name + ".json")
        try:
            payload = build_account_metadata_export(self._project_store, aid)
            saved = write_account_metadata_json(payload, target)
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Экспорт метаданных", f"Не удалось сохранить экспорт:\n{exc}")
            return
        books = int(payload["book_count"])
        chapters = int(payload["exported_chapter_count"])
        incomplete = int(payload["books_with_incomplete_toc"])
        self.status.setText(f"Метаданные экспортированы: {books} книг, {chapters} глав")
        self._append_log(
            f"[RULATE_METADATA_EXPORT] account={aid} | books={books} | "
            f"chapters={chapters} | incomplete_toc={incomplete} | file={saved}"
        )
        message = f"Сохранено {books} книг и {chapters} ссылок на главы.\n\nФайл: {saved}"
        if incomplete:
            message += (
                f"\n\nВнимание: у {incomplete} книг оглавление в локальной базе неполное "
                "или ещё не собиралось. Экспорт содержит только имеющиеся ссылки."
            )
        QMessageBox.information(self, "Экспорт метаданных", message)

    def _claim_legacy_project(self) -> None:
        # Одноразово переносит только legacy account_id=0 project в выбранный реальный account и затем запрещает смену owner.
        if self.accounts_widget.selected_account_id() != 0:
            return
        project_id = self._selected_project_id()
        if project_id <= 0:
            QMessageBox.information(self, "Legacy проект", "Выберите непривязанный проект")
            return
        accounts = self._project_store.list_accounts()
        if not accounts:
            QMessageBox.information(self, "Legacy проект", "Сначала добавьте Rulate-аккаунт")
            return
        labels = [str(account.get("login") or f"ID {account.get('id')}") for account in accounts]
        label, accepted = QInputDialog.getItem(
            self,
            "Привязать старый проект",
            "Аккаунт-владелец (после сохранения изменить нельзя):",
            labels,
            0,
            False,
        )
        if not accepted:
            return
        index = labels.index(label)
        account_id = int(accounts[index].get("id") or 0)
        try:
            self._project_store.assign_project_account(project_id, account_id)
        except ValueError as exc:
            QMessageBox.warning(self, "Legacy проект", str(exc))
            return
        self._append_log(f"[PROJECT] legacy owner assigned | project={project_id} | account={account_id}")
        self._reload_accounts()
        self.accounts_widget.select_account(account_id)
        self._reload_projects(select_project_id=project_id)
    def _on_project_filter_changed(self, _state: int = 0) -> None:
        # Сохраняет lifecycle-фильтры; эти же галочки ограничивают массовый Rulate TOC sync.
        ui_preferences.update({
            "main.projects.filter.active": self.project_filter_active.isChecked(),
            "main.projects.filter.completed": self.project_filter_completed.isChecked(),
            "main.projects.filter.archive": self.project_filter_archive.isChecked(),
        })
        # A checkbox is a view-only change: filter cached rows rather than rerun
        # the multi-table SQLite account query in the Qt event handler.
        account_id = self.accounts_widget.selected_account_id()
        if account_id == self._account_projects_loaded_id:
            self._apply_account_projects_rows(self._account_projects_all_rows, account_id)
        elif self._account_projects_pending or self._account_projects_thread is not None:
            # The arriving background result will use the most recent checkboxes.
            pass
        else:
            self._request_account_projects_load(account_id)
    def _selected_project_lifecycles(self) -> set[str]:
        # Возвращает lifecycle-категории, отмеченные в панели «Показывать».
        if getattr(self, "project_filter_active", None) is None:
            return {"active", "completed", "archive"}
        selected_lifecycles: set[str] = set()
        if self.project_filter_active.isChecked():
            selected_lifecycles.add("active")
        if self.project_filter_completed.isChecked():
            selected_lifecycles.add("completed")
        if self.project_filter_archive.isChecked():
            selected_lifecycles.add("archive")
        return selected_lifecycles
    def _account_sync_project_ids(self, account_id: int) -> list[int]:
        # Ограничивает массовый Rulate TOC sync теми lifecycle-категориями, которые видимы по галочкам UI.
        selected_lifecycles = self._selected_project_lifecycles()
        return project_ids_for_lifecycles(
            self._project_store.list_projects(int(account_id or 0)),
            selected_lifecycles,
            require_rulate_book=True,
        )
    def _set_projects_account_context(self, account_id: int, *, loading: bool = False) -> None:
        # The left account list is already in memory: no SQLite access here.
        if account_id == 0:
            label = "⚠ Непривязанные старые проекты"
        elif account_id < 0:
            label = "Выберите аккаунт"
        else:
            account = next(
                (item for item in self.accounts_widget._accounts if int(item.get("id") or 0) == account_id),
                None,
            )
            label = f"Проекты: {account.get('login')}" if account else "Проекты"
        self.projects_context_label.setText(f"{label} — загрузка…" if loading else label)

    def _apply_account_projects_rows(
        self, rows: list[dict], account_id: int, selected_lifecycles: set[str] | None = None
    ) -> None:
        # Filter and paint only in the Qt GUI thread; stale account rows are never shown.
        if int(account_id) != self.accounts_widget.selected_account_id():
            return
        selected_id = self._selected_project_id()
        preferred = getattr(self, "_account_projects_preferred_selection", None)
        if preferred and preferred[0] == int(account_id):
            selected_id = preferred[1]
        saved_view = self._account_projects_view_state.get(int(account_id))
        if selected_lifecycles is None:
            selected_lifecycles = self._selected_project_lifecycles()
        visible_rows = [
            row for row in rows
            if str(row.get("lifecycle_status") or "active").strip().lower() in selected_lifecycles
        ]
        self._set_projects_account_context(account_id)
        self._projects_model.set_rows(visible_rows)
        restore_view = (saved_view is not None and not (preferred and preferred[0] == int(account_id))
                        and self._projects_model.row_for_project_id(selected_id) < 0)
        if restore_view:
            selected_id = saved_view[0]
        if preferred and preferred[0] == int(account_id):
            self._account_projects_preferred_selection = None
        header = self.projects_table.horizontalHeader()
        if self._projects_model.sort_column < 0:
            header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        if selected_id > 0 and self._projects_model.row_for_project_id(selected_id) >= 0:
            self._select_project_by_id(selected_id)
        elif self._projects_model.rowCount() > 0:
            self.projects_table.selectRow(0)
        if restore_view:
            self.projects_table.verticalScrollBar().setValue(saved_view[1])
        self._update_project_actions()

    def _request_account_projects_load(self, account_id: int) -> None:
        # Debounce clicks and serialize readers: A->B->A must end showing A, not B.
        if self._account_projects_loaded_id >= 0:
            self._account_projects_view_state[self._account_projects_loaded_id] = (
                self._selected_project_id(), self.projects_table.verticalScrollBar().value(),
            )
        self._account_projects_generation += 1
        self._account_projects_timer.stop()
        cached = self._project_store.get_cached_project_rows(account_id)
        if cached is not None:
            self._account_projects_pending = False
            self._account_projects_loaded_id = int(account_id)
            self._account_projects_all_rows = cached
            self._apply_account_projects_rows(cached, account_id)
            return
        self._account_projects_pending = True
        self._account_projects_loaded_id = -2
        self._account_projects_all_rows = []
        self._set_projects_account_context(account_id, loading=account_id >= 0)
        self._projects_model.set_rows([])
        self._update_project_actions()
        self._account_projects_timer.start()

    def _start_account_projects_load(self) -> None:
        if not self._account_projects_pending:
            return
        if self._account_projects_thread is not None:
            # Don't start a second large SQLite read while one is in flight.
            return
        self._account_projects_pending = False
        account_id = self.accounts_widget.selected_account_id()
        generation = self._account_projects_generation
        thread = AccountProjectsLoadThread(self._project_store, account_id, generation, self)
        self._account_projects_thread = thread
        thread.loaded.connect(self._on_account_projects_loaded)
        thread.finished.connect(self._on_account_projects_thread_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_account_projects_loaded(
        self, generation: int, account_id: int, payload: object, error: str, elapsed_ms: float
    ) -> None:
        if not is_current_account_result(
            generation=generation,
            current_generation=self._account_projects_generation,
            account_id=account_id,
            selected_account_id=self.accounts_widget.selected_account_id(),
        ):
            return
        if error:
            self._set_projects_account_context(account_id)
            self.status.setText(f"Не удалось загрузить список книг: {error}")
            self._append_log(f"[ACCOUNT_PROJECTS] account={account_id} | ERROR {error}")
            return
        rows = list(payload) if isinstance(payload, list) else []
        self._account_projects_loaded_id = account_id
        self._account_projects_all_rows = rows
        self._apply_account_projects_rows(rows, account_id)
        self._append_log(
            f"[PERF] account_switch | account={account_id} | "
            f"books={len(rows)} | sqlite={elapsed_ms:.1f} ms"
        )

    def _on_account_projects_thread_finished(self) -> None:
        self._account_projects_thread = None
        # The previous reader has returned: start only the last queued account.
        if self._account_projects_pending and not self._account_projects_timer.isActive():
            self._start_account_projects_load()

    @profiled_operation("ui", "reload_projects")
    def _reload_projects(self, *, select_project_id: int = 0) -> None:
        # Full refresh may scan chapters, sources and team snapshots; never run
        # that query synchronously on the GUI thread (including after workers finish).
        account_id = self.accounts_widget.selected_account_id()
        if select_project_id > 0:
            self._account_projects_preferred_selection = (int(account_id), int(select_project_id))
        self._request_account_projects_load(account_id)

    def _project_lifecycle_visible(self, row: dict) -> bool:
        # Проверяет только UI-фильтр lifecycle для точечного обновления одной строки.
        lifecycle = str(row.get("lifecycle_status") or "active").strip().lower()
        if getattr(self, "project_filter_active", None) is None:
            return True
        return (
            (lifecycle == "active" and self.project_filter_active.isChecked())
            or (lifecycle == "completed" and self.project_filter_completed.isChecked())
            or (lifecycle == "archive" and self.project_filter_archive.isChecked())
        )
    @profiled_operation("ui", "refresh_project_row")
    def _refresh_project_row(self, project_id: int) -> None:
        # Перечитывает и перерисовывает только одну строку главного списка проектов.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        row = self._project_store.get_project_list_row(pid)
        account_id = self.accounts_widget.selected_account_id()
        if (
            row is None
            or int(row.get("account_id") or 0) != int(account_id)
            or not self._project_lifecycle_visible(row)
        ):
            self._projects_model.remove_project(pid)
            self._update_project_actions()
            return
        self._projects_model.upsert_row(row)
        self._update_project_actions()
    def _queue_project_row_refresh(self, project_id: int) -> None:
        # Коалесцирует частые worker-события одного проекта в один точечный UI refresh.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        self._dirty_project_ids.add(pid)
        if not self._source_refresh_timer.isActive():
            self._source_refresh_timer.start()
    @profiled_operation("ui", "flush_project_row_refreshes")
    def _flush_project_row_refreshes(self) -> None:
        # A full background read supersedes all stale per-project refreshes.
        if self._account_projects_loaded_id != self.accounts_widget.selected_account_id():
            self._dirty_project_ids.clear()
            return
        project_ids = sorted(self._dirty_project_ids)
        self._dirty_project_ids.clear()
        for project_id in project_ids:
            self._refresh_project_row(project_id)
    def _selected_project_ids(self) -> list[int]:
        selection_model = self.projects_table.selectionModel()
        if selection_model is None:
            return []
        project_ids = {
            self._projects_model.project_id_at(index.row())
            for index in selection_model.selectedRows(self.COL_ID)
        }
        return sorted(pid for pid in project_ids if pid > 0)
    def _selected_projects(self) -> list[dict]:
        selection_model = self.projects_table.selectionModel()
        if selection_model is None:
            return []
        rows = sorted({index.row() for index in selection_model.selectedRows(self.COL_ID)})
        return [project for row in rows if (project := self._projects_model.project_at(row))]
    def _selected_project_id(self) -> int:
        # Current row remains the primary project; additional rows are used by bulk actions.
        index = self.projects_table.currentIndex()
        if not index.isValid():
            return 0
        return self._projects_model.project_id_at(index.row())
    def _show_project_context_menu(self, point) -> None:
        # The clicked row is authoritative, not the previously selected book.
        index = self.projects_table.indexAt(point)
        if not index.isValid():
            return
        project = self._projects_model.project_at(index.row())
        project_id = int(project.get("id") or 0)
        if project_id <= 0:
            return
        if int(project.get("account_id") or 0) != self.accounts_widget.selected_account_id():
            return
        was_pinned = bool(int(project.get("is_pinned") or 0))
        menu = QMenu(self.projects_table)
        toggle_action = menu.addAction("Открепить" if was_pinned else "Закрепить")
        selected_action = menu.exec(self.projects_table.viewport().mapToGlobal(point))
        if selected_action is not toggle_action:
            return
        now_pinned = not was_pinned
        try:
            self._project_store.set_project_pinned(project_id, now_pinned)
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Закрепление книги", str(exc))
            return
        # The DB/list-cache revision has changed; keep the already visible
        # account rows in sync without launching another large SQL query.
        for cached_row in self._account_projects_all_rows:
            if int(cached_row.get("id") or 0) == project_id:
                cached_row["is_pinned"] = int(now_pinned)
                break
        if int(project.get("account_id") or 0) == self.accounts_widget.selected_account_id():
            new_row = self._projects_model.set_project_pinned(project_id, now_pinned)
            if new_row >= 0:
                self._select_project_by_id(project_id)
                self.projects_table.scrollTo(self._projects_model.index(new_row, self.COL_TITLE))
        self.status.setText("Книга закреплена" if now_pinned else "Закрепление снято")

    def _add_project(self) -> None:
        # Создаёт проект только внутри выбранного real account container и не предлагает менять владельца.
        if self._project_thread is not None:
            QMessageBox.information(self, "Проект", "Добавление проекта уже выполняется")
            return
        account_id = self.accounts_widget.selected_account_id()
        account = self._project_store.get_account(account_id) if account_id > 0 else None
        if not account:
            QMessageBox.information(self, "Проект", "Сначала выберите Rulate-аккаунт")
            return
        dialog = AddProjectDialog(account_login=str(account.get("login") or ""), parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        raw_url = dialog.get_url()
        self._pending_project_account_id = account_id
        if not raw_url:
            return
        self.status.setText("Читаю проект Rulate…")
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self._append_log(f"[PROJECT] resolve | account={account_id} | {raw_url}")
        self._project_thread = QThread(self)
        self._project_worker = RulateProjectResolveWorker(raw_url)
        self._project_worker.moveToThread(self._project_thread)
        self._project_thread.started.connect(self._project_worker.run)
        self._project_worker.finished.connect(self._on_project_resolved)
        self._project_worker.failed.connect(self._on_project_resolve_failed)
        self._project_worker.finished.connect(self._project_thread.quit)
        self._project_worker.failed.connect(self._project_thread.quit)
        self._project_thread.finished.connect(self._cleanup_project_worker)
        self._project_thread.start()
    def _on_project_resolved(self, info: object) -> None:
        # Сохраняет полученный Rulate проект и обновляет основную таблицу.
        if not isinstance(info, RulateProjectInfo):
            self._on_project_resolve_failed("Некорректный ответ Rulate resolver")
            return
        try:
            existing = self._project_store.get_project_by_rulate_id(info.book_id)
            if existing:
                raise ValueError(f"Проект Rulate {info.book_id} уже зарегистрирован как ID {existing['id']}")
            project_id = self._project_store.add_project(
                rulate_book_id=info.book_id,
                rulate_url=info.url,
                title_ru=info.title_ru,
                rulate_chapter_count=info.chapter_count,
                account_id=self._pending_project_account_id,
            )
            # Resolver already fetched this book's HTML: keep its bookmark count.
            if info.bookmark_count is not None:
                self._project_store.update_rulate_bookmark_by_site_id(info.book_id, info.bookmark_count)
            context = PipelineContext.create(str(project_id))
            self._diagnostics.record(
                context,
                PipelineStage.ORCHESTRATOR,
                "project_created",
                "Rulate project registered",
                details={
                    "rulate_book_id": info.book_id,
                    "rulate_url": info.url,
                    "title_ru": info.title_ru,
                    "rulate_chapter_count": info.chapter_count,
                },
            )
            self._append_log(
                f"[PROJECT] created | id={project_id} | rulate={info.book_id} | chapters={info.chapter_count} | {info.title_ru}"
            )
            self.status.setText("Проект добавлен")
            self._reload_accounts()
            self._refresh_project_row(project_id)
            self._select_project_by_id(project_id)
            # После регистрации проекта автоматически снимаем полный Rulate TOC.
            # Запуск откладывается до cleanup resolver-thread, чтобы progress/thread lifecycle не пересекались.
            self._pending_auto_rulate_sync_project_id = int(project_id)
        except (ValueError, sqlite3.IntegrityError) as exc:
            QMessageBox.warning(self, "Добавить проект", str(exc))
    def _on_project_resolve_failed(self, message: str) -> None:
        # Показывает ошибку чтения Rulate и сохраняет traceback в консоль.
        text = str(message or "Не удалось получить проект Rulate")
        self.status.setText("Ошибка добавления проекта")
        self._append_log(f"[PROJECT ERROR] {text}")
        QMessageBox.warning(self, "Добавить проект", text)
    def _cleanup_project_worker(self) -> None:
        # Очищает ссылки на завершённый Rulate worker и прячет progress общего окна.
        if self._project_worker is not None:
            self._project_worker.deleteLater()
        if self._project_thread is not None:
            self._project_thread.deleteLater()
        self._project_worker = None
        self._project_thread = None
        self._pending_project_account_id = 0
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        auto_sync_project_id = int(self._pending_auto_rulate_sync_project_id or 0)
        self._pending_auto_rulate_sync_project_id = 0
        if auto_sync_project_id > 0:
            QTimer.singleShot(0, lambda pid=auto_sync_project_id: self._start_rulate_sync(pid, mode="toc"))
    def _select_project_by_id(self, project_id: int) -> None:
        # Select a project after model refresh/sort without scanning QTableWidget items.
        row = self._projects_model.row_for_project_id(int(project_id or 0))
        if row >= 0:
            self.projects_table.selectRow(row)
    def _set_project_lifecycle_status(self, project_id: int, lifecycle_status: str) -> None:
        pid = int(project_id or 0)
        try:
            self._project_store.set_project_lifecycle_status(pid, str(lifecycle_status or "active"))
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self._project_card or self, "Состояние проекта", str(exc))
            return
        self._refresh_project_row(pid)
        self._select_project_by_id(pid)
        self._refresh_project_card(pid)
    def _on_project_double_clicked(self, index: QModelIndex) -> None:
        # Открывает карточку проекта по двойному клику на любую ячейку его строки.
        _ = index
        project_id = self._selected_project_id()
        if project_id > 0:
            self._open_project_card(project_id)
    def _open_project_card(self, project_id: int) -> None:
        # Открывает модальную карточку проекта и подключает проектные действия.
        project = self._project_store.get_project(project_id)
        if not project:
            QMessageBox.warning(self, "Проект", "Проект не найден")
            return
        sources = self._project_store.list_sources(project_id)
        dialog = ProjectCardDialog(
            project=project,
            sources=sources,
            project_store=self._project_store,
            review_api_provider=self._post_review_api_context,
            parent=self,
        )
        self._project_card = dialog
        dialog.add_source_requested.connect(self._add_source_for_project)
        dialog.source_file_import_requested.connect(self._import_source_file_for_project)
        dialog.translation_file_import_requested.connect(self._import_translation_file_for_project)
        dialog.source_properties_requested.connect(self._scan_rulate_project_source)
        dialog.stop_source_requested.connect(self._stop_source)
        dialog.source_toc_requested.connect(self._collect_selected_source_toc)
        dialog.source_selected.connect(self._load_source_toc_in_card)
        dialog.source_auto_check_changed.connect(self._set_source_auto_check)
        dialog.parse_text_requested.connect(self._parse_text_for_project)
        dialog.source_chapter_open_requested.connect(self._open_source_chapter_editor)
        dialog.manual_source_text_requested.connect(self._open_manual_source_text_editor)
        dialog.translated_chapter_open_requested.connect(self._open_translated_chapter_editor)
        dialog.publish_requested.connect(self._publish_project_chapters)
        dialog.stop_publish_requested.connect(self._stop_publish)
        dialog.rulate_toc_sync_requested.connect(self._sync_rulate_toc)
        dialog.rulate_text_sync_requested.connect(self._sync_rulate_texts)
        dialog.stop_rulate_sync_requested.connect(self._stop_rulate_sync)
        dialog.chapter_link_requested.connect(self._save_chapter_links)
        dialog.chapter_unlink_requested.connect(self._remove_chapter_links)
        dialog.stop_text_requested.connect(self._stop_source)
        dialog.translate_requested.connect(self._translate_project_chapters)
        dialog.add_translation_keys_requested.connect(self._add_live_translation_keys)
        dialog.stop_translation_requested.connect(self._stop_translation)
        dialog.glossary_save_requested.connect(self._save_project_glossary)
        dialog.glossary_reload_requested.connect(self._reload_project_glossary)
        dialog.glossary_generate_requested.connect(self._generate_project_glossary)
        dialog.glossary_generate_new_requested.connect(self._generate_project_glossary_new)
        dialog.delete_project_requested.connect(self._delete_project_from_card)
        dialog.lifecycle_status_changed.connect(self._set_project_lifecycle_status)
        dialog.open_rulate_requested.connect(self._open_project_rulate_in_account_profile)
        dialog.open_project_url_requested.connect(self._open_project_rulate_in_account_profile)
        dialog.ads_excluded_changed.connect(self._set_project_ads_excluded)
        dialog.chapter_ads_refresh_requested.connect(self._refresh_project_chapter_ads)
        dialog.stop_chapter_ads_requested.connect(self._stop_project_chapter_ads)
        dialog.chapter_reupload_requested.connect(lambda payload: self._run_rulate_chapter_maintenance(payload, "reupload"))
        dialog.file_reupload_requested.connect(self._reupload_rulate_chapters_from_file)
        dialog.chapter_delete_requested.connect(lambda payload: self._run_rulate_chapter_maintenance(payload, "delete"))
        dialog.stop_chapter_maintenance_requested.connect(self._chapter_maintenance_controller.stop)
        if self._active_source_project_id == project_id and self._source_is_running():
            if self._active_source_mode == "text":
                dialog.set_parse_busy(True)
            else:
                dialog.set_source_busy(True)
        if project_id in self._translation_task_snapshots:
            dialog.set_translation_tasks(self._translation_task_snapshots[project_id])
            dialog.set_translation_task_stage(self._translation_task_stages.get(project_id, "Gemini Translator"))
            dialog.set_translation_progress(self._translation_task_progress.get(project_id, 0))
            dialog.set_translation_network_state(self._translation_network_states.get(project_id, {}))
        active_translation_controller = self._active_translation_controller_for_ui()
        if active_translation_controller is not None and active_translation_controller.is_running() and self._active_translation_project_id == project_id:
            dialog.set_translation_mode(self._active_translation_backend)
            dialog.set_translation_busy(True)
            dialog.set_translation_tasks(active_translation_controller.current_task_snapshot())
        if self._publisher_is_running() and self._active_publisher_project_id == project_id:
            dialog.set_publish_busy(True)
        if self._chapter_ads_controller.is_running() and self._active_chapter_ads_project_id == project_id:
            dialog.set_chapter_ads_busy(True)
        if self._chapter_maintenance_controller.is_running() and self._active_chapter_maintenance_project_id == project_id:
            dialog.set_chapter_maintenance_busy(True)
        dialog.set_chapter_ad_summary(self._project_store.get_project_ad_summary(project_id))
        if self._rulate_sync_worker is not None and self._rulate_sync_worker.isRunning() and self._active_rulate_sync_project_id == project_id:
            dialog.set_rulate_sync_busy(True, mode=getattr(self._rulate_sync_worker, "_mode", ""))
        dialog.set_rulate_sync_counts(self._project_store.rulate_sync_counts(project_id))
        self._load_rulate_toc_in_card(project_id)
        if dialog.selected_source_book_id > 0:
            selected_source = next(
                (item for item in sources if int(item.get("source_book_id") or 0) == dialog.selected_source_book_id),
                None,
            )
            if selected_source is not None and (self._gemini_project_folder(project_id) / "source.epub").is_file():
                try:
                    recovered = self._ensure_translation_controller().reconcile_completed_outputs(
                        project_id, int(selected_source.get("id") or 0)
                    )
                    if int(recovered.get("saved") or 0) > 0:
                        self._on_translation_log(
                            f"[TRANSLATOR-RECOVERY] После crash восстановлено переводов в project DB: {int(recovered.get('saved') or 0)}"
                        )
                except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
                    self._on_translation_log(f"[TRANSLATOR-RECOVERY WARN] {exc}")
            self._load_source_toc_in_card(dialog.selected_source_book_id)
        self._load_project_glossary_in_card(project_id)
        dialog.exec()
        if self._project_card is dialog:
            self._project_card = None
        self._refresh_project_row(project_id)
        self._select_project_by_id(project_id)
    def _import_source_file_for_project(self, project_id: int) -> None:
        # N21 compatibility layer: EPUB stays native; TXT/DOCX/HTML/FB2/ZIP are normalized to text and
        # then pass through the existing chapter-boundary wizard. The temporary EPUB remains transport-only.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        if self._active_source_project_id == pid and self._source_is_running():
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите текущий сбор источника")
            return
        if self._is_translation_running() and self._active_translation_project_id == pid:
            QMessageBox.information(self._project_card or self, "Источник", "Сначала завершите текущий перевод")
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self._project_card or self,
            "Загрузить источник из файла",
            "",
            (
                "Книги (*.epub *.txt *.docx *.html *.htm *.fb2 *.zip);;"
                "EPUB (*.epub);;TXT (*.txt);;Word (*.docx);;HTML (*.html *.htm);;"
                "FB2 (*.fb2);;ZIP с DOCX (*.zip);;Все файлы (*.*)"
            ),
        )
        if not file_path:
            return
        path = Path(file_path)
        suffix = path.suffix.lower()
        supported = {".epub", ".txt", ".docx", ".html", ".htm", ".fb2", ".zip"}
        if suffix not in supported:
            QMessageBox.warning(
                self._project_card or self,
                "Источник",
                "Поддерживаются EPUB, TXT, DOCX, HTML/HTM, FB2 и ZIP с DOCX",
            )
            return
        generated_epub: Path | None = None
        temp_dir = None
        source_kind = {
            ".epub": "EPUB",
            ".txt": "TXT",
            ".docx": "DOCX",
            ".html": "HTML",
            ".htm": "HTML",
            ".fb2": "FB2",
            ".zip": "ZIP/DOCX",
        }.get(suffix, suffix.lstrip(".").upper())
        chapters: list[dict] = []
        candidates = []
        source_book_id = 0
        try:
            if suffix != ".epub":
                from full_cycle_app.translation.gemini.utils.txt_importer import TxtImportWizardDialog
                temp_dir = tempfile.TemporaryDirectory(prefix="full_cycle_n21_document_import_")
                wizard_txt_path, converted, was_materialized = prepare_document_txt_for_wizard(path, temp_dir.name)
                source_kind = converted.source_format
                if was_materialized:
                    self._append_log(
                        f"[SOURCE FILE][N21] converted | type={source_kind} | source={path.name} | txt={wizard_txt_path.name}"
                    )
                if converted.embedded_name:
                    self._append_log(
                        f"[SOURCE FILE][N21] ZIP member | source={path.name} | member={converted.embedded_name}"
                    )
                wizard = TxtImportWizardDialog(str(wizard_txt_path), temp_dir.name, self._project_card or self)
                if wizard.exec() != QDialog.DialogCode.Accepted:
                    return
                generated = wizard.get_generated_epub_path()
                if not generated:
                    return
                generated_epub = Path(generated)
                import_epub_path = generated_epub
            else:
                import_epub_path = path
            candidates = inspect_epub_chapters(import_epub_path)
            if not candidates:
                message = (
                    f"После разбора {source_kind} не найдено глав"
                    if suffix != ".epub"
                    else "В EPUB не найдено переводимых HTML/XHTML-глав"
                )
                QMessageBox.warning(self._project_card or self, "Источник", message)
                return
            picker = EpubChapterImportDialog(epub_name=path.name, chapters=candidates, parent=self._project_card or self)
            if picker.exec() != QDialog.DialogCode.Accepted:
                return
            selected = picker.selected_paths()
            if not selected:
                return
            chapters = load_epub_chapters(import_epub_path, selected)
            if not chapters:
                raise ValueError("После выбора не удалось извлечь текст ни одной главы")
            if suffix == ".txt":
                chapters = remap_generated_epub_chapters_to_txt(chapters, path)
                identity = txt_source_identity(path)
                toc_entries = [
                    {"title": item.title, "url": txt_chapter_url(path, index)}
                    for index, item in enumerate(candidates, start=1)
                ]
            elif suffix == ".epub":
                identity = epub_source_identity(path)
                toc_entries = [
                    {"title": item.title, "url": epub_chapter_url(path, item.internal_path)}
                    for item in candidates
                ]
            else:
                chapters = remap_generated_epub_chapters_to_document(chapters, path)
                identity = document_source_identity(path)
                toc_entries = [
                    {"title": item.title, "url": document_chapter_url(path, index)}
                    for index, item in enumerate(candidates, start=1)
                ]
            source_url = identity["source_url"]
            external_id = identity["external_book_id"]
            display_title = identity["display_title"]
            db = ChineseProjectsDatabase(self._source_db_path)
            try:
                source_book = db.find_book_by_source("file", external_id)
                if source_book:
                    source_book_id = int(source_book.get("id") or 0)
                    db.update_book_main_fields(
                        book_id=source_book_id,
                        cn_title=display_title,
                        ru_title=str(source_book.get("ru_title") or ""),
                        en_title=str(source_book.get("en_title") or ""),
                        chapter_count=len(candidates),
                        rulate_url=str(source_book.get("rulate_url") or ""),
                        rulate_status=str(source_book.get("rulate_status") or "unknown"),
                        notes=str(source_book.get("notes") or ""),
                        title_normalized=str(source_book.get("title_normalized") or ""),
                    )
                else:
                    source_book_id = db.create_book(
                        cn_title=display_title,
                        chapter_count=len(candidates),
                        rulate_status="unknown",
                        notes=f"Импорт из {source_kind}: {path.name}",
                    )
                db.add_or_update_source(
                    book_id=source_book_id,
                    domain="file",
                    book_url=source_url,
                    external_book_id=external_id,
                    chapter_count=len(candidates),
                    is_primary=True,
                    last_scan_status="ok",
                    last_error="",
                )
                db.replace_book_toc_entries(
                    book_id=source_book_id,
                    source_url=source_url,
                    entries=toc_entries,
                )
            finally:
                db.close()
            project_source_id = self._project_store.add_or_update_source(
                project_id=pid,
                source_book_id=source_book_id,
                source_url=source_url,
                domain="file",
                external_book_id=external_id,
                toc_count=len(candidates),
            )
            self._project_store.save_source_chapters(
                project_source_id=project_source_id,
                chapters=chapters,
            )
            self._project_store.set_state(pid, stage="source", status="text_ready")
        except (OSError, ValueError, RuntimeError, TypeError, sqlite3.Error) as exc:
            QMessageBox.warning(self._project_card or self, "Источник", f"Не удалось импортировать {source_kind}: {exc}")
            return
        finally:
            if temp_dir is not None:
                temp_dir.cleanup()
        self._append_log(
            f"[SOURCE FILE] imported | project={pid} | type={source_kind} | file={path.name} | chapters={len(chapters)}"
        )
        self._refresh_project_row(pid)
        self._select_project_by_id(pid)
        self._refresh_project_card(pid)
        card = self._project_card
        if card is not None and card.project_id == pid:
            self._load_source_toc_in_card(source_book_id)
            card.workspace_tabs.setCurrentIndex(1)
            card.set_operation_status(f"{source_kind}: оглавление {len(candidates)}, текст загружен для {len(chapters)} глав")
    def _import_translation_source_options(self, project_id: int) -> tuple[list[dict], int]:
        # Собирает лёгкие target TOC/status snapshots без чтения текстов всех переводов.
        from full_cycle_app.projects.translation_file_import import imported_translation_source_identity

        pid = int(project_id or 0)
        identity = imported_translation_source_identity(self._source_db_path, pid)
        saved_sources = [
            dict(item) for item in self._project_store.list_sources(pid)
            if int(item.get('id') or 0) > 0
        ]
        synthetic = next((
            item for item in saved_sources
            if str(item.get('external_book_id') or '') == identity['external_book_id']
            and str(item.get('domain') or '') == identity['domain']
        ), None)
        synthetic_id = int(synthetic.get('id') or 0) if synthetic else 0
        synthetic_meta = (
            self._project_store.list_source_chapter_metadata(synthetic_id)
            if synthetic_id > 0 else []
        )
        options = [{
            'source_id': 0,
            'label': 'Отдельный источник готовых переводов (без оригиналов)',
            'allowed_indexes': None,
            'states': {int(item['chapter_index']): dict(item) for item in synthetic_meta},
        }]
        from full_cycle_app.books.source_bridge import source_toc_entries
        for source in saved_sources:
            source_id = int(source.get('id') or 0)
            if source_id == synthetic_id:
                continue
            source_book_id = int(source.get('source_book_id') or 0)
            entries = source_toc_entries(source, self._source_db_path) if source_book_id > 0 else []
            states = self._project_store.list_source_chapter_metadata(source_id)
            # A local source chapter may exist even before a catalog TOC refresh.
            allowed = {
                int(item.get('chapter_index') or 0)
                for item in [*entries, *states]
                if int(item.get('chapter_index') or 0) > 0
            }
            label = str(source.get('source_url') or source.get('domain') or f'Источник #{source_id}')
            options.append({
                'source_id': source_id,
                'label': f"Текущий источник: {str(source.get('domain') or 'source')} · {label[:85]}",
                'allowed_indexes': allowed,
                'states': {int(item['chapter_index']): dict(item) for item in states},
            })
        return options, synthetic_id

    def _ensure_imported_translation_source(self, project_id: int) -> int:
        from full_cycle_app.projects.translation_file_import import ensure_imported_translation_source
        return ensure_imported_translation_source(self._project_store, project_id, self._source_db_path)
    def _import_translation_file_for_project(self, project_id: int) -> None:
        # Файлы готовых переводов → мастер границ → preview/mapping → conflict choices → DB edited.
        from full_cycle_app.projects.translation_file_import import (
            TranslationFileImportError,
            import_translations_as_html,
            load_translation_documents_as_chapters,
            load_translation_epub,
        )
        from full_cycle_app.projects.ui.translation_import import (
            TranslationImportConflictsDialog,
            TranslationImportPreviewDialog,
        )

        pid = int(project_id or 0)
        card = self._project_card
        if pid <= 0 or card is None or card.project_id != pid:
            return
        if card._chapter_exchange_is_busy() or self._publisher_is_running():
            QMessageBox.information(card, 'Загрузка перевода', 'Сначала завершите текущую операцию проекта')
            return
        filenames, _ = QFileDialog.getOpenFileNames(
            card, 'Выберите файл или несколько готовых переводов', '',
            'Книги и главы (*.epub *.txt *.docx *.html *.htm *.fb2 *.zip);;'
            'EPUB (*.epub);;TXT (*.txt);;Word (*.docx);;HTML (*.html *.htm);;FB2 (*.fb2);;ZIP с DOCX (*.zip)',
        )
        if not filenames:
            return
        paths = [Path(name) for name in filenames]
        valid_extensions = {'.epub', '.txt', '.docx', '.html', '.htm', '.fb2', '.zip'}
        if any(path.suffix.lower() not in valid_extensions for path in paths):
            QMessageBox.warning(card, 'Загрузка перевода', 'Выбран неподдерживаемый тип файла')
            return
        try:
            if len(paths) == 1 and paths[0].suffix.lower() == '.epub':
                candidates = load_translation_epub(paths[0])
            elif len(paths) > 1:
                candidates = load_translation_documents_as_chapters(paths)
            else:
                choice = QMessageBox.question(
                    card, 'Разметка перевода',
                    'Этот файл содержит несколько глав?\n\n'
                    'Да — открыть мастер распознавания границ и названий.\n'
                    'Нет — считать весь файл одной готовой главой.',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes,
                )
                if choice == QMessageBox.StandardButton.Cancel:
                    return
                if choice == QMessageBox.StandardButton.No:
                    candidates = load_translation_documents_as_chapters(paths)
                else:
                    from full_cycle_app.translation.gemini.utils.txt_importer import TxtImportWizardDialog
                    with tempfile.TemporaryDirectory(prefix='full_cycle_translation_import_') as temporary:
                        wizard_txt, _converted, _temporary = prepare_document_txt_for_wizard(paths[0], temporary)
                        wizard = TxtImportWizardDialog(str(wizard_txt), temporary, card)
                        if wizard.exec() != QDialog.DialogCode.Accepted:
                            return
                        exported_epub = wizard.get_generated_epub_path()
                        if not exported_epub:
                            return
                        candidates = load_translation_epub(exported_epub)
            if not candidates:
                raise TranslationFileImportError('Не найдены непустые главы для импорта')
            options, synthetic_id = self._import_translation_source_options(pid)
            selected = card._selected_source()
            selected_source_id = int(selected.get('id') or 0) if selected else 0
            if selected_source_id == synthetic_id:
                selected_source_id = 0
            preview = TranslationImportPreviewDialog(
                candidates=candidates, sources=options,
                default_source_id=selected_source_id, parent=card,
            )
            if preview.exec() != QDialog.DialogCode.Accepted:
                return
            chosen = preview.selected_chapters()
            source_id = preview.selected_source_id or synthetic_id
            conflicts: list[dict] = []
            if source_id > 0:
                for item in chosen:
                    previous = self._project_store.get_source_chapter(source_id, int(item['chapter_index']))
                    if previous is None:
                        continue
                    if str(previous.get('publish_status') or '') in {'published', 'publishing'}:
                        raise TranslationFileImportError(
                            f'Глава #{item["chapter_index"]} уже опубликована либо публикуется. Обновите предварительный просмотр.'
                        )
                    old = str(previous.get('translated_text') or '')
                    if old.strip() and old.strip() != str(item['translated_text'] or '').strip():
                        conflicts.append({**item, 'old_text': old})
            if conflicts:
                dialog = TranslationImportConflictsDialog(conflicts, card)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                decisions = dialog.decisions()
                for item in chosen:
                    index = int(item['chapter_index'])
                    if index in decisions:
                        item.update(decisions[index])
            accepted_payload = import_translations_as_html(chosen)
            if preview.selected_source_id == 0:
                source_id = self._ensure_imported_translation_source(pid)
            result = self._project_store.import_prepared_chapter_translations(
                project_source_id=source_id,
                translations=accepted_payload,
            )
        except (OSError, ValueError, RuntimeError, TypeError, sqlite3.Error) as exc:
            QMessageBox.warning(card, 'Загрузка перевода', f'Не удалось импортировать главы: {exc}')
            return
        count = int(result.get('imported') or 0)
        skipped = int(result.get('skipped_conflicts') or 0)
        published = int(result.get('skipped_published') or 0)
        unchanged = int(result.get('unchanged') or 0)
        created = int(result.get('created_source_rows') or 0)
        self._append_log(
            f'[TRANSLATION IMPORT] project={pid} | selected={len(chosen)} | stored={count} | '
            f'new_rows={created} | conflicts_kept={skipped} | unchanged={unchanged} | published_locked={published}'
        )
        self._refresh_project_row(pid)
        self._select_project_by_id(pid)
        self._refresh_project_card(pid)
        card = self._project_card
        if card is not None and card.project_id == pid:
            fresh_source = self._project_store.get_project_source(source_id) or {}
            for row_index, source in enumerate(card._sources):
                if int(source.get('id') or 0) == source_id:
                    card.sources_table.selectRow(row_index)
                    break
            self._load_source_toc_in_card(int(fresh_source.get('source_book_id') or 0))
            card.workspace_tabs.setCurrentIndex(1)
            card.set_operation_status(f'Импорт переводов: сохранено {count}; конфликты {skipped}; без изменений {unchanged}')
            if card.project_term_consistency is not None:
                card.project_term_consistency.mark_dirty()
            if getattr(card, 'project_post_review', None) is not None:
                card.project_post_review.mark_dirty()
        QMessageBox.information(
            card or self, 'Переводы загружены',
            f'Выбрано глав: {len(chosen)}\n'
            f'Импортировано: {count}\n'
            f'Создано строк оглавления: {created}\n'
            f'Сохранены существующие: {skipped}\n'
            f'Без изменений: {unchanged}\n'
            f'Защищены опубликованные: {published}\n\n'
            'Теперь откройте вкладку «Источник» и нажмите «Выложить» для обычной публикации.',
        )

    def _refresh_project_card(self, project_id: int) -> None:
        # Перечитывает данные открытой карточки, если она показывает изменившийся проект.
        card = self._project_card
        if card is None or card.project_id != int(project_id or 0):
            return
        project = self._project_store.get_project(project_id)
        if project:
            card.refresh(project=project, sources=self._project_store.list_sources(project_id))
            card.set_rulate_sync_counts(self._project_store.rulate_sync_counts(project_id))
            card.set_chapter_ad_summary(self._project_store.get_project_ad_summary(project_id))
            self._load_rulate_toc_in_card(project_id)
            if card.selected_source_book_id > 0:
                self._load_source_toc_in_card(card.selected_source_book_id)
    def _gemini_project_folder(self, project_id: int) -> Path:
        # Возвращает тот же deterministic project folder, который использует GeminiTranslationController.
        return Path.cwd() / "data" / "gemini" / "projects" / f"project_{int(project_id or 0)}"
    @staticmethod
    def _glossary_signature(rows: object) -> tuple[tuple[str, str, str], ...]:
        # Сравнивает existing project_glossary.json и SQLite mirror без зависимости от порядка/updated_at.
        clean: list[tuple[str, str, str]] = []
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            original = str(item.get("original") or "").strip()
            if not original:
                continue
            clean.append((original, str(item.get("rus") or item.get("translation") or ""), str(item.get("note") or "")))
        return tuple(sorted(clean, key=lambda row: row[0]))
    def _project_glossary_snapshot(self, project_id: int, *, repair_mirror: bool = True) -> list[dict]:
        # Единая проверка наличия glossary: existing JSON и SQLite считаются двумя зеркалами одного project glossary.
        # Старые проекты могли иметь только project_glossary.json, из-за чего UI ошибочно предлагал перевод без глоссария.
        pid = int(project_id or 0)
        if pid <= 0:
            return []
        from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
        manager = TranslationProjectManager(str(self._gemini_project_folder(pid)))
        glossary_path = Path(manager.project_glossary_path)
        file_rows = manager.load_project_glossary() if glossary_path.exists() else []
        db_rows = self._project_store.list_project_glossary(project_id)
        # Непустой existing-файл остаётся authority. Если файл отсутствует/пуст, используем SQLite mirror
        # (это также спасает project glossary при повреждённом/неперенесённом legacy JSON).
        chosen = [dict(item) for item in (file_rows or db_rows) if isinstance(item, dict) and str(item.get("original") or "").strip()]
        if not repair_mirror or not chosen:
            return chosen
        chosen_sig = self._glossary_signature(chosen)
        try:
            if file_rows:
                if self._glossary_signature(db_rows) != chosen_sig:
                    self._project_store.replace_project_glossary(pid, chosen)
                    self._append_log(f"[GLOSSARY-SYNC] project={pid} | project_glossary.json → SQLite | terms={len(chosen)}")
            elif db_rows:
                manager.save_project_glossary(chosen)
                self._append_log(f"[GLOSSARY-SYNC] project={pid} | SQLite → project_glossary.json | terms={len(chosen)}")
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            # Наличие валидного glossary не должно превращаться в блокирующую ошибку только из-за ремонта зеркала.
            self._append_log(f"[GLOSSARY-SYNC WARN] project={pid} | {exc}")
        return chosen
    def _load_project_glossary_in_card(self, project_id: int) -> None:
        # Показывает тот же reconciled glossary snapshot, который используется preflight-ом перевода.
        card = self._project_card
        if card is None or card.project_id != int(project_id or 0):
            return
        card.set_project_glossary(self._project_glossary_snapshot(project_id))
    def _reload_project_glossary(self, project_id: int) -> None:
        # Перечитывает durable project glossary по явному запросу третьей вкладки.
        self._load_project_glossary_in_card(int(project_id or 0))
    def _save_project_glossary(self, project_id: int, glossary: object) -> None:
        # Атомарно сохраняет ручной glossary в existing project file и SQLite mirror с диагностикой.
        pid = int(project_id or 0)
        if pid <= 0:
            return
        if self._is_translation_running():
            QMessageBox.information(self._project_card or self, "Глоссарий", "Сначала завершите текущую Gemini-сессию")
            return
        rows = [dict(item) for item in (glossary or []) if isinstance(item, dict) and str(item.get("original") or "").strip()] if isinstance(glossary, list) else []
        from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager
        manager = TranslationProjectManager(str(self._gemini_project_folder(pid)))
        try:
            manager.save_project_glossary(rows)
            count = self._project_store.replace_project_glossary(pid, rows)
        except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self._project_card or self, "Глоссарий", f"Не удалось сохранить глоссарий: {exc}")
            return
        context = PipelineContext.create(str(pid))
        self._diagnostics.record(
            context, PipelineStage.TRANSLATOR, "glossary_manual_saved",
            f"Ручной project glossary сохранён: {count} терминов", details={"terms": count},
        )
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_project_glossary(rows)
            card.mark_project_glossary_saved()
            card.set_operation_status(f"Глоссарий сохранён: {count} терминов")
    def _load_source_toc_in_card(self, source_book_id: int) -> None:
        # Загружает сохранённое existing-оглавление выбранного источника в открытую карточку проекта.
        card = self._project_card
        if card is None:
            return
        source = next(
            (row for row in self._project_store.list_sources(card.project_id) if int(row.get("source_book_id") or 0) == int(source_book_id or 0)),
            None,
        )
        states = self._project_store.list_source_chapter_metadata(int(source.get("id") or 0)) if source else []
        if source and str(source.get('external_book_id') or '').startswith('prepared-translations-project-') and str(source.get('domain') or '') == 'file':
            # Translation-only imports can be sparse (e.g. 301-315); no fake Chinese TOC placeholders.
            entries = [dict(row) for row in states]
        else:
            from full_cycle_app.books.source_bridge import source_toc_entries
            entries = source_toc_entries(source, self._source_db_path) if source else []
        state_by_index = {int(row.get("chapter_index") or 0): row for row in states}
        for entry in entries:
            state = state_by_index.get(int(entry.get("chapter_index") or 0))
            if state:
                entry.update(
                    parse_status=str(state.get("parse_status") or ""),
                    parse_error=str(state.get("parse_error") or ""),
                    text_len=int(state.get("text_len") or 0),
                    edited_text_len=int(state.get("edited_text_len") or 0),
                    edited_at=str(state.get("edited_at") or ""),
                    translation_status=str(state.get("translation_status") or ""),
                    translation_error=str(state.get("translation_error") or ""),
                    translation_quality_status=str(state.get("translation_quality_status") or ""),
                    translation_revision_id=int(state.get("translation_revision_id") or 0),
                    translated_text_len=int(state.get("translated_text_len") or 0),
                    translated_at=str(state.get("translated_at") or ""),
                    publish_status=str(state.get("publish_status") or ""),
                    publish_error=str(state.get("publish_error") or ""),
                    rulate_chapter_id=int(state.get("rulate_chapter_id") or 0),
                    published_at=str(state.get("published_at") or ""),
                )
        card.set_toc_entries(entries)
        project_source_id = int(source.get("id") or 0) if source else 0
        card.set_chapter_links(
            self._project_store.list_source_rulate_links(card.project_id, project_source_id)
            if project_source_id > 0 else []
        )
    def _load_rulate_toc_in_card(self, project_id: int) -> None:
        # Загружает первую workspace-вкладку из лёгкого snapshot без чтения chapter_html всей книги.
        card = self._project_card
        pid = int(project_id or 0)
        if card is None or card.project_id != pid:
            return
        card.set_rulate_entries(self._project_store.list_rulate_chapter_metadata(pid))
        source = next(
            (row for row in self._project_store.list_sources(pid) if int(row.get("source_book_id") or 0) == card.selected_source_book_id),
            None,
        )
        project_source_id = int(source.get("id") or 0) if source else 0
        card.set_chapter_links(
            self._project_store.list_source_rulate_links(pid, project_source_id)
            if project_source_id > 0 else []
        )
    def _save_chapter_links(self, payload: object) -> None:
        # Сохраняет только явный ручной N:M anchor; номера/LLM-текст для автоматического соответствия не используются.
        data = dict(payload) if isinstance(payload, dict) else {}
        pid = int(data.get("project_id") or 0)
        source_id = int(data.get("project_source_id") or 0)
        try:
            count = self._project_store.add_source_rulate_links(
                pid, source_id,
                list(data.get("source_chapter_indexes") or []),
                list(data.get("rulate_chapter_ids") or []),
            )
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self._project_card or self, "Связь глав", str(exc))
            return
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_chapter_links(self._project_store.list_source_rulate_links(pid, source_id))
            card.set_operation_status(f"Ручная связь сохранена; пар для текущего источника: {count}")
    def _remove_chapter_links(self, payload: object) -> None:
        # Удаляет ручные связи выбранных Rulate-глав с текущим source и сразу перерисовывает обе вкладки.
        data = dict(payload) if isinstance(payload, dict) else {}
        pid = int(data.get("project_id") or 0)
        source_id = int(data.get("project_source_id") or 0)
        try:
            removed = self._project_store.remove_source_rulate_links(
                pid, source_id, list(data.get("rulate_chapter_ids") or [])
            )
        except sqlite3.Error as exc:
            QMessageBox.warning(self._project_card or self, "Связь глав", str(exc))
            return
        card = self._project_card
        if card is not None and card.project_id == pid:
            card.set_chapter_links(self._project_store.list_source_rulate_links(pid, source_id))
            card.set_operation_status(f"Удалено ручных связей: {removed}")
    def _open_manual_source_text_editor(self, payload: object) -> None:
        # Ручной ввод китайского текста для одной TOC-главы без сетевого parser-а.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        chapter_index = int(data.get("chapter_index") or 0)
        if project_source_id <= 0 or chapter_index <= 0:
            QMessageBox.warning(self._project_card or self, "Ручной текст", "Некорректная глава или источник")
            return
        dialog = ManualSourceChapterEditorDialog(
            store=self._project_store,
            project_source_id=project_source_id,
            chapter_index=chapter_index,
            chapter_title=str(data.get("chapter_title") or f"Глава {chapter_index}"),
            chapter_url=str(data.get("chapter_url") or ""),
            parent=self._project_card or self,
        )
        dialog.exec()
        if not dialog.saved:
            return
        self._append_log(
            f"[SOURCE] manual text saved | project={project_id} | source={project_source_id} | chapter={chapter_index}"
        )
        card = self._project_card
        if card is not None and card.project_id == project_id and card.selected_source_book_id > 0:
            self._load_source_toc_in_card(card.selected_source_book_id)
        if project_id > 0:
            self._refresh_project_row(project_id)
    def _open_source_chapter_editor(self, payload: object) -> None:
        # Открывает сохранённую китайскую source-главу и после закрытия обновляет её состояние в TOC.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_source_id = int(data.get("project_source_id") or 0)
        chapter_index = int(data.get("chapter_index") or 0)
        chapter = self._project_store.get_source_chapter(project_source_id, chapter_index)
        if not chapter:
            QMessageBox.warning(self._project_card or self, "Source-глава", "Собранный текст главы не найден в БД")
            return
        dialog = SourceChapterEditorDialog(store=self._project_store, chapter=chapter, parent=self._project_card or self)
        dialog.exec()
        recollect_index = int(dialog.recollect_chapter_index or 0)
        card = self._project_card
        if card is not None and card.selected_source_book_id > 0:
            self._load_source_toc_in_card(card.selected_source_book_id)
        if recollect_index > 0:
            self._recollect_source_chapter(project_source_id, recollect_index)
    def _recollect_source_chapter(self, project_source_id: int, chapter_index: int) -> None:
        # Повторный сбор из source-редактора использует тот же parser worker и перезаписывает только parser source_text.
        source = self._project_store.get_project_source(int(project_source_id or 0))
        index = int(chapter_index or 0)
        if not source or index <= 0:
            QMessageBox.warning(self._project_card or self, "Сбор текста", "Источник или глава больше не существуют")
            return
        project_id = int(source.get("project_id") or 0)
        source_book_id = int(source.get("source_book_id") or 0)
        if project_id <= 0 or source_book_id <= 0:
            QMessageBox.warning(self._project_card or self, "Сбор текста", "Для этого источника нет сохранённого TOC")
            return
        self._parse_text_for_project({
            "project_id": project_id,
            "source": dict(source),
            "start_chapter_index": index,
            "end_chapter_index": index,
        })
    def _open_translated_chapter_editor(self, payload: object) -> None:
        # Открывает reimport-style live-редактор русских глав, сохранённых Gemini Translator в project SQLite.
        data = dict(payload) if isinstance(payload, dict) else {}
        project_id = int(data.get("project_id") or 0)
        project_source_id = int(data.get("project_source_id") or 0)
        chapter_index = int(data.get("chapter_index") or 0)
        project = self._project_store.get_project(project_id)
        chapter = self._project_store.get_source_chapter(project_source_id, chapter_index)
        if not project or not chapter or not str(chapter.get("translated_text") or "").strip():
            QMessageBox.warning(self._project_card or self, "Перевод", "Переведённая глава не найдена в БД")
            return
        dialog = TranslatedChapterEditorDialog(
            store=self._project_store,
            project_source_id=project_source_id,
            project_id=project_id,
            project_title=str(project.get("title_ru") or f"Проект {project_id}"),
            initial_chapter_index=chapter_index,
            parent=self._project_card or self,
        )
        # Alice editor diagnostics are routed into the same project log tab as source/Gemini/QC.
        card = self._project_card
        if card is not None and card.project_id == project_id:
            dialog.project_log_requested.connect(card.append_log)
        # One-chapter Rulate maintenance belongs to the chapter editor, not to the book card.
        dialog.chapter_reupload_requested.connect(lambda action_payload: self._run_rulate_chapter_maintenance(action_payload, "reupload"))
        dialog.chapter_delete_requested.connect(lambda action_payload: self._run_rulate_chapter_maintenance(action_payload, "delete"))
        dialog.stop_chapter_maintenance_requested.connect(self._chapter_maintenance_controller.stop)
        self._chapter_maintenance_controller.busy.connect(dialog.set_chapter_maintenance_busy)
        self._chapter_maintenance_controller.finished.connect(dialog.apply_chapter_maintenance_result)
        self._chapter_maintenance_controller.failed.connect(dialog.set_chapter_maintenance_error)
        if self._chapter_maintenance_controller.is_running() and self._active_chapter_maintenance_project_id == project_id:
            dialog.set_chapter_maintenance_busy(True)
        dialog.exec()
        card = self._project_card
        if card is not None and card.project_id == project_id and card.selected_source_book_id > 0:
            self._load_source_toc_in_card(card.selected_source_book_id)
            if card.project_term_consistency is not None:
                card.project_term_consistency.mark_dirty()
            if getattr(card, "project_post_review", None) is not None:
                card.project_post_review.mark_dirty()
