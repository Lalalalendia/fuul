from __future__ import annotations
import threading
from datetime import datetime
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QMainWindow, QMessageBox
from full_cycle_app.common.activity import activity_registry
from full_cycle_app.common.performance import performance_profiler
from full_cycle_app.projects.ui.deletion import ProjectDeletionWorker
from full_cycle_app.ui.settings import SettingsDialog
class MaintenanceMainWindowActions:
    def _project_delete_block_reason(self, project_id: int) -> str:
        # Возвращает причину, по которой проект сейчас нельзя безопасно удалить.
        pid = int(project_id or 0)
        if pid <= 0:
            return "Некорректный ID проекта"
        if self._active_source_project_id == pid and self._source_is_running():
            return "идёт сбор источника"
        if self._active_chapter_maintenance_project_id == pid and self._chapter_maintenance_controller.is_running():
            return "идёт перевыкладка/удаление Rulate-главы"
        if (
            self._active_translation_project_id == pid
            and self._translation_controller is not None
            and self._translation_controller.is_running()
        ):
            return "идёт Gemini Translator"
        if self._active_publisher_project_id == pid and self._publisher_is_running():
            return "идёт выкладка Rulate"
        if (
            self._active_rulate_sync_project_id == pid
            and self._rulate_sync_worker is not None
            and self._rulate_sync_worker.isRunning()
        ):
            return "идёт синхронизация Rulate"
        if pid in self._bulk_rulate_project_ids:
            return "проект участвует в массовом сборе Rulate"
        project = self._project_store.get_project(pid) or {}
        account_id = int(project.get("account_id") or 0)
        if self._auto_running and any(int(item.get("project_id") or 0) == pid for item in self._auto_plan):
            return "проект участвует в запущенном Авторежиме"
        if self._full_sync_running and account_id > 0 and account_id == int(self._full_sync_account_id or 0):
            return "для аккаунта идёт полная синхронизация"
        if (
            self._account_sync_worker is not None
            and self._account_sync_worker.isRunning()
            and account_id > 0
            and account_id == int(self._active_account_sync_id or 0)
        ):
            return "для аккаунта идёт синхронизация Rulate"
        if (
            self._source_discovery_worker is not None
            and self._source_discovery_worker.isRunning()
            and account_id > 0
            and account_id == int(self._active_source_discovery_account_id or 0)
        ):
            return "для аккаунта идёт поиск источников"
        if (
            self._source_toc_batch_account_id > 0
            and account_id > 0
            and account_id == int(self._source_toc_batch_account_id or 0)
            and (self._source_toc_batch_worker is not None or self._source_toc_batch_thread is not None)
        ):
            return "для аккаунта идёт массовый сбор Source TOC"
        return ""
    def _open_db_backups(self) -> None:
        # Совместимый вход для старых вызовов открывает вкладку бэкапов.
        self._open_settings(SettingsDialog.TAB_BACKUPS)
    def _open_performance_diagnostics(self) -> None:
        # Совместимый вход для старых вызовов открывает вкладку профиля.
        self._open_settings(SettingsDialog.TAB_PROFILE)
    def _run_performance_background(self, kind: str) -> None:
        # Never enumerate Chrome processes or write profiler SQLite from Qt's event loop.
        if getattr(self, "_performance_closing", False):
            return
        key = "_performance_sample_thread" if kind == "sample" else "_performance_flush_thread"
        active = getattr(self, key, None)
        if active is not None and active.is_alive():
            return

        def run() -> None:
            try:
                if kind == "sample":
                    performance_profiler.sample_system_metrics()
                else:
                    performance_profiler.flush()
            except Exception as exc:
                print(f"[PERF WARN] {kind} failed: {exc}", flush=True)

        thread = threading.Thread(target=run, name=f"perf-{kind}", daemon=True)
        setattr(self, key, thread)
        thread.start()

    def _sample_performance_system_metrics(self) -> None:
        self._run_performance_background("sample")

    def _flush_performance_metrics(self) -> None:
        self._run_performance_background("flush")
    def _start_periodic_db_backup(self) -> None:
        # Запускает automatic snapshot только в idle и не конкурирует с translation/source/publish/QC.
        if self._db_backup_thread is not None and self._db_backup_thread.is_alive():
            return
        if activity_registry.is_busy("translation", "source", "publish", "qc", "statistics", "chrome"):
            return
        if activity_registry.is_busy("backup", "project_delete"):
            return
        def run() -> None:
            # Помечает backup activity на весь background snapshot и гарантированно снимает её после ошибки.
            activity_registry.set_active("backup", True)
            try:
                info = self._db_backup_manager.create_backup(reason="periodic", skip_if_unchanged=True)
                if info is not None:
                    print(f"[DB-BACKUP] periodic snapshot: {info.path.name}", flush=True)
            except Exception as exc:
                print(f"[DB-BACKUP WARN] periodic snapshot failed: {exc}", flush=True)
            finally:
                activity_registry.set_active("backup", False)
        self._db_backup_thread = threading.Thread(target=run, name="db-backup", daemon=True)
        self._db_backup_thread.start()
    def _ensure_safety_db_backup(self, reason: str) -> bool:
        # Выполняет safety backup немедленно независимо от idle-policy automatic snapshots.
        try:
            from full_cycle_app.storage.ui.backups import create_safety_backup_with_progress
            info = create_safety_backup_with_progress(self._db_backup_manager, reason, self._project_card or self)
            if info is not None:
                self._append_log(f"[DB-BACKUP] safety snapshot: {info.path.name}")
            return True
        except Exception as exc:
            answer = QMessageBox.warning(
                self,
                "Бэкап БД не создан",
                f"Перед удалением не удалось создать защитный бэкап:\n{exc}\n\nПродолжить без бэкапа?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return answer == QMessageBox.StandardButton.Yes
    def _start_project_deletion(
        self,
        project_ids: list[int],
        *,
        create_backup: bool = True,
        card_project_id: int = 0,
    ) -> None:
        # Запускает safety backup + cascading DELETE в QThread, чтобы SQLite/ZIP никогда не блокировали Qt event loop.
        ids = sorted({int(value or 0) for value in project_ids if int(value or 0) > 0})
        if not ids:
            return
        if self._project_delete_thread is not None:
            QMessageBox.information(self._project_card or self, "Удалить проекты", "Удаление проектов уже выполняется")
            return
        self._project_delete_ids = ids
        self._project_delete_card_id = int(card_project_id or 0)
        self._project_delete_result = {}
        thread = QThread(self)
        worker = ProjectDeletionWorker(
            project_store=self._project_store,
            backup_manager=self._db_backup_manager,
            project_ids=ids,
            create_backup=create_backup,
        )
        worker.moveToThread(thread)
        self._project_delete_thread = thread
        self._project_delete_worker = worker
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_project_delete_worker_result)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(thread.quit)
        thread.finished.connect(self._on_project_delete_thread_finished)
        thread.finished.connect(thread.deleteLater)
        card = self._project_card
        if card is not None and hasattr(card, "delete_button"):
            card.delete_button.setEnabled(False)
        self._update_project_actions()
        count = len(ids)
        self.status.setText(
            f"Создаю защитный бэкап и удаляю проектов: {count}…"
            if create_backup
            else f"Удаляю проектов без бэкапа: {count}…"
        )
        thread.start()
    def _on_project_delete_worker_result(self, payload: object) -> None:
        # Сохраняет результат worker до terminal thread.finished, где UI уже безопасно меняет модель и показывает диалоги.
        self._project_delete_result = dict(payload) if isinstance(payload, dict) else {
            "ok": False,
            "kind": "delete",
            "message": "Worker удаления завершился без результата",
        }
    def _on_project_delete_thread_finished(self) -> None:
        # Завершает async delete: при backup error сохраняет прежнюю возможность продолжить без бэкапа.
        result = dict(self._project_delete_result or {})
        project_ids = list(self._project_delete_ids)
        card_project_id = int(self._project_delete_card_id or 0)
        self._project_delete_thread = None
        self._project_delete_worker = None
        self._project_delete_result = {}
        self._project_delete_ids = []
        self._project_delete_card_id = 0
        card = self._project_card
        if card is not None and hasattr(card, "delete_button"):
            card.delete_button.setEnabled(True)
        self._update_project_actions()
        if not result.get("ok"):
            message = str(result.get("message") or "Неизвестная ошибка")
            if str(result.get("kind") or "") == "backup":
                answer = QMessageBox.warning(
                    self._project_card or self,
                    "Бэкап БД не создан",
                    f"Перед удалением не удалось создать защитный бэкап:\n{message}\n\nПродолжить без бэкапа?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer == QMessageBox.StandardButton.Yes:
                    self._start_project_deletion(
                        project_ids,
                        create_backup=False,
                        card_project_id=card_project_id,
                    )
                else:
                    self.status.setText("Удаление отменено: защитный бэкап не создан")
                return
            QMessageBox.warning(self._project_card or self, "Удалить проекты", f"Не удалось удалить проекты: {message}")
            self.status.setText("Ошибка удаления проектов")
            return
        backup_name = str(result.get("backup_name") or "").strip()
        if backup_name:
            self._append_log(f"[DB-BACKUP] safety snapshot: {backup_name}")
        deleted = int(result.get("deleted") or 0)
        deleted_ids = {int(value or 0) for value in (result.get("project_ids") or project_ids) if int(value or 0) > 0}
        if self._project_card is not None and int(self._project_card.project_id or 0) in deleted_ids:
            self._project_card.accept()
        for project_id in deleted_ids:
            self._projects_model.remove_project(project_id)
        # set_accounts сам эмитит account_selected, поэтому одного reload accounts достаточно: второй full projects reload не нужен.
        self._reload_accounts()
        self.status.setText(f"Удалено проектов: {deleted}")
    def _delete_selected_projects(self) -> None:
        # Валидирует выбор/занятость в GUI, а тяжёлые backup + DELETE отдаёт background worker.
        projects = self._selected_projects()
        project_ids = [int(row.get("id") or 0) for row in projects if int(row.get("id") or 0) > 0]
        if not project_ids:
            QMessageBox.information(self, "Удалить проекты", "Выделите проекты мышью в таблице")
            return
        if self._project_delete_thread is not None:
            QMessageBox.information(self, "Удалить проекты", "Удаление проектов уже выполняется")
            return
        blocked: list[str] = []
        for row in projects:
            pid = int(row.get("id") or 0)
            reason = self._project_delete_block_reason(pid)
            if reason:
                title = str(row.get("title_ru") or f"ID {pid}").strip()
                blocked.append(f"• {title}: {reason}")
        if blocked:
            details = "\n".join(blocked[:10])
            if len(blocked) > 10:
                details += f"\n… и ещё {len(blocked) - 10}"
            QMessageBox.warning(
                self,
                "Удалить проекты",
                "Некоторые выделенные проекты сейчас заняты. Сначала остановите операции:\n\n" + details,
            )
            return
        titles = [str(row.get("title_ru") or f"ID {row.get('id')}").strip() for row in projects]
        preview = "\n".join(f"• {title}" for title in titles[:8])
        if len(titles) > 8:
            preview += f"\n… и ещё {len(titles) - 8}"
        answer = QMessageBox.question(
            self,
            "Удалить проекты",
            f"Удалить {len(project_ids)} выделенных проектов из локальной базы?\n\n"
            f"{preview}\n\n"
            "На Rulate сами книги НЕ удаляются. Локальные данные выделенных проектов будут удалены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        card_project_id = 0
        if self._project_card is not None and int(self._project_card.project_id or 0) in set(project_ids):
            card_project_id = int(self._project_card.project_id or 0)
        self._start_project_deletion(project_ids, create_backup=True, card_project_id=card_project_id)
    def _delete_project_from_card(self, project_id: int) -> None:
        # После подтверждения карточки запускает тот же non-blocking safety backup + delete pipeline.
        reason = self._project_delete_block_reason(project_id)
        if reason:
            QMessageBox.warning(self._project_card or self, "Удалить проект", f"Нельзя удалить проект: {reason}")
            return
        if self._project_delete_thread is not None:
            QMessageBox.information(self._project_card or self, "Удалить проект", "Удаление проектов уже выполняется")
            return
        self._start_project_deletion([project_id], create_backup=True, card_project_id=project_id)
    def _append_log(self, message: str) -> None:
        # Пишет диагностику в консоль с локальным временем; карточка добавляет время в raw-log сама.
        text = str(message or "")
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {text}", flush=True)
        card = self._project_card
        project_ids = {
            int(self._active_source_project_id or 0),
            int(self._active_publisher_project_id or 0),
            int(self._active_rulate_sync_project_id or 0),
            int(self._active_chapter_ads_project_id or 0),
            int(self._active_chapter_maintenance_project_id or 0),
        }
        if card is not None and card.project_id in project_ids and card.project_id > 0:
            card.append_log(text)
    def closeEvent(self, event) -> None:
        # A book portfolio reader is a short-lived thread, but closing the Qt
        # parent while it is active would destroy a running QThread.
        books_tab = getattr(self, "_books_tab", None)
        if books_tab is not None:
            reader = getattr(books_tab, "_reader", None)
            exporter = getattr(books_tab, "_export_worker", None)
            if ((reader is not None and reader.isRunning())
                    or (exporter is not None and exporter.isRunning())):
                QMessageBox.information(
                    self, "Каталог книг", "Чтение баз ещё выполняется. Повторите закрытие после завершения."
                )
                event.ignore()
                return
        # Erolate runs use a shared Rulate Chrome profile. Never dispose the DB
        # or browser context while its background worker is still active.
        erolate_tab = getattr(self, "_erolate_tab", None)
        if erolate_tab is not None and not erolate_tab.can_close():
            erolate_tab.stop_worker()
            QMessageBox.information(self, "Erolate", "Операция ещё завершается. Дождитесь её окончания")
            event.ignore()
            return
        # The directed-links worker uses the same Chrome profiles and SQLite.
        network_tab = getattr(self, "_network_tab", None)
        if network_tab is not None and not network_tab.can_close():
            network_tab.stop_worker()
            QMessageBox.information(self, "Сеть переводов", "Операция ещё завершается. Дождитесь остановки")
            event.ignore()
            return
        # Do not close the shared SQLite store while the switch worker reads it.
        account_thread = getattr(self, "_account_projects_thread", None)
        if account_thread is not None and account_thread.isRunning():
            QMessageBox.information(self, "Загрузка книг", "Дождитесь завершения чтения списка книг перед закрытием программы")
            event.ignore()
            return
        account_timer = getattr(self, "_account_projects_timer", None)
        if account_timer is not None:
            account_timer.stop()
        # Не закрывает ProjectStore под background DELETE; пользователь может закрыть окно сразу после завершения операции.
        if self._bulk_rulate_project_ids:
            worker = self._rulate_sync_worker
            if worker is not None and worker.isRunning():
                worker.stop()
                if not worker.wait(8_000):
                    QMessageBox.information(
                        self, "Массовый сбор Rulate",
                        "Сбор ещё завершается. Повторите закрытие после освобождения браузера.",
                    )
                    event.ignore()
                    return
        if self._project_delete_thread is not None:
            QMessageBox.information(self, "Удаление проектов", "Дождитесь завершения удаления проектов перед закрытием программы")
            event.ignore()
            return
        if hasattr(self, "_db_backup_timer"):
            self._db_backup_timer.stop()
        if hasattr(self, "_source_monitor_timer"):
            self._source_monitor_timer.stop()
        if hasattr(self, "_performance_flush_timer"):
            self._performance_flush_timer.stop()
        if hasattr(self, "_performance_sample_timer"):
            self._performance_sample_timer.stop()
        self._performance_closing = True
        self._set_full_sync_activity(False)
        if self._auto_running and self._auto_run_id:
            plan = self._auto_current_plan() or {}
            self._auto_log(
                "Приложение закрыто во время авторежима; запуск сохранён для продолжения",
                level="warning",
                project_id=int(plan.get("project_id") or 0),
                stage=str(plan.get("stage") or "paused"),
            )
            self._project_store.update_automation_run(
                self._auto_run_id,
                status="paused",
                current_project_id=int(plan.get("project_id") or 0),
                current_stage=str(plan.get("stage") or "paused"),
                plan=self._auto_plan,
                last_error="Приложение закрыто во время авторежима",
            )
            self._auto_running = False
        try:
            self._stop_source_monitor()
        except Exception:
            pass
        try:
            self._shutdown_source_controller()
        except Exception:
            pass
        # Массовый Source TOC использует отдельный QThread и раньше вообще не входил
        # в shutdown path. Если Chrome закрывали вручную, этот thread мог пережить окно
        # приложения и оставить старый python/playwright процесс висеть после перезапуска.
        if self._source_toc_batch_worker is not None:
            try:
                self._source_toc_batch_worker.stop()
            except Exception:
                pass
        batch_thread = self._source_toc_batch_thread
        if batch_thread is not None and batch_thread.isRunning():
            if not batch_thread.wait(8_000):
                batch_thread.requestInterruption()
                batch_thread.quit()
                if not batch_thread.wait(1_500):
                    batch_thread.terminate()
                    batch_thread.wait(2_000)
        if self._account_login_worker is not None:
            self._stop_manual_chrome_worker(self._account_login_worker)
        profile_browser_workers = list(self._profile_browser_workers.values())
        for worker in profile_browser_workers:
            self._stop_manual_chrome_worker(worker)
        self._profile_browser_workers.clear()
        if self._rulate_sync_worker is not None:
            self._rulate_sync_worker.stop()
            self._rulate_sync_worker.wait(5000)
        if self._account_sync_worker is not None:
            self._account_sync_worker.stop()
            self._account_sync_worker.wait(5000)
        if self._source_discovery_worker is not None:
            self._source_discovery_worker.stop()
            self._source_discovery_worker.wait(5000)
        self._shutdown_publisher_controller()
        self._chapter_ads_controller.shutdown()
        self._chapter_maintenance_controller.shutdown()
        if self._translation_controller is not None:
            self._translation_controller.shutdown()
        if self._ai_studio_translation_controller is not None:
            self._ai_studio_translation_controller.shutdown()
        if self._gemini_runtime is not None:
            self._gemini_runtime.shutdown()
        if self._statistics_window is not None:
            self._statistics_window.close()
        if self._bookmark_statistics_window is not None:
            self._bookmark_statistics_window.close()
        if self._ad_effectiveness_window is not None:
            self._ad_effectiveness_window.close()
        from full_cycle_app.rulate.bookmark_monitor import unregister_bookmark_store
        unregister_bookmark_store(self._project_store)
        if erolate_tab is not None:
            erolate_tab.shutdown()
        if network_tab is not None:
            network_tab.shutdown()
        self._project_store.close()
        self._diagnostics.close()
        try:
            performance_profiler.close()
        except Exception:
            pass
        QMainWindow.closeEvent(self, event)
