"""Lazy top-level Rulate/Erolate directed related-books network manager."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from PyQt6.QtCore import Qt, QItemSelectionModel, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QPushButton, QTableWidget,
    QAbstractItemView,
    QTableWidgetItem, QHeaderView, QSpinBox, QDoubleSpinBox, QMessageBox,
    QTextEdit, QDialog, QDialogButtonBox, QPlainTextEdit, QSplitter, QInputDialog,
)

from full_cycle_app.erolate.repository import ErolateStore
from .core import (build_plan, build_selected_plan, canonical_books, book_url,
                   distances, select_run_operations)
from .repository import NetworkStore
from .browser import ConnectedScanWorker, ConnectedSyncWorker, ConnectedProbeWorker
from .selected_planner import essential_managed_edges
from .planning import PlanRequest, PlanResult, compute_plan


class _NetworkPlanWorker(QThread):
    """Never compute SCCs, shortest paths or read a group on the UI thread."""

    ready = pyqtSignal(object)
    failed = pyqtSignal(object, str)

    def __init__(self, store, request: PlanRequest, parent=None):
        super().__init__(parent)
        self.store = store
        self.request = request

    def run(self):
        try:
            self.ready.emit(compute_plan(self.store, self.request))
        except Exception as exc:
            self.failed.emit(self.request, str(exc))


class _NetworkFinalizeWorker(QThread):
    """Avoid a long series of BFS passes on the Qt event loop."""

    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, store, site, scope, ids, scan_id, observed, parent=None,
                 selected_ids=None):
        super().__init__(parent)
        self.store, self.site, self.scope = store, site, scope
        self.ids, self.scan_id = set(ids), str(scan_id)
        self.selected_ids = (set(selected_ids) if selected_ids is not None
                             else set(ids))
        self.observed = {int(s): set(ts) for s, ts in observed.items()}

    def run(self):
        try:
            from .core import distances
            graph = {bid: self.observed[bid] & self.ids for bid in self.ids}
            diameter, _, unreachable = distances(graph)
            if unreachable or diameter is None:
                raise ValueError('Сеть после записи не связна; статус не подтверждён')
            managed = self.store.all_managed(self.site, self.scope)
            required = essential_managed_edges(self.observed, managed)
            self.store.finish_group(self.site, self.scope, self.selected_ids,
                                    self.scan_id, required, active_book_ids=self.ids)
            self.ready.emit({'diameter': diameter, 'count': len(self.ids)})
        except Exception as exc:
            self.failed.emit(str(exc))


class ChangePreview(QDialog):
    def __init__(self, *, site: str, plan, books: list[dict], limit: int, verified: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Проверка сети связанных переводов — без изменений на сайте')
        self.resize(880, 620)
        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            f'{site.upper()} · {len(books)} книг · диаметр: {plan.diameter if plan.diameter is not None else "нет связи"} · '
            f'средний путь: {plan.mean_distance} · добавить {len(plan.add)} · удалить {len(plan.remove)}'
        ))
        if plan.warnings:
            warning = QLabel('\n'.join(plan.warnings))
            warning.setWordWrap(True)
            warning.setStyleSheet('color: #ae3434;')
            root.addWidget(warning)
        names = {int(b['book_id']): str(b['title']) for b in books}
        if plan.strategy == 'scc-two-pass-add-only':
            root.addWidget(QLabel('Второй проход выполнит все запланированные добавления внутри группы. '
                                  'Удалений нет; каждый исходник будет повторно проверен перед записью.'))
        else:
            root.addWidget(QLabel(f'Следующая пачка: до {limit} операций. '
                                  'Удаляются только подтверждённые связи, созданные программой.'))
        rows = ([('Удалить',s,t) for s,t in plan.remove] +
                [('Добавить',s,t) for s,t in plan.add])
        preview = QPlainTextEdit(self)
        preview.setReadOnly(True)
        preview.setPlainText('\n'.join(
            f'{kind:9} {source:>8} {names.get(source,"?")[:65]}  →  {target} {names.get(target,"вне каталога")[:65]}'
            for kind,source,target in rows[:500]
        ) + ('\n... остальные изменения не показаны' if len(rows)>500 else ''))
        root.addWidget(preview, 1)
        root.addWidget(QLabel(
            'Это предварительный расчёт. ' +
            ('Полная инвентаризация выполнена. ' if verified else
             'Связи на сайте ещё не проверены: существующие ручные связи могут изменить итог. ') +
            ('Во втором проходе программа повторно проверит каждую выбранную книгу; '
             'при изменении снимка остановится без слепой повторной отправки. '
             if plan.strategy == 'scc-two-pass-add-only' else
             'При размещении программа читает /connected только для затронутой книги. ') +
            'Без доступа к странице /connected запись невозможна.'
        ))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Утвердить план')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)


class ConnectedNetworkTab(QWidget):
    """One network per site and account; uses already registered Rulate Chrome profiles."""

    def __init__(self, project_store, parent=None):
        super().__init__(parent)
        self.projects = project_store
        self.ledger = NetworkStore(
            project_store.db_path.with_name('connected_network.sqlite3'),
            legacy_path=project_store.db_path,
        )
        self.erolate = ErolateStore(
            project_store.db_path.with_name('erolate.sqlite3'),
            legacy_path=project_store.db_path,
        )
        self._worker = None
        self._plan_worker = None
        self._plan_pending = None
        self._plan_token = 0
        self._auto_apply_token = None
        # The single user action owns scan -> plan -> apply -> finalize.
        # A cancelled or failed action must never start a later write.
        self._one_click_selected = False
        self._one_click_scope = None
        self._one_click_members = set()
        self._finalize_worker = None
        self._scan_pending_plan = False
        self._selection_timer = QTimer(self)
        self._selection_timer.setSingleShot(True)
        self._selection_timer.setInterval(300)
        self._selection_timer.timeout.connect(self._restore_selected_snapshot)
        self._books = []
        self._scan_id = ''
        self._snapshot_complete = False
        self._observed = {}
        self._plan = None
        self._plan_books = []
        self._plan_mode = None
        self._plan_verified = False
        self._scan_members = set()
        self._scan_skips = {}
        self._scan_books = []
        self._scan_mode = ''
        self._group_key = ''
        self._group_status = ''
        self._group_fresh = False
        self._verified_sources = 0
        self._active_worker_phase = ''
        self._approved = False
        self._build_ui()
        self.refresh_scopes()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8,8,8,8)
        head = QHBoxLayout()
        head.addWidget(QLabel('Сайт:'))
        self.site = QComboBox(self)
        self.site.addItem('Rulate', 'rulate')
        self.site.addItem('Erolate', 'erolate')
        self.site.currentIndexChanged.connect(self.refresh_scopes)
        head.addWidget(self.site)
        head.addWidget(QLabel('Аккаунт / каталог:'))
        self.scope = QComboBox(self)
        self.scope.setMinimumWidth(275)
        self.scope.currentIndexChanged.connect(self.load_books)
        head.addWidget(self.scope, 1)
        self.refresh_btn = QPushButton('Обновить список', self)
        self.refresh_btn.clicked.connect(self.refresh_scopes)
        head.addWidget(self.refresh_btn)
        root.addLayout(head)

        self.help = QLabel('Выделите книги (Ctrl/Shift) и нажмите «Создать сеть из выделенных». '
                           'Программа сама выполнит два прохода: прочитает реальные связи, '
                           'рассчитает план и добавит недостающие ссылки. '
                           'Недоступные книги пропускаются при сканировании. '
                           'Старые связи не удаляются, подтверждение между проходами не требуется.')
        self.help.setWordWrap(True)
        root.addWidget(self.help)

        toolbar = QHBoxLayout()
        self.start_btn = QPushButton('Запустить всю сеть в Chrome', self)
        self.start_btn.setToolTip('Автоматически пройдёт ВСЕ оставшиеся связи всех книг в одном Chrome. Стоп — в любой момент.')
        self.start_btn.clicked.connect(self.start_chosen_or_all)
        toolbar.addWidget(self.start_btn, 2)
        self.calculate_btn = QPushButton('Рассчитать без отправки', self)
        self.calculate_btn.clicked.connect(self.calculate)
        toolbar.addWidget(self.calculate_btn)
        self.preview_btn = QPushButton('Предпросмотр (необязательно)', self)
        self.preview_btn.clicked.connect(self.preview)
        toolbar.addWidget(self.preview_btn)
        # Advanced diagnostics remain callable but are no longer startup gates.
        self.probe_btn = QPushButton('Проверить доступ к книге', self)
        self.probe_btn.clicked.connect(self.start_probe)
        self.probe_btn.hide()
        self.scan_btn = QPushButton('Дополнительно: сверить все', self)
        self.scan_btn.clicked.connect(self.start_scan)
        self.scan_btn.hide()
        root.addLayout(toolbar)
        row = QHBoxLayout()
        self.apply_btn = QPushButton('Тестовая пачка', self)
        self.apply_btn.clicked.connect(lambda _checked=False: self.apply_batch())
        row.addWidget(self.apply_btn)
        row.addWidget(QLabel('Связей за раз (тест):'))
        self.batch_size = QSpinBox(self)
        self.batch_size.setRange(1,5000)
        self.batch_size.setValue(5)
        row.addWidget(self.batch_size)
        row.addWidget(QLabel('Пауза, с:'))
        self.pause = QDoubleSpinBox(self)
        self.pause.setRange(.5,120.0)
        self.pause.setValue(3.0)
        self.pause.setSingleStep(.5)
        self.pause.setDecimals(1)
        row.addWidget(self.pause)
        self.stop_btn = QPushButton('Стоп', self)
        self.stop_btn.clicked.connect(self.stop_worker)
        row.addWidget(self.stop_btn)
        root.addLayout(row)

        self.stats = QLabel('Выберите сайт и аккаунт, затем рассчитайте сеть без сканирования')
        self.stats.setWordWrap(True)
        root.addWidget(self.stats)
        selected_bar = QHBoxLayout()
        self.selected_count = QLabel('Выделено: 0', self)
        selected_bar.addWidget(self.selected_count)
        selected_bar.addStretch(1)
        selected_bar.addWidget(QLabel('Два прохода выполняются автоматически после запуска выше'))
        root.addLayout(selected_bar)
        saved_bar = QHBoxLayout()
        saved_bar.addWidget(QLabel('Сохранённые сети:'))
        self.saved_groups = QComboBox(self)
        self.saved_groups.setMinimumWidth(210)
        saved_bar.addWidget(self.saved_groups, 1)
        self.restore_group_btn = QPushButton('Выбрать книги сети', self)
        self.restore_group_btn.clicked.connect(self.restore_group)
        saved_bar.addWidget(self.restore_group_btn)
        self.rename_group_btn = QPushButton('Переименовать', self)
        self.rename_group_btn.clicked.connect(self.rename_group)
        saved_bar.addWidget(self.rename_group_btn)
        root.addLayout(saved_bar)
        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(['ID книги','Название','На сайте','План','Изменить'])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 100)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (2,3,4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, 105)
        root.addWidget(self.table, 1)
        root.addWidget(QLabel('Журнал операций (без cookies и текста глав):'))
        self.log = QTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(120)
        root.addWidget(self.log)
        self._update_actions()

    def _scope(self):
        site = self.site.currentData()
        selected = int(self.scope.currentData() or 0)
        # The Erolate account itself is the network owner. Two Rulate Chrome
        # profiles pointing at the SAME Erolate user must not create two ledgers.
        if site == 'erolate':
            link = self.erolate.get_link(selected)
            return site, int(link['erolate_user_id']) if link else 0
        return site, selected

    def _account(self):
        site, scope_id = self._scope()
        if site == 'rulate':
            return self.projects.get_account(scope_id)
        if site == 'erolate':
            link = self.erolate.get_link(int(self.scope.currentData() or 0))
            return self.projects.get_account(int(link['rulate_account_id'])) if link else None
        return None

    def _busy(self):
        return bool(self._worker and self._worker.isRunning())

    def _is_planning(self):
        return self._plan_worker is not None or self._plan_pending is not None

    def _is_finalizing(self):
        return self._finalize_worker is not None

    def _update_actions(self):
        browser_busy = self._busy()
        finalizing = self._is_finalizing()
        planning = self._is_planning()
        # Keep the table, accounts and selection responsive while a previous
        # CPU-heavy calculation runs. Stale results are rejected by token and
        # scope checks; only a Chrome mutation or final DB commit locks them.
        navigation_allowed = not browser_busy and not finalizing and not self._one_click_selected
        for widget in (self.site, self.scope, self.refresh_btn, self.table,
                       self.saved_groups, self.restore_group_btn, self.rename_group_btn):
            widget.setEnabled(navigation_allowed)
        operations_allowed = navigation_allowed and not planning
        for widget in (self.scan_btn, self.probe_btn, self.start_btn,
                       self.calculate_btn, self.preview_btn, self.apply_btn,
                       self.batch_size, self.pause):
            widget.setEnabled(operations_allowed)
        self.stop_btn.setEnabled(browser_busy or (self._one_click_selected and not finalizing))
        valid = bool(self._books) and bool(self._account())
        selected_count = len(self._selected_ids())
        if selected_count >= 2:
            self.start_btn.setText(f'Создать сеть из выделенных книг ({selected_count})')
            self.start_btn.setToolTip('Один запуск: сканирование → расчёт → запись. Без дополнительных подтверждений.')
        elif selected_count == 1:
            self.start_btn.setText('Выберите хотя бы две книги')
            self.start_btn.setToolTip('Ctrl/Shift — выбрать несколько книг')
        else:
            self.start_btn.setText('Запустить всю сеть в Chrome')
            self.start_btn.setToolTip('Полный каталог; для отдельной сети выделите минимум две книги')
        self.scan_btn.setEnabled(valid and operations_allowed)
        self.probe_btn.setEnabled(valid and operations_allowed)
        self.calculate_btn.setEnabled(valid and operations_allowed)
        self.start_btn.setEnabled(valid and operations_allowed and selected_count != 1)
        self.preview_btn.setEnabled(self._plan is not None and operations_allowed)
        self.apply_btn.setEnabled(self._plan is not None and self._plan_mode != 'selected' and
                                  self._remaining_count() > 0 and operations_allowed)
        has_group = self.saved_groups.count() > 0
        self.restore_group_btn.setEnabled(has_group and navigation_allowed)
        self.rename_group_btn.setEnabled(has_group and navigation_allowed)

    def _selected_ids(self) -> set[int]:
        if not self._books:
            return set()
        return {int(self._books[index.row()]['book_id'])
                for index in self.table.selectionModel().selectedRows()
                if 0 <= index.row() < len(self._books)}

    def _selected_books(self) -> list[dict]:
        ids = self._selected_ids()
        return [book for book in self._books if int(book['book_id']) in ids]

    def _selection_changed(self):
        ids = self._selected_ids()
        self.selected_count.setText(f'Выделено: {len(ids)}')
        if self._busy() or self._is_finalizing():
            return
        self._selection_timer.stop()
        self._plan_token += 1  # Invalidate any outdated asynchronous result.
        if self._plan_mode == 'selected' and self._plan is not None:
            expected = (self._scan_members or
                        {int(b['book_id']) for b in self._plan_books})
            if ids != expected:
                self._plan, self._plan_books, self._plan_mode = None, [], None
                self._plan_verified = False
                self._approved = False
                self._snapshot_complete = False
                self._scan_members = set()
                self._scan_skips = {}
                self._group_key = ''
                self._group_fresh = False
                self._group_status = ''
        # Selection only updates the count and invalidates stale plans.
        # Do not start an expensive background optimizer before the user clicks
        # the primary button: doing so disables Start and defeats one-click UX.
        self._refresh_stats()

    def refresh_scopes(self):
        if self._busy(): return
        site = self.site.currentData()
        current = self.scope.currentData()
        self.scope.blockSignals(True)
        self.scope.clear()
        accounts = {int(a['id']):a for a in self.projects.list_accounts()}
        if site == 'rulate':
            for aid, account in sorted(accounts.items(), key=lambda x:str(x[1].get('login','')).casefold()):
                self.scope.addItem(str(account.get('login') or aid), aid)
        elif site == 'erolate':
            for link in self.erolate.list_links():
                aid = int(link['rulate_account_id'])
                if aid in accounts:
                    self.scope.addItem(f"{accounts[aid]['login']} → Erolate #{link['erolate_user_id']}", int(link['id']))
        if current is not None:
            idx = self.scope.findData(current)
            if idx >= 0: self.scope.setCurrentIndex(idx)
        self.scope.blockSignals(False)
        self.load_books()

    def load_books(self):
        if self._busy() or self._is_finalizing(): return
        self._selection_timer.stop()
        self._plan_token += 1
        self._plan_pending = None
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.blockSignals(False)
        site, scope_id = self._scope()
        if site == 'rulate' and scope_id:
            items = [dict(book_id=int(p['rulate_book_id']),title=str(p['title_ru']))
                     for p in self.projects.list_projects(account_id=scope_id)
                     if int(p.get('rulate_book_id') or 0) > 0]
        elif site == 'erolate' and scope_id:
            items = self.erolate.list_books(int(self.scope.currentData()))
        else:
            items = []
        self._books = canonical_books(items)
        self._scan_id, self._observed, self._plan, self._approved = '', {}, None, False
        self._scan_pending_plan = False
        self._snapshot_complete = False
        self._scan_members, self._scan_books = set(), []
        self._scan_skips = {}
        self._scan_mode, self._group_key, self._group_status = '', '', ''
        self._group_fresh, self._verified_sources = False, 0
        self._active_worker_phase = ''
        self._plan_books, self._plan_mode, self._plan_verified = [], None, False
        self._show_table()
        self._refresh_group_selector()
        self._log(f'{site or "—"}: загружено {len(self._books)} книг; изменения на сайте не выполнялись')
        self._update_actions()

    def _refresh_group_selector(self):
        self.saved_groups.blockSignals(True)
        old = self.saved_groups.currentData()
        self.saved_groups.clear()
        site, scope = self._scope()
        if scope:
            for group in self.ledger.list_groups(site,scope):
                skipped = (len(self.ledger.scan_skips(site,scope,group['scan_id']))
                           if group['status'] in ('scanned','complete') else 0)
                count = len(group['members'])
                displayed = (f'{count - skipped}/{count} доступны'
                             if skipped else f'{count} книг')
                self.saved_groups.addItem(
                    f"{group['name']} · {group['status']} · {displayed}",
                    group['members'])
        if old is not None:
            index = self.saved_groups.findData(old)
            if index >= 0:
                self.saved_groups.setCurrentIndex(index)
        self.saved_groups.blockSignals(False)

    @staticmethod
    def _fresh_scan(group: dict) -> bool:
        value = group.get('scan_completed_at')
        if not value:
            return False
        try:
            timestamp = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return False
        age = datetime.now(timezone.utc) - timestamp
        return timedelta(0) <= age <= timedelta(minutes=30)

    def _restore_selected_snapshot(self):
        """Look up/plan saved groups off-thread, after selection settles."""
        if self._busy() or self._is_finalizing():
            return
        books = self._selected_books()
        if len(books) < 2 or self._plan_mode == 'selected':
            return
        self._request_plan(books, mode='selected', optional=True)

    def restore_group(self):
        if self._busy():
            return
        members = set(self.saved_groups.currentData() or ())
        if len(members) < 2:
            return
        known = {int(book['book_id']) for book in self._books}
        if not members <= known:
            QMessageBox.warning(self,'Сохранённые сети',
                                'Некоторых книг сохранённой сети больше нет в каталоге аккаунта')
            return
        self.table.blockSignals(True)
        selection = self.table.selectionModel()
        selection.clearSelection()
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for row, book in enumerate(self._books):
            if int(book['book_id']) in members:
                selection.select(self.table.model().index(row,0),flags)
        self.table.blockSignals(False)
        self._plan, self._plan_mode = None, None
        self._selection_changed()

    def rename_group(self):
        members = self.saved_groups.currentData()
        if self._busy() or not members:
            return
        site, scope = self._scope()
        group = self.ledger.group(site,scope,members)
        if not group:
            return
        value, accepted = QInputDialog.getText(self,'Название сети','Название:',text=group['name'])
        if accepted and value.strip():
            self.ledger.rename_group(site,scope,members,value)
            self._refresh_group_selector()

    def _log(self, text):
        now = datetime.now().strftime('%H:%M:%S')
        self.log.append(f'[{now}] {text}')

    def _show_table(self):
        selected_ids = self._selected_ids()
        managed = (self.ledger.managed(*self._scope())
                   if self._books and self._plan_mode != 'selected' else {})
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self._books))
            for row, book in enumerate(self._books):
                bid = int(book['book_id'])
                observed = self._observed.get(bid)
                desired = self._plan.links.get(bid) if self._plan else None
                new = (len(desired - observed) if desired is not None and observed is not None else None)
                old = (len((observed - desired) & managed.get(bid,set()))
                       if desired is not None and observed is not None and self._snapshot_complete else None)
                values = [str(bid), book['title'],
                          ('Пропуск' if bid in self._scan_skips else
                           str(len(observed)) if observed is not None else '—'),
                          str(len(desired)) if desired is not None else '—',
                          (f'+{new} / −{old}' if old is not None else f'до +{new}') if new is not None else '—']
                for col, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip((self._scan_skips[bid] if col >= 2 and bid in self._scan_skips
                                     else value if col == 1
                                     else book_url(self.site.currentData(),bid, connected=True)))
                    if col >= 2: cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if col == 4 and new is not None and new + (old or 0):
                        cell.setBackground(QColor('#fff0d5'))
                    self.table.setItem(row,col,cell)
            selection = self.table.selectionModel()
            selection.clearSelection()
            flags = (QItemSelectionModel.SelectionFlag.Select |
                     QItemSelectionModel.SelectionFlag.Rows)
            for row, book in enumerate(self._books):
                if int(book['book_id']) in selected_ids:
                    selection.select(self.table.model().index(row, 0), flags)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
        self.selected_count.setText(f'Выделено: {len(selected_ids)}')

    def _remaining_ops(self):
        if not self._plan: return []
        if self._plan_mode == 'selected' and self._plan.unreachable:
            # Never send a partial group graph that cannot become connected.
            return []
        site, scope = self._scope()
        managed = (self.ledger.managed(site, scope)
                   if self._plan_mode != 'selected' and self._snapshot_complete else {})
        # Without a complete snapshot, the plan is add-only. Never remove
        # existing/manual links based on an assumption that the site is empty.
        removes = ([('remove', s, t) for s, t in self._plan.remove
                    if t in self._observed.get(s, ()) and t in managed.get(s, ())]
                   if self._snapshot_complete and self._plan_verified else [])
        adds = [('add', s, t) for s, t in self._plan.add
                if t not in self._observed.get(s, ())]
        return removes + adds

    def _remaining_count(self):
        return len(self._remaining_ops())

    def _refresh_stats(self):
        skipped_note = (f' · Пропущено недоступных: {len(self._scan_skips)}'
                        if self._scan_skips else '')
        if not self._plan:
            message = ('Расчёт сети выполняется в фоне — окно остаётся доступным'
                       if self._is_planning() else
                       'Запустите всю сеть либо выделите нужные книги (Ctrl/Shift)')
            self.stats.setText(f'{len(self._books)} книг в каталоге · ' + message + skipped_note)
        else:
            p = self._plan
            ids = {int(book['book_id']) for book in self._plan_books}
            coverage = f'Проверено на сайте: {len(ids & self._observed.keys())}/{len(ids)} книг'
            qualifier = 'по снимку сайта' if self._plan_verified else 'расчётный, не подтверждён сайтом'
            subject = ('Выделенная группа' if self._plan_mode == 'selected' else 'Весь каталог')
            progress = ('· Запись заблокирована: сеть не будет связной '
                        if self._plan_mode == 'selected' and p.unreachable else '')
            if self._plan_mode == 'selected':
                if not self._group_fresh:
                    progress += ' · Снимок старше 30 минут: повторите проход 1'
                if self._group_status in ('partial','scan_failed','scanning','applying'):
                    progress += f' · Статус {self._group_status}: повторите проход 1'
            self.stats.setText(
                f'{subject}: {len(ids)} книг · {p.strategy} · диаметр {p.diameter} ({qualifier}) · '
                f'средний путь {p.mean_distance} · {coverage} · '
                f'задач осталось: {self._remaining_count()}'
                + progress + skipped_note
                + (' · ' + ' '.join(p.warnings) if p.warnings else '')
            )
        self._update_actions()

    def start_probe(self):
        """A single GET, never 200 pages; useful for diagnosing HTTP 403."""
        if self._busy() or not self._books: return
        row = self.table.currentRow()
        if row < 0 or row >= len(self._books): row = 0
        book = self._books[row]
        site, scope_id = self._scope()
        self._worker = ConnectedProbeWorker(
            site=site, scope_id=scope_id, account=self._account(), books=[book],
            store=self.ledger, pause=self.pause.value(), parent=self)
        self._worker.finished_work.connect(self._probe_finished)
        self._worker.failed.connect(self._worker_failed)
        self._worker.finished.connect(self._thread_finished)
        self._log(f"Проверка доступа к {site}: книга #{book['book_id']} (только чтение)")
        self._worker.start()
        self._update_actions()

    def _probe_finished(self, payload):
        source = int(payload['source'])
        self._observed[source] = set(payload['targets'])
        self._log(f"Доступ подтверждён: книга #{source}, связанных переводов: {len(payload['targets'])}")
        self._show_table()
        self._refresh_stats()

    def start_scan(self):
        """Optional complete scan, for precise optimization of existing links."""
        if self._busy() or not self._books: return
        site, scope_id = self._scope()
        if QMessageBox.question(self, 'Полная проверка связей',
            f'Программа откроет {len(self._books)} страниц /connected на {site}. '
            'Это НЕ требуется для первоначального расчёта сети. Продолжить?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._begin_scan(self._books, mode='all')

    def _begin_scan(self, books: list[dict], *, mode: str = 'all'):
        """Read only the requested books; no writes until verification ends."""
        if self._busy() or not books:
            return
        site, scope_id = self._scope()
        self._scan_books = list(books)
        self._scan_mode = mode
        self._scan_id, self._observed, self._plan, self._approved = '', {}, None, False
        self._scan_skips = {}
        self._scan_pending_plan = False
        self._snapshot_complete = False
        self._scan_members = set()
        self._plan_books, self._plan_mode, self._plan_verified = [], None, False
        self._verified_sources = 0
        self._group_key, self._group_status, self._group_fresh = '', '', False
        scan_id = uuid4().hex
        books_to_read = list(books)
        already_scanned = 0
        if mode == 'selected':
            ids = [b['book_id'] for b in books]
            resume = self.ledger.resumable_group_scan(site,scope_id,ids)
            if resume:
                scan_id, completed_ids = resume
                books_to_read = [b for b in books if b['book_id'] not in completed_ids]
                already_scanned = len(completed_ids)
                self._group_key = self.ledger.group_key(ids)
                self._log(f'Продолжение незавершённого первого прохода: '
                          f'{already_scanned}/{len(books)} книг уже сохранено')
            else:
                self._group_key = self.ledger.begin_group_scan(
                    site,scope_id,ids,scan_id)
            self._group_status = 'scanning'
            self._refresh_group_selector()
        if not books_to_read:
            self._scan_finished({'scan_id':scan_id,'count':0})
            return
        self._worker = ConnectedScanWorker(
            site=site,scope_id=scope_id,account=self._account(),books=books_to_read,
            store=self.ledger,pause=self.pause.value(),scan_id=scan_id,
            group_key=self._group_key, parent=self)
        self._worker.scanned.connect(
            lambda done,total:self.stats.setText(
                f'Шаг 1/3 · Сканирование {already_scanned+done}/{len(books)} книг · запись пока отключена'))
        self._worker.log.connect(self._log)
        self._worker.finished_work.connect(self._scan_finished)
        self._worker.failed.connect(self._worker_failed)
        self._worker.finished.connect(self._thread_finished)
        self._active_worker_phase = 'scan'
        self._log(f'Сверка /connected: {len(self._scan_books)} книг; запись не выполняется')
        self._worker.start()
        self._update_actions()

    def _scan_finished(self, payload):
        try:
            if payload.get('stopped'):
                self._scan_pending_plan = False
                self._end_one_click_selected()
                self._group_status = 'scan_failed'
                if self._scan_mode == 'selected' and self._scan_books:
                    site, scope = self._scope()
                    self.ledger.group_status(site, scope,
                        [b['book_id'] for b in self._scan_books], 'scan_failed')
                    self._refresh_group_selector()
                self._log('Первый проход остановлен пользователем; сканирование можно продолжить позже')
                self._refresh_stats()
                return
            site, scope = self._scope()
            scan_id = str(payload['scan_id'])
            ids = [int(b['book_id']) for b in self._scan_books]
            if self._scan_mode == 'selected':
                self._observed = self.ledger.finish_group_scan(site,scope,ids,scan_id)
                self._group_status = 'scanned'
                self._group_fresh = True
                self._refresh_group_selector()
            else:
                self._observed = self.ledger.verified_snapshot(site,scope,ids,scan_id)
            self._scan_skips = self.ledger.scan_skips(site,scope,scan_id)
            self._scan_id = scan_id
            self._snapshot_complete = True
            self._scan_members = set(ids)
            self._verified_sources = 0  # Only Pass 2 can confirm actual writes.
            self._plan, self._approved = None, False
            self._log(f'Проход 1 завершён: {len(self._observed)} доступных из {len(ids)} книг; '
                      f'пропущено {len(self._scan_skips)}. Ссылки на сайте не менялись')
            if self._scan_mode == 'selected':
                # finished_work is emitted before QThread.finished; the Chrome
                # thread is still running at this instant. Wait for its actual
                # completion before submitting the CPU-heavy planner job.
                if len(self._observed) < 2:
                    self._log('Для построения сети осталось меньше двух доступных книг; '
                              'запись не требуется')
                    self._end_one_click_selected()
                elif self._busy():
                    self._scan_pending_plan = True
                else:
                    if not self._request_plan(self._scan_books, mode='selected',
                                              auto_apply=self._one_click_selected):
                        self._log('Не удалось начать расчёт группы; запись отменена')
                        self._end_one_click_selected()
            self._show_table()
            self._refresh_stats()
        except Exception as exc:
            self._worker_failed(str(exc))

    def calculate(self, *, auto_apply: bool = False):
        if self._busy() or self._is_finalizing() or not self._books:
            return False
        return self._request_plan(self._books, mode='all', auto_apply=auto_apply)

    def calculate_selected(self):
        if self._busy() or self._is_finalizing():
            return False
        books = self._selected_books()
        if len(books) < 2:
            return False
        return self._request_plan(books, mode='selected')

    def _request_plan(self, books: list[dict], *, mode: str,
                      optional: bool = False, auto_apply: bool = False):
        if not books or self._busy() or self._is_finalizing():
            return False
        site, scope = self._scope()
        if not scope:
            return False
        self._plan_token += 1
        request = PlanRequest(
            token=self._plan_token, site=site, scope_id=scope,
            books=tuple(dict(book) for book in books), mode=mode,
            scan_id=self._scan_id,
            scan_members=frozenset(self._scan_members),
            snapshot_complete=self._snapshot_complete,
            observed={bid: frozenset(ts) for bid, ts in self._observed.items()},
            optional=optional, auto_apply=auto_apply,
        )
        self._plan_pending = request
        self._drain_plan_queue()
        self._refresh_stats()
        return True

    def _drain_plan_queue(self):
        if self._plan_worker is not None or self._is_finalizing():
            return
        request = self._plan_pending
        self._plan_pending = None
        if request is None:
            return
        if not self._plan_request_current(request):
            self._update_actions()
            return
        worker = _NetworkPlanWorker(self.ledger, request, parent=self)
        self._plan_worker = worker
        worker.ready.connect(self._plan_ready)
        worker.failed.connect(self._plan_failed)
        worker.finished.connect(self._plan_thread_finished)
        worker.start()
        self._update_actions()

    def _plan_request_current(self, request: PlanRequest) -> bool:
        if request.token != self._plan_token:
            return False
        if (request.site, request.scope_id) != self._scope():
            return False
        if request.mode == 'selected':
            return {int(b['book_id']) for b in request.books} == self._selected_ids()
        return {int(b['book_id']) for b in request.books} == {
            int(b['book_id']) for b in self._books}

    def _plan_ready(self, result: PlanResult):
        request = result.request
        if not self._plan_request_current(request):
            return  # User selected another group while calculation ran.
        plan = result.plan
        self._plan = plan
        self._plan_books = ([book for book in request.books
                             if int(book['book_id']) in result.observed]
                            if result.verified else list(request.books))
        self._plan_mode = request.mode
        self._plan_verified = result.verified
        if request.mode == 'selected':
            meta = result.metadata
            self._scan_id = meta['scan_id']
            self._scan_members = set(meta['members'])
            self._scan_skips = dict(meta.get('skipped', {}))
            self._scan_books = list(request.books)
            self._scan_mode = 'selected'
            self._snapshot_complete = True
            self._observed = result.observed
            self._group_key = meta['group_key']
            self._group_status = meta['status']
            self._group_fresh = self._fresh_scan(meta)
            if not self._group_fresh or self._group_status not in ('scanned','complete'):
                self._log('Снимок сохранённой группы только для справки: '
                          'перед записью нужен новый проход 1')
        elif not result.verified:
            self._scan_id = uuid4().hex
        self._approved = False
        self._show_table()
        self._refresh_stats()
        self._log(f'Сеть рассчитана: {len(self._plan_books)} доступных из {len(request.books)} книг, ' +
                  ('выделенная группа' if request.mode == 'selected' else 'весь каталог') +
                  ('; снимок сайта проверен' if result.verified else
                   '; предварительный расчёт, без полной сверки сайта'))
        if request.auto_apply:
            self._auto_apply_token = request.token

    def _plan_failed(self, request: PlanRequest, message: str):
        if not self._plan_request_current(request):
            return
        if request.auto_apply and request.mode == 'selected':
            self._end_one_click_selected()
            self._auto_apply_token = None
        if request.optional:
            # Selection is not a request to scan a new group; a missing
            # persisted snapshot is normal, not an error dialog.
            return
        self._log('ОШИБКА РАСЧЁТА: ' + str(message))
        QMessageBox.warning(self, 'Сеть переводов', str(message))

    def _plan_thread_finished(self):
        worker = self.sender()
        if worker is self._plan_worker:
            self._plan_worker = None
        if worker is not None:
            worker.deleteLater()
        if self._plan_pending is not None:
            QTimer.singleShot(0, self._drain_plan_queue)
        elif self._auto_apply_token == self._plan_token:
            self._auto_apply_token = None
            if self._plan is not None and self._plan_mode == 'all':
                QTimer.singleShot(0, lambda: self.apply_batch(all_books=True))
            elif self._one_click_selected and self._plan_mode == 'selected':
                QTimer.singleShot(0, self._continue_one_click_selected)
        self._refresh_stats()

    def preview(self):
        if not self._plan: return
        dialog = ChangePreview(site=self.site.currentData(),plan=self._plan,
                               books=self._plan_books,limit=self.batch_size.value(),
                               verified=self._plan_verified,parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._approved = True
            self._log('План просмотрен; для записи используйте запуск нужного режима или тестовую пачку')
            if self._remaining_count() == 0:
                self._confirm_complete()
        self._update_actions()

    def start_chosen_or_all(self):
        """Primary button: the selected group if present, otherwise catalog."""
        selected_count = len(self._selected_ids())
        if selected_count >= 2:
            self.start_selected()
        elif selected_count == 0:
            self.start_direct()

    def start_direct(self):
        """One click: calculate locally, then start adding links in visible Chrome."""
        if self._busy() or not self._books:
            return
        if self._plan is None or self._plan_mode != 'all':
            self.calculate(auto_apply=True)
        else:
            self.apply_batch(all_books=True)

    def start_selected(self):
        """One click runs read-only scan -> background plan -> verified writes."""
        if self._busy() or self._is_planning() or self._is_finalizing():
            return
        books = self._selected_books()
        if len(books) < 2 or not self._account():
            return
        self._selection_timer.stop()
        self._plan_token += 1  # Reject a pending suggestion for another selection.
        self._auto_apply_token = None
        self._plan_pending = None
        self._one_click_scope = self._scope()
        self._one_click_members = {int(b['book_id']) for b in books}
        self._one_click_selected = True
        self._log(f'Один запуск: {len(books)} книг. Проход 1 → расчёт → проход 2. '
                  'Промежуточное подтверждение не требуется')
        try:
            self._begin_scan(books, mode='selected')
        except Exception:
            self._end_one_click_selected()
            raise
        self._update_actions()

    def _end_one_click_selected(self):
        self._one_click_selected = False
        self._one_click_scope = None
        self._one_click_members = set()
        self._update_actions()

    def _continue_one_click_selected(self):
        """Called only after completed scan and successful background planning."""
        if not self._one_click_selected:
            return
        if (self._one_click_scope != self._scope() or
                self._one_click_members != self._selected_ids()):
            self._log('Состав или аккаунт изменились; автоматическая запись отменена')
            self._end_one_click_selected()
            return
        if not self._plan or self._plan_mode != 'selected':
            self._log('План не получен; запись не запускалась')
            self._end_one_click_selected()
            return
        if self._plan.unreachable:
            self._log('Сеть невозможно связать в доступных слотах; записи не было. ' +
                      ' '.join(self._plan.warnings))
            self._end_one_click_selected()
            self._refresh_stats()
            return
        self._log(f'План готов: {len(self._plan_books)} доступных книг, '
                  f'{len(self._remaining_ops())} недостающих связей; запускаем проход 2')
        self.apply_selected(auto=True)

    def apply_selected(self, *, auto: bool = False):
        """Pass 2 runs automatically after a verified plan, without a second click."""
        if self._scan_members and self._group_key:
            metadata = self.ledger.group(*self._scope(),self._scan_members)
            self._group_fresh = bool(metadata and self._fresh_scan(metadata))
        if (self._busy() or not self._plan or self._plan_mode != 'selected' or
            not self._snapshot_complete or not self._plan_verified or
            not self._group_fresh or self._group_status not in ('scanned','complete') or
            self._selected_ids() != self._scan_members or len(self._plan_books) < 2):
            if auto:
                self._log('Автоматическая запись отменена: нет полного актуального снимка')
                self._end_one_click_selected()
            else:
                QMessageBox.warning(self,'Сеть переводов',
                                    'Нужен актуальный завершённый проход 1 по этим книгам')
            return
        if self._plan.unreachable:
            if auto:
                self._log('Запись невозможна: ' + ' '.join(self._plan.warnings))
                self._end_one_click_selected()
            else:
                QMessageBox.warning(self,'Сеть переводов','\n'.join(self._plan.warnings))
            return
        operations = self._remaining_ops()
        if any(action != 'add' for action,_,_ in operations):
            raise ValueError('Второй проход не может удалять ссылки')
        if not auto:
            answer = QMessageBox.question(
                self,'Проход 2 · Построить сеть',
                f'Доступно {len(self._plan_books)} книг; пропущено {len(self._scan_skips)}. '
                f'Добавить {len(operations)} недостающих связей внутри группы?\n\n'
                'Перед каждым изменением состояние книги будет сверено с первым проходом. '
                'Даже при нуле добавлений будет повторная проверка всех доступных книг. '
                'Если состояние изменилось, запись остановится без повторной отправки.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        site,scope = self._scope()
        self.ledger.group_status(site,scope,self._scan_members,'applying',scan_id=self._scan_id)
        self._group_status = 'applying'
        self._verified_sources = 0
        self._worker = ConnectedSyncWorker(
            site=site,scope_id=scope,account=self._account(),books=self._plan_books,
            store=self.ledger,operations=operations,observed=self._observed,
            scan_id=self._scan_id,strict_snapshot=True,internal_only=True,
            verify_all_sources=True,group_key=self._group_key,
            pause=self.pause.value(),parent=self)
        self._worker.progress.connect(self._sync_progress)
        self._worker.source_checked.connect(
            lambda done,total:self.stats.setText(f'Проход 2 · Проверено {done}/{total} книг'))
        self._worker.manual_access_needed.connect(self._manual_access_needed)
        self._worker.finished_work.connect(self._sync_finished)
        self._worker.failed.connect(self._worker_failed)
        self._worker.finished.connect(self._thread_finished)
        self._active_worker_phase = 'selected_apply'
        self._log(f'Шаг 3/3: {len(self._plan_books)} книг, {len(operations)} добавлений; '
                  'старые связи сохраняются')
        self._worker.start()
        self._update_actions()

    def apply_batch(self, *, all_books: bool = False):
        if not self._plan or self._busy():
            return
        if self._plan_mode == 'selected':
            # All selected changes MUST go through the full verified second
            # pass, never through an on-demand partial test batch.
            return
        site, scope = self._scope()
        operations = select_run_operations(self._remaining_ops(), all_books=all_books, batch_size=self.batch_size.value())
        if not operations:
            return
        # The button itself authorizes the bounded batch. No preliminary GET,
        # access probe, full scan, or confirmation modal blocks the first write.
        # Destructive changes, if the user deliberately ran a full scan, still
        # require separate confirmation. The normal first run is add-only.
        if any(action == 'remove' for action, _, _ in operations):
            if QMessageBox.question(self, 'Удаление связанных переводов',
                f'Удалить {sum(a == "remove" for a, _, _ in operations)} ранее созданных программой связей?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        title = ('ВЫДЕЛЕННАЯ СЕТЬ' if self._plan_mode == 'selected'
                 else 'ВСЯ СЕТЬ') if all_books else 'ТЕСТОВАЯ ПАЧКА'
        self._log(f'{title}: {site}, '
                  f'{len({source for _, source, _ in operations})} книг, {len(operations)} связей, '
                  f'аккаунт #{self._account()["id"]}. Chrome запускается один раз.')
        self._worker = ConnectedSyncWorker(
            site=site,scope_id=scope,account=self._account(),books=self._plan_books,store=self.ledger,
            operations=operations,observed=self._observed,scan_id=self._scan_id,
            strict_snapshot=self._snapshot_complete and self._plan_verified,
            internal_only=self._plan_mode == 'selected',
            pause=self.pause.value(),parent=self)
        self._worker.progress.connect(self._sync_progress)
        self._worker.manual_access_needed.connect(self._manual_access_needed)
        self._worker.finished_work.connect(self._sync_finished)
        self._worker.failed.connect(self._worker_failed)
        self._worker.finished.connect(self._thread_finished)
        self._active_worker_phase = 'catalog_apply'
        self._worker.start()
        self._update_actions()

    def _manual_access_needed(self, message):
        """Chrome remains open; let user complete site sign-in only on error."""
        self._log('Сайт не открыл форму. Chrome оставлен открытым для ручного входа.')
        answer = QMessageBox.question(
            self, 'Продолжить работу в Chrome',
            message + '\n\nНажмите «Да», когда форма откроется в этой вкладке. '
                      '«Нет» остановит пакет без повторной отправки.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if self._worker is not None:
            self._worker.continue_after_manual_login(answer == QMessageBox.StandardButton.Yes)

    def _sync_progress(self, state):
        source = int(state['source'])
        self._observed[source] = set(state['targets'])
        action = ('Уже была на сайте' if state['result'] == 'already_present' else
                  'Добавлена' if state['result'] == 'added' else 'Удалена')
        self._log(f"{action}: #{source} → #{state['target']} ({state['done']}/{state['total']})")
        self.stats.setText(f"Подтверждено связей: {state['done']}/{state['total']} · книга #{source}")

    def _sync_finished(self, state):
        self._observed = {int(s):set(targets) for s,targets in state['observed'].items()}
        self._verified_sources = int(state.get('verified_sources') or 0)
        self._show_table()
        self._refresh_stats()
        self._log(f"Подтверждено {state['done']} операций" + ('; остановлено' if state.get('stopped') else ''))
        if state.get('stopped') and self._plan_mode == 'selected':
            self._end_one_click_selected()
            site,scope = self._scope()
            self.ledger.group_status(site,scope,self._scan_members,'partial',scan_id=self._scan_id)
            self._group_status = 'partial'
            self._group_fresh = False
            self._log('Второй проход прерван. Подтверждённые добавления сохранены. '
                      'Для нового запуска повторите проход 1')
            if state.get('unavailable_during_apply'):
                self._log(f'Книга #{state["unavailable_during_apply"]} стала недоступна '
                          'между проходами; сеть необходимо пересчитать без неё')
        elif self._remaining_count() == 0:
            self._confirm_complete()
            if self._plan_mode == 'selected' and not self._is_finalizing():
                self._end_one_click_selected()
        elif self._one_click_selected:
            self._log('Выполнена только часть плана: требуется повторная сверка')
            self._end_one_click_selected()

    def _confirm_complete(self):
        if not self._plan or self._remaining_count():
            return
        ids = {int(b['book_id']) for b in self._plan_books}
        if not ids.issubset(self._observed):
            self._log('План отправлен, но не все книги проверены на сайте: статус сети не подтверждён')
            return
        if any(not self._plan.links[bid].issubset(self._observed[bid]) for bid in ids):
            self._log('Остались неподтверждённые ссылки: сеть пока не считается готовой')
            return
        diameter, _, unreachable = distances({bid: self._observed[bid] & ids for bid in ids})
        if unreachable or diameter is None or (diameter > 3 and self._plan_mode != 'selected'):
            self._log(f'Все добавления подтверждены, но реальный диаметр {diameter}; требуется перепланирование')
            return
        site, scope = self._scope()
        if self._plan_mode == 'all':
            # Only the whole-catalog plan owns the legacy global membership
            # set. A selected group must never overwrite those 309 members.
            self.ledger.set_members(site, scope, ids)
        else:
            if self._verified_sources != len(ids):
                self._log('Второй проход не проверил все книги: сеть пока не подтверждена')
                return
            if self._is_finalizing():
                return
            worker = _NetworkFinalizeWorker(
                self.ledger, site, scope, ids, self._scan_id,
                {bid: self._observed[bid] for bid in ids}, parent=self,
                selected_ids=self._scan_members)
            self._finalize_worker = worker
            worker.ready.connect(self._finalize_ready)
            worker.failed.connect(self._finalize_failed)
            worker.finished.connect(self._finalize_thread_finished)
            self._log('Ссылки подтверждены. Проверка зависимостей сохранённых сетей выполняется в фоне')
            worker.start()
            self._update_actions()
            return
        self._approved = False
        self._log('Все связи подтверждены на сайте. Реальный диаметр сети ≤3 переходов')
        self._update_actions()

    def _finalize_ready(self, result):
        self._group_status = 'complete'
        self._approved = False
        self._end_one_click_selected()
        self._refresh_group_selector()
        self._log(f'Выделенная сеть подтверждена: {result["count"]} книг, '
                  f'все достижимы; реальный диаметр {result["diameter"]} переходов. '
                  'Общая сеть и её состав не изменены')

    def _finalize_failed(self, message: str):
        self._end_one_click_selected()
        self._log('Ошибка завершения сети: ' + str(message))
        QMessageBox.warning(self,'Сеть переводов',str(message))

    def _finalize_thread_finished(self):
        worker = self.sender()
        if worker is self._finalize_worker:
            self._finalize_worker = None
        if worker is not None:
            worker.deleteLater()
        self._update_actions()

    def _worker_failed(self, message):
        self._scan_pending_plan = False
        self._auto_apply_token = None
        self._end_one_click_selected()
        self._log('ОШИБКА: ' + str(message))
        # Keep confirmed operations. Next explicit Start will reconcile the
        # current book in Chrome; never blind-retry an ambiguous submission.
        self._approved = False
        self._snapshot_complete = False
        self._plan_verified = False
        if self._group_key and self._scan_books and self._active_worker_phase in (
                'scan','selected_apply'):
            try:
                site,scope = self._scope()
                status = ('scan_failed' if self._active_worker_phase == 'scan' else 'partial')
                self.ledger.group_status(
                    site,scope,[b['book_id'] for b in self._scan_books],status)
                self._group_status = status
                self._group_fresh = False
                self._refresh_group_selector()
            except Exception as status_error:
                self._log(f'Не удалось сохранить статус группы: {status_error}')
        self._refresh_stats()
        self._show_table()
        QMessageBox.warning(self,'Сеть переводов',str(message))

    def _thread_finished(self):
        self._active_worker_phase = ''
        if self._scan_pending_plan:
            self._scan_pending_plan = False
            books = list(self._scan_books)
            if not self._request_plan(books, mode='selected',
                                      auto_apply=self._one_click_selected):
                self._log('Не удалось начать расчёт группы; запись отменена')
                self._end_one_click_selected()
        self._update_actions()

    def stop_worker(self):
        if self._one_click_selected:
            # Invalidate a pending planner result before it can schedule writes.
            self._one_click_selected = False
            self._one_click_scope = None
            self._one_click_members = set()
            self._scan_pending_plan = False
            self._auto_apply_token = None
            self._plan_pending = None
            self._plan_token += 1
        if self._busy():
            self._worker.stop()
            self._log('Запрошена остановка. Подтверждённые записи сохраняются')
        elif self._is_planning():
            self._log('Автоматическая запись отменена. Завершение расчёта не запустит Chrome')
        self._update_actions()

    def can_close(self) -> bool:
        return not (self._busy() or self._is_planning() or self._is_finalizing())

    def shutdown(self):
        if not self.can_close(): return
        self._selection_timer.stop()
        self.ledger.close()
        self.erolate.close()
