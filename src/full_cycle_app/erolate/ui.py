"""Erolate top-level tab: reuse registered Rulate accounts and Chrome profiles.

The tab is lazy-created from MainWindowShell; opening Full Cycle App must not
synchronously scan books or open browser profiles.
"""
from __future__ import annotations

from pathlib import Path
import time
import sqlite3

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)

from full_cycle_app.erolate.browser import ErolateBooksWorker, ErolateAdWorker, ErolateVerifyWorker
from full_cycle_app.erolate.core import (
    build_migration_notice, confident_matches, notice_hash, normalized_title,
    parse_erolate_account_url,
)
from full_cycle_app.erolate.repository import ErolateStore
from full_cycle_app.erolate.tasks import prepare_erolate_ad_tasks


class AddExistingAccountDialog(QDialog):
    """Pick an account that already exists in the FIRST Rulate tab.

    The Erolate statistics URL identifies a different site's user and is NOT a
    new login, password or separate Chrome profile.
    """
    def __init__(self, accounts: list[dict], parent=None, *, selected_account_id: int = 0):
        super().__init__(parent)
        self.setWindowTitle("Подключить существующий Rulate-аккаунт к Erolate")
        self.resize(620, 190)
        layout = QFormLayout(self)
        self.accounts_combo = QComboBox(self)
        for account in accounts:
            self.accounts_combo.addItem(
                f"{account['login']} ({int(account.get('project_count') or 0)} книг)",
                int(account['id']),
            )
        index = self.accounts_combo.findData(int(selected_account_id))
        if index >= 0:
            self.accounts_combo.setCurrentIndex(index)
        layout.addRow("Аккаунт из вкладки Rulate:", self.accounts_combo)
        self.stat_url = QLineEdit(self)
        self.stat_url.setText("https://erolate.org/users/559/stat")
        self.stat_url.setPlaceholderText("https://erolate.org/users/<id>/stat")
        layout.addRow("Статистика книг Erolate:", self.stat_url)
        help_text = QLabel(
            "Используется существующий Chrome-профиль выбранного Rulate-аккаунта. "
            "Новая регистрация и повторная авторизация не выполняются. "
            "ID пользователя Erolate может отличаться от ID на Rulate.", self
        )
        help_text.setWordWrap(True)
        layout.addRow("", help_text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.accepted.connect(self._accept_valid)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _accept_valid(self):
        try:
            self.get_selection()
        except ValueError as exc:
            QMessageBox.warning(self, "Erolate", str(exc))
            return
        self.accept()

    def get_selection(self) -> tuple[int, int]:
        account_id = int(self.accounts_combo.currentData() or 0)
        if account_id <= 0:
            raise ValueError("Сначала добавьте аккаунт на вкладке «Аккаунты + проекты»")
        user_id = parse_erolate_account_url(self.stat_url.text().strip())
        return account_id, user_id


class ErolateTab(QWidget):
    """Parallel rows: one Rulate book on left, its Erolate match on right."""
    def __init__(self, project_store, parent=None):
        super().__init__(parent)
        self.projects = project_store
        # This small ledger is isolated from the busy projects.sqlite3 writer.
        # A one-time read-only import preserves previous matches and ad statuses.
        self.ledger = ErolateStore(
            project_store.db_path.with_name('erolate.sqlite3'),
            legacy_path=project_store.db_path,
        )
        self._catalog_worker = None
        self._advert_worker = None
        self._verify_worker = None
        self._current_link = None
        self._rows = []
        self._last_warning = ""
        self._syncing_selection = False
        self._last_ad_refresh = 0.0
        self._ledger_error_reported = False
        self._build_ui()
        self.refresh_links()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(QLabel("Аккаунты Rulate (общие Chrome-профили):"))
        self.account_box = QComboBox(self)
        self.account_box.setMinimumWidth(260)
        self.account_box.currentIndexChanged.connect(self.refresh_books)
        header.addWidget(self.account_box, 1)
        self.add_button = QPushButton("+", self)
        self.add_button.setToolTip("Выбрать существующий аккаунт из первой вкладки Rulate")
        self.add_button.clicked.connect(self.add_existing_account)
        header.addWidget(self.add_button)
        self.fetch_button = QPushButton("Собрать книги Erolate", self)
        self.fetch_button.clicked.connect(self.fetch_erolate_books)
        header.addWidget(self.fetch_button)
        self.auto_button = QPushButton("Автосопоставить", self)
        self.auto_button.clicked.connect(self.auto_match)
        header.addWidget(self.auto_button)
        root.addLayout(header)

        self.hint = QLabel(
            "Слева книги старого Rulate, справа их соответствия на Erolate. "
            "В рекламный пул попадают только подтверждённые пары. "
            "Ссылка: https://erolate.org/book/ID/?ref=326"
        )
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        self.stats = QLabel("Выберите аккаунт через «+»")
        root.addWidget(self.stats)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.left = QTableWidget(0, 3, self)
        self.left.setHorizontalHeaderLabels(["ID", "Книга Rulate", "Реклама"])
        self.right = QTableWidget(0, 3, self)
        self.right.setHorizontalHeaderLabels(["Книга Erolate", "Ссылка (ref=326)", "Пара"])
        for table in (self.left, self.right):
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setAlternatingRowColors(True)
            table.verticalHeader().hide()
            table.setSortingEnabled(False)  # Always keep both sides aligned.
            table.horizontalHeader().setStretchLastSection(False)
        for t, stretch_col in ((self.left, 1), (self.right, 0)):
            t.horizontalHeader().setSectionResizeMode(stretch_col, QHeaderView.ResizeMode.Stretch)
        self.left.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.left.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.right.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.right.setColumnWidth(1, 210)
        self.right.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        # The two selections remain independent: pick a Rulate book on the left
        # and any Erolate book on the right, then press Match. Scroll positions
        # stay aligned so confirmed pairs appear in the same row.
        self.right.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.right.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.right.customContextMenuRequested.connect(self._erolate_context_menu)
        self.left.verticalScrollBar().valueChanged.connect(self.right.verticalScrollBar().setValue)
        self.right.verticalScrollBar().valueChanged.connect(self.left.verticalScrollBar().setValue)
        self.splitter.addWidget(self.left)
        self.splitter.addWidget(self.right)
        self.splitter.setSizes([520, 520])
        root.addWidget(self.splitter, 1)

        tools = QHBoxLayout()
        self.manual_button = QPushButton("Сопоставить выбранную…", self)
        self.manual_button.clicked.connect(self.manual_match)
        tools.addWidget(self.manual_button)
        self.drop_button = QPushButton("Снять сопоставление", self)
        self.drop_button.clicked.connect(self.drop_match)
        tools.addWidget(self.drop_button)
        self.restore_button = QPushButton("Исключённые…", self)
        self.restore_button.setToolTip("Восстановить книги Erolate, скрытые через ПКМ")
        self.restore_button.clicked.connect(self.restore_excluded_book)
        tools.addWidget(self.restore_button)
        tools.addStretch(1)
        tools.addWidget(QLabel("Размещение:"))
        self.chapter_mode = QComboBox(self)
        self.chapter_mode.addItem("В последнюю бесплатную главу", "last_free")
        self.chapter_mode.addItem("В первую бесплатную главу", "first_free")
        self.chapter_mode.addItem("В последнюю доступную главу", "last_all")
        self.chapter_mode.addItem("В первую доступную главу", "first_all")
        self.chapter_mode.addItem("Во все главы", "all_chapters")
        self.chapter_mode.setToolTip(
            "Во все главы: все существующие главы в TOC, в том числе платные и отложенные. "
            "Параметры доступа не меняются."
        )
        tools.addWidget(self.chapter_mode)
        tools.addWidget(QLabel("Пауза, с:"))
        self.pause_spin = QDoubleSpinBox(self)
        self.pause_spin.setRange(0.5, 120.0)
        self.pause_spin.setSingleStep(0.5)
        self.pause_spin.setValue(5.0)
        self.pause_spin.setDecimals(1)
        tools.addWidget(self.pause_spin)
        root.addLayout(tools)

        publish = QHBoxLayout()
        self.plan_button = QPushButton("Предпросмотр рекламы и размещение…", self)
        self.plan_button.setToolTip("Сначала покажет все затрагиваемые главы и ссылки; без подтверждения ничего не меняет")
        self.plan_button.clicked.connect(self.preview_and_publish)
        publish.addWidget(self.plan_button)
        self.verify_button = QPushButton("Проверить рекламу", self)
        self.verify_button.setToolTip("Сверить с Rulate статус рекламы выбранных книг, без изменений на сайте")
        self.verify_button.clicked.connect(self.verify_advertising)
        publish.addWidget(self.verify_button)
        self.stop_button = QPushButton("Стоп", self)
        self.stop_button.clicked.connect(self.stop_worker)
        self.stop_button.setEnabled(False)
        publish.addWidget(self.stop_button)
        self.reload_button = QPushButton("Обновить список", self)
        self.reload_button.clicked.connect(self.refresh_books)
        publish.addWidget(self.reload_button)
        root.addLayout(publish)
        self.status = QLabel("Готово")
        root.addWidget(self.status)
        self.log = QTextEdit(self)
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1500)
        self.log.setMaximumHeight(105)
        root.addWidget(self.log)
        self._set_actions()

    def _mirror_selection(self, source, target):
        if self._syncing_selection:
            return
        self._syncing_selection = True
        try:
            indices = {i.row() for i in source.selectionModel().selectedRows()}
            from PyQt6.QtCore import QItemSelection, QItemSelectionModel
            selection = QItemSelection()
            for row in sorted(indices):
                selection.select(target.model().index(row, 0), target.model().index(row, target.columnCount() - 1))
            target.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        finally:
            self._syncing_selection = False

    def _log(self, message: str):
        from datetime import datetime
        self.log.append(f"[{datetime.now():%H:%M:%S}] {message}")
        self.status.setText(str(message))

    def _busy(self) -> bool:
        return bool((self._catalog_worker and self._catalog_worker.isRunning()) or
                    (self._advert_worker and self._advert_worker.isRunning()) or
                    (self._verify_worker and self._verify_worker.isRunning()))

    def _set_actions(self):
        busy = self._busy()
        link = self._current_link is not None
        for btn in (self.add_button, self.fetch_button, self.auto_button, self.manual_button,
                    self.drop_button, self.restore_button, self.plan_button, self.verify_button, self.reload_button):
            btn.setEnabled(link and not busy if btn is not self.add_button else not busy)
        self.account_box.setEnabled(not busy)
        self.stop_button.setEnabled(bool((self._advert_worker and self._advert_worker.isRunning()) or
                                         (self._verify_worker and self._verify_worker.isRunning())))

    def refresh_links(self, prefer_id: int = 0):
        selected = int(prefer_id or self.account_box.currentData() or 0)
        accounts = {int(a["id"]): a for a in self.projects.list_accounts()}
        links = [l for l in self.ledger.list_links() if int(l["rulate_account_id"]) in accounts]
        self.account_box.blockSignals(True)
        self.account_box.clear()
        for link in links:
            account = accounts[int(link["rulate_account_id"])]
            self.account_box.addItem(
                f"{account['login']} → Erolate #{link['erolate_user_id']}", int(link["id"])
            )
        if self.account_box.count():
            idx = self.account_box.findData(selected)
            self.account_box.setCurrentIndex(max(0, idx))
        self.account_box.blockSignals(False)
        self.refresh_books()

    def add_existing_account(self):
        if self._busy():
            return
        accounts = self.projects.list_accounts()
        if not accounts:
            QMessageBox.information(self, "Erolate", "Сначала добавьте аккаунт на вкладке Rulate")
            return
        selected = 0
        main_window = self.window()
        if hasattr(main_window, "accounts_widget"):
            selected = int(main_window.accounts_widget.selected_account_id() or 0)
        dialog = AddExistingAccountDialog(accounts, self, selected_account_id=selected)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            account_id, user_id = dialog.get_selection()
            if not self.projects.get_account(account_id):
                raise ValueError("Аккаунт больше не существует на вкладке Rulate")
            link_id = self.ledger.add_link(rulate_account_id=account_id, erolate_user_id=user_id)
            self.refresh_links(prefer_id=link_id)
            self._log("Подключён существующий Rulate-аккаунт. Chrome-профиль и авторизация не менялись")
            # The left side is already filled from the local Rulate account list;
            # start Erolate book retrieval immediately for an instant pairing view.
            if not self.ledger.list_books(link_id):
                self.fetch_erolate_books()
            else:
                self._auto_match_exact(link_id)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Erolate", str(exc))

    def _get_account(self):
        link_id = int(self.account_box.currentData() or 0)
        link = self.ledger.get_link(link_id)
        if not link:
            return None, None
        account = self.projects.get_account(int(link["rulate_account_id"]))
        return link, account

    def refresh_books(self):
        self._current_link, account = self._get_account()
        if not self._current_link or not account:
            self.left.setRowCount(0)
            self.right.setRowCount(0)
            self._rows = []
            self.stats.setText("Аккаунт не выбран. Нажмите «+»")
            self._set_actions()
            return
        link_id = int(self._current_link["id"])
        projects = sorted(self.projects.list_projects(account_id=int(account["id"])),
                          key=lambda p: (str(p.get("title_ru") or "").casefold(), int(p["id"])))
        matches = {int(m["project_id"]): m for m in self.ledger.list_matches(link_id, active_only=True)}
        ad_states = self.ledger.get_ad_states(link_id)
        matched_pool = [
            {"book_id": int(m["book_id"]), "title": m["title"],
             "cover_url": str(next((p.get("cover_url") for p in projects
                                   if int(p["id"]) == int(m["project_id"])), "") or "")}
            for m in matches.values()
        ]
        self._rows = projects
        self.left.setRowCount(len(projects))
        self.right.setRowCount(len(projects))
        for idx, project in enumerate(projects):
            pid = int(project["id"])
            match = matches.get(pid)
            records = ad_states.get(pid, [])
            if not match:
                state = "Нет пары"
            elif records and records[0]["status"] == "review":
                state = "Проверить"
            elif records and records[0]["status"] == "failed":
                state = "Ошибка"
            elif records and any(str(item["status"]) == "done" and
                                 int(item["erolate_book_id"]) == int(match["book_id"])
                                 for item in records):
                done_count = sum(1 for item in records if item["status"] == "done")
                state = f"Размещено: {done_count}"
            else:
                state = "Не размещена"
            left_values = [str(pid), str(project.get("title_ru") or ""), state]
            right_values = [str(match["title"]) if match else "—",
                            str(match["url"]) if match else "—",
                            ("Подтверждено" if match and int(match["active"]) else "Неактивна" if match else "Нет пары")]
            for table, values in ((self.left, left_values), (self.right, right_values)):
                for col, val in enumerate(values):
                    item = QTableWidgetItem(val)
                    item.setToolTip(val)
                    if col == 0 and table is self.left:
                        item.setData(Qt.ItemDataRole.UserRole, pid)
                    if col == 0 and table is self.right and match:
                        item.setData(Qt.ItemDataRole.UserRole, int(match["book_id"]))
                    table.setItem(idx, col, item)
            color = ("#e1f3e7" if state.startswith("Размещено") else
                     "#ffe5c7" if state in {"Проверить", "Обновить"} else
                     "#ffe2e2" if state == "Ошибка" else
                     "#f5f5f5" if not match else "#e9f1ff")
            for table in (self.left, self.right):
                for col in range(table.columnCount()):
                    table.item(idx, col).setBackground(QColor(color))
        catalog = self.ledger.list_books(link_id)
        used_ids = {int(m["book_id"]) for m in matches.values()}
        unpaired = [b for b in catalog if int(b["book_id"]) not in used_ids]
        # Show *all* Erolate books, including unmatched titles, not only matched
        # rows. Append unmatched books after the aligned comparison section.
        total_rows = len(projects) + len(unpaired)
        if total_rows > len(projects):
            self.left.setRowCount(total_rows)
            self.right.setRowCount(total_rows)
        for offset, book in enumerate(unpaired):
            idx = len(projects) + offset
            for col, value in enumerate((book["title"], book["url"], "Нет пары")):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(book["book_id"]))
                self.right.setItem(idx, col, item)
        self.stats.setText(
            f"Rulate: {len(projects)} книг · Erolate: {len(catalog)} книг · "
            f"сопоставлено: {len(matches)} · без пары на Erolate: {len(unpaired)} · "
            "зелёный — размещена, оранжевый — проверить/обновить"
        )
        self._set_actions()

    def _erolate_context_menu(self, position):
        if self._busy() or not self._current_link:
            return
        row = self.right.indexAt(position).row()
        if row < 0:
            return
        item = self.right.item(row, 0)
        book_id = int(item.data(Qt.ItemDataRole.UserRole) or 0) if item else 0
        if book_id <= 0:
            return
        menu = QMenu(self)
        hide_action = menu.addAction("Убрать книгу Erolate из списка (локально)")
        selected = menu.exec(self.right.viewport().mapToGlobal(position))
        if selected != hide_action:
            return
        title = item.text()
        if QMessageBox.question(
            self, "Исключить книгу",
            f"Скрыть «{title}» (Erolate #{book_id}) из каталога и рекламного пула?\n"
            "На самом Erolate книга не удаляется. Можно восстановить позже.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.ledger.set_book_excluded(int(self._current_link["id"]), book_id, True)
        self.refresh_books()
        self._log(f"Erolate #{book_id} исключена из локального списка и рекламного пула")

    def restore_excluded_book(self):
        if self._busy() or not self._current_link:
            return
        link_id = int(self._current_link["id"])
        excluded = [book for book in self.ledger.list_books(link_id, active_only=False, include_excluded=True)
                    if int(book.get("excluded") or 0)]
        if not excluded:
            QMessageBox.information(self, "Erolate", "Исключённых книг нет")
            return
        options = [f"{book['title']} [Erolate #{book['book_id']}]" for book in excluded]
        choice, ok = QInputDialog.getItem(self, "Восстановить книгу", "Исключённые книги:", options, 0, False)
        if not ok:
            return
        selected = excluded[options.index(choice)]
        self.ledger.set_book_excluded(link_id, int(selected["book_id"]), False)
        self.refresh_books()
        self._log(f"Erolate #{selected['book_id']} возвращена в каталог")

    def _selected_project_ids(self) -> list[int]:
        selected = sorted({index.row() for index in self.left.selectionModel().selectedRows()})
        return [int(self._rows[row]["id"]) for row in selected if 0 <= row < len(self._rows)]

    def _one_selected_project(self) -> int:
        ids = self._selected_project_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "Erolate", "Выберите одну книгу Rulate в левой таблице")
            return 0
        return ids[0]

    def fetch_erolate_books(self):
        if self._busy():
            return
        link, account = self._get_account()
        if not link or not account:
            return
        worker = ErolateBooksWorker(rulate_account=account, erolate_user_id=int(link["erolate_user_id"]), parent=self)
        self._catalog_worker = worker
        link_id = int(link["id"])
        worker.completed.connect(lambda rows: self._catalog_done(link_id, rows))
        worker.failed.connect(lambda err: self._log("Не удалось прочитать Erolate: " + err))
        worker.log.connect(self._log)
        worker.finished.connect(self._worker_finished)
        worker.start()
        self._set_actions()

    def _catalog_done(self, link_id, rows):
        if self.ledger.get_link(link_id) is None:
            return
        try:
            count = self.ledger.sync_books(link_id, rows)
            self._log(f"Получено {count} книг Erolate; ранее подтверждённые пары сохранены")
            self._auto_match_exact(link_id)
            self.refresh_books()
        except (ValueError, OSError) as exc:
            self._log(str(exc))

    def _auto_match_exact(self, link_id: int) -> int:
        """Persist only UNIQUE exact normalized-title pairs without a modal prompt.

        Fuzzy title guesses remain manually approved via the explicit Auto button.
        """
        link = self.ledger.get_link(link_id)
        if not link:
            return 0
        account_id = int(link["rulate_account_id"])
        projects = self.projects.list_projects(account_id=account_id)
        existing = self.ledger.list_matches(link_id)
        paired = {int(row["project_id"]) for row in existing}
        used = {int(row["book_id"]) for row in existing}
        unmatched = [p for p in projects if int(p["id"]) not in paired]
        books = [b for b in self.ledger.list_books(link_id) if int(b["book_id"]) not in used]
        # Check global uniqueness before auto-accepting normalized exact matches.
        by_title = {}
        old_by_title = {}
        for p in unmatched:
            old_by_title.setdefault(normalized_title(p.get("title_ru") or ""), []).append(p)
        for b in books:
            by_title.setdefault(normalized_title(b["title"]), []).append(b)
        pairs = []
        for title, left in old_by_title.items():
            right = by_title.get(title, [])
            if len(title) >= 4 and len(left) == 1 and len(right) == 1:
                pairs.append((int(left[0]["id"]), int(right[0]["book_id"])))
        for project_id, book_id in pairs:
            self.ledger.set_match(link_id, project_id, book_id, origin="auto_exact")
        if pairs:
            self._log(f"Автоматически сопоставлено {len(pairs)} книг по уникальным точным названиям")
        return len(pairs)

    def auto_match(self):
        link, account = self._get_account()
        if not link or not account or self._busy():
            return
        link_id = int(link["id"])
        books = self.ledger.list_books(link_id)
        if not books:
            QMessageBox.information(self, "Erolate", "Сначала нажмите «Собрать книги Erolate»")
            return
        existing = self.ledger.list_matches(link_id)
        occupied = {int(m["book_id"]) for m in existing}
        paired = {int(m["project_id"]) for m in existing}
        candidates = confident_matches(
            [p for p in self.projects.list_projects(account_id=int(account["id"])) if int(p["id"]) not in paired],
            books, used_remote_ids=occupied,
        )
        if not candidates:
            self._log("Новых однозначных совпадений не найдено")
            return
        result = QMessageBox.question(
            self, "Автосопоставление", f"Найдено {len(candidates)} уверенных совпадений. Сохранить пары?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if result != QMessageBox.StandardButton.Yes:
            return
        for pair in candidates:
            self.ledger.set_match(link_id, pair["project_id"], pair["erolate_book_id"], origin="auto")
        self.refresh_books()
        self._log(f"Сохранено {len(candidates)} совпадений")

    def manual_match(self):
        pid = self._one_selected_project()
        if pid <= 0 or not self._current_link:
            return
        link_id = int(self._current_link["id"])
        books = self.ledger.list_books(link_id)
        matches = self.ledger.list_matches(link_id)
        busy_ids = {int(m["book_id"]) for m in matches if int(m["project_id"]) != pid}
        available = [b for b in books if int(b["book_id"]) not in busy_ids]
        if not available:
            QMessageBox.information(self, "Erolate", "Нет доступных книг Erolate; сначала соберите каталог")
            return
        # If the user selected a specific row in the right-hand Erolate list,
        # use that book directly. Otherwise offer the complete manual picker.
        selected_remote = self.right.item(self.right.currentRow(), 0)
        target_id = int(selected_remote.data(Qt.ItemDataRole.UserRole) or 0) if selected_remote else 0
        if target_id and target_id not in busy_ids:
            target = next((b for b in available if int(b["book_id"]) == target_id), None)
        else:
            target = None
        if target is None:
            values = [f"{b['title']} [Erolate #{b['book_id']}]" for b in available]
            choice, ok = QInputDialog.getItem(self, "Сопоставление", "Книга на Erolate:", values, 0, False)
            if not ok:
                return
            target = available[values.index(choice)]
        project_title = next((str(p.get("title_ru") or "") for p in self._rows
                              if int(p["id"]) == pid), str(pid))
        reply = QMessageBox.question(
            self, "Подтвердить пару",
            f"Rulate: {project_title} (#{pid})\n"
            f"Erolate: {target['title']} (#{target['book_id']})\n\n"
            "Сохранить соответствие для рекламы?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.ledger.set_match(link_id, pid, int(target["book_id"]), origin="manual")
            self.refresh_books()
            self._log(f"Подтверждена пара для Rulate #{pid}: Erolate #{target['book_id']}")
        except ValueError as exc:
            QMessageBox.warning(self, "Сопоставление", str(exc))

    def drop_match(self):
        pid = self._one_selected_project()
        if pid <= 0 or not self._current_link:
            return
        self.ledger.drop_match(int(self._current_link["id"]), pid)
        self.refresh_books()
        self._log(f"Сопоставление для книги #{pid} снято; рекламные данные сохранены для сверки")

    def preview_and_publish(self):
        if self._busy() or not self._current_link:
            return
        link, account = self._get_account()
        if not account:
            return
        selected = self._selected_project_ids()
        try:
            result = prepare_erolate_ad_tasks(
                self.projects, self.ledger, int(link["id"]), mode=str(self.chapter_mode.currentData()),
                project_ids=set(selected) if selected else None,
            )
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Erolate", str(exc))
            return
        tasks = result["tasks"]
        if not tasks:
            skipped = "\n".join(str(x["reason"]) for x in result["skipped"][:8])
            QMessageBox.information(self, "Erolate", "Нет новых безопасных задач.\n" + skipped)
            return
        preview = "\n".join(
            f"{i+1}. {t['project_title']} — {t['chapter_title']} → Erolate #{t['erolate_book_id']}"
            for i, t in enumerate(tasks[:20])
        )
        if len(tasks) > 20:
            preview += f"\n… и ещё {len(tasks) - 20} глав"
        reply = QMessageBox.question(
            self, "Подтверждение размещения на Rulate",
            f"Отправить Erolate-уведомления в {len(tasks)} глав Rulate "
            f"({len({int(t['project_id']) for t in tasks})} книг)?\n"
            f"В каждой главе до 4 карточек из {result['pool_size']} сопоставленных книг.\n"
            "Режим «Во все главы» включает платные и отложенные главы; их доступ не меняется.\n\n"
            f"{preview}\n\n"
            "Изменения будут внесены на сайт. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._ledger_error_reported = False
        worker = ErolateAdWorker(
            rulate_account=account, tasks=tasks,
            pause_seconds=float(self.pause_spin.value()), parent=self,
        )
        self._advert_worker = worker
        worker.log.connect(self._log)
        worker.item_done.connect(self._ad_done)
        worker.item_review.connect(self._ad_review)
        worker.failed.connect(lambda err: self._log("Ошибка размещения: " + err))
        worker.completed.connect(self._ad_completed)
        worker.finished.connect(self._worker_finished)
        worker.start()
        self._log(f"Начато размещение {len(tasks)} уведомлений")
        self._set_actions()

    def _refresh_ad_status_throttled(self):
        # All-chapters mode may contain thousands of fragments.  Rebuilding the
        # entire Rulate/Erolate view per worker signal blocks the GUI thread.
        current = time.monotonic()
        if current - self._last_ad_refresh >= 1.5:
            self._last_ad_refresh = current
            self.refresh_books()

    def _record_ad_status(self, task, *, status: str, action: str = "", error: str = "",
                          advertised_book_ids=None) -> bool:
        """A database lock must never escape a GUI signal and crash the app."""
        try:
            self.ledger.mark_ad(
                link_id=task["link_id"], project_id=task["project_id"],
                rulate_chapter_id=task["chapter_id"],
                erolate_book_id=task["erolate_book_id"],
                html_hash=task["html_hash"], status=status,
                action=action, error=error, advertised_book_ids=advertised_book_ids,
            )
            return True
        except sqlite3.Error as exc:
            self._log(
                f"ОШИБКА сохранения Erolate-статуса: книга #{task['project_id']}, "
                f"глава #{task['chapter_id']}, статус {status}: {exc}. "
                "Не повторяйте отправку без проверки главы на Rulate."
            )
            self.stop_worker()
            if not self._ledger_error_reported:
                self._ledger_error_reported = True
                QMessageBox.warning(
                    self, "Ошибка сохранения статуса Erolate",
                    f"Результат главы #{task['chapter_id']} не удалось записать в SQLite: {exc}\n"
                    "Автоматизация остановлена. Сначала проверьте рекламу на Rulate; "
                    "не повторяйте размещение вслепую.",
                )
            return False

    def _ad_done(self, task):
        if self._record_ad_status(
            task, status="done", action=task["action"],
            advertised_book_ids=task.get("advertised_book_ids"),
        ):
            self._log(f"Подтверждено: {task['project_title']}")
            self._refresh_ad_status_throttled()

    def _ad_review(self, task):
        if self._record_ad_status(
            task, status="review", error=task["error"],
            advertised_book_ids=task.get("advertised_book_ids"),
        ):
            self._log(f"Требует проверки: {task['project_title']} — {task['error']}")
            self._refresh_ad_status_throttled()

    def verify_advertising(self):
        if self._busy() or not self._current_link:
            return
        link, account = self._get_account()
        if not link or not account:
            return
        link_id = int(link["id"])
        selected = set(self._selected_project_ids())
        states = self.ledger.get_ad_states(link_id)
        matches = {int(m["project_id"]): m for m in self.ledger.list_matches(link_id)}
        tasks = []
        for pid, entries in states.items():
            if selected and pid not in selected:
                continue
            match = matches.get(pid)
            if not match:
                continue
            targets = {int(ch["rulate_chapter_id"]): ch for ch in
                       self.projects.list_project_ad_chapter_targets(pid, mode="all")}
            for row in entries:
                chapter = targets.get(int(row["rulate_chapter_id"]))
                if not chapter:
                    continue
                url = str(chapter.get("chapter_url") or "")
                if not url.startswith("https://tl.rulate.ru/book/"):
                    continue
                tasks.append({
                    "link_id": link_id, "project_id": pid,
                    "project_title": next((str(p.get("title_ru") or "") for p in self._rows
                                           if int(p["id"]) == pid), str(pid)),
                    "chapter_id": int(row["rulate_chapter_id"]),
                    "chapter_url": url, "erolate_book_id": int(match["book_id"]),
                    "html_hash": str(row["html_hash"]),
                    "advertised_book_ids": row.get("advertised_book_ids") or [int(match["book_id"])],
                })
        if not tasks:
            QMessageBox.information(self, "Erolate", "Нет записанных попыток для сверки")
            return
        self._ledger_error_reported = False
        worker = ErolateVerifyWorker(rulate_account=account, tasks=tasks, parent=self)
        self._verify_worker = worker
        worker.log.connect(self._log)
        worker.item_present.connect(self._verified_present)
        worker.item_missing.connect(self._verified_missing)
        worker.item_review.connect(self._ad_review)
        worker.failed.connect(lambda err: self._log("Ошибка сверки: " + err))
        worker.completed.connect(lambda: self._log("Проверка рекламных ссылок завершена"))
        worker.finished.connect(self._worker_finished)
        worker.start()
        self._set_actions()

    def _verified_present(self, task):
        if self._record_ad_status(task, status="done", action="verified"):
            self.refresh_books()

    def _verified_missing(self, task):
        if self._record_ad_status(
            task, status="failed", action="remote_absent",
            error="Уведомление не найдено при чтении Rulate",
        ):
            self.refresh_books()

    def _ad_completed(self):
        self._log("Массовая операция завершилась; проверьте статусы")
        self.refresh_books()

    def stop_worker(self):
        if self._advert_worker and self._advert_worker.isRunning():
            self._advert_worker.stop()
            self._log("Запрошена остановка после текущего браузерного действия")
        if self._verify_worker and self._verify_worker.isRunning():
            self._verify_worker.stop()
            self._log("Проверка будет остановлена после текущей главы")

    def _worker_finished(self):
        self._set_actions()

    def can_close(self) -> bool:
        return not self._busy()

    def shutdown(self):
        if self._busy():
            return False
        self.ledger.close()
        return True
