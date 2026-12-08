from __future__ import annotations

import sqlite3
from PyQt6.QtWidgets import QDialog, QMessageBox
from full_cycle_app.accounts.ui.books import AccountBooksImportDialog
from full_cycle_app.accounts.ui.rulate import AddRulateAccountDialog
from full_cycle_app.common.performance import profiled_operation

class AccountsMainWindowActions:
    @profiled_operation("ui", "reload_accounts")
    def _reload_accounts(self) -> None:
        # Перечитывает account containers и сохраняет selected account вместе с legacy orphan group.
        accounts = self._project_store.list_accounts()
        self.accounts_widget.set_accounts(
            accounts,
            orphan_project_count=self._project_store.count_unassigned_projects(),
        )
        stats_window = self._statistics_window
        if stats_window is not None and stats_window.isVisible():
            stats_window.refresh_accounts(self.accounts_widget.selected_account_id())
        ad_effect_window = self._ad_effectiveness_window
        if ad_effect_window is not None and ad_effect_window.isVisible():
            ad_effect_window.refresh_accounts(self.accounts_widget.selected_account_id())

    def _add_rulate_account(self) -> None:
        # Добавляет Rulate-аккаунт по публичному профилю и сразу запускает existing Chrome-login flow.
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Аккаунты", "Сначала завершите текущую авторизацию")
            return
        dialog = AddRulateAccountDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            data = dialog.get_data()
            account_id = self._project_store.add_account(
                login=str(data.get("login") or ""),
                site_user_id=int(data.get("site_user_id") or 0),
                account_url=str(data.get("account_url") or ""),
                user_agent=str(data.get("user_agent") or ""),
            )
        except (ValueError, sqlite3.IntegrityError, OSError) as exc:
            QMessageBox.warning(self, "Аккаунты", str(exc))
            return
        self._reload_accounts()
        self.accounts_widget.select_account(account_id)
        self._reload_projects()
        self._append_log(f"[ACCOUNT] added | id={account_id} | login={data.get('login')} | site_user_id={data.get('site_user_id')}")
        self._authorize_rulate_account(account_id)

    def _import_rulate_account_books(self, account_id: int) -> None:
        # Портирует existing account-books flow: /users/<id>/stat -> все книги -> массовое создание недостающих проектов.
        aid = int(account_id or 0)
        account = self._project_store.get_account(aid)
        if not account:
            QMessageBox.warning(self, "Книги аккаунта", "Rulate-аккаунт не найден")
            return
        if self._account_login_worker is not None and self._account_login_worker.isRunning():
            QMessageBox.information(self, "Книги аккаунта", "Сначала завершите авторизацию аккаунта")
            return
        dialog = AccountBooksImportDialog(project_store=self._project_store, account=account, parent=self)
        result = dialog.exec()
        archive_result = dict(dialog.catalog_archive_result or {})
        if result != QDialog.DialogCode.Accepted:
            # The scan may already have archived missing projects even when the
            # user closes the dialog without importing any new projects.
            if int(archive_result.get("archived") or 0) > 0:
                self._append_log(
                    f"[BOOKS_ARCHIVE] account={aid} | archived={int(archive_result['archived'])}"
                )
            self._reload_accounts()
            self.accounts_widget.select_account(aid)
            self._reload_projects()
            return
        imported = dict(dialog.import_result or {})
        created = int(imported.get("created") or 0)
        archived = int(archive_result.get("archived") or 0)
        reason = str(archive_result.get("skipped_reason") or "")
        self._append_log(
            f"[BOOKS_IMPORT] account={aid} | created={created} | archived={archived} | "
            f"skipped={int(imported.get('skipped') or 0)} | conflicts={len(imported.get('conflicts') or [])}"
            + (f" | autoarchive skipped: {reason}" if reason else "")
        )
        for row in archive_result.get("archived_books") or []:
            self._append_log(
                f"[BOOKS_ARCHIVE] account={aid} | book={int(row['rulate_book_id'])} | "
                f"{str(row['title'] or '')}"
            )
        if created <= 0 and archived <= 0:
            return
        self._reload_accounts()
        self.accounts_widget.select_account(aid)
        self._reload_projects()
        self.status.setText(f"Добавлено проектов: {created}; архивировано отсутствующих: {archived}")

