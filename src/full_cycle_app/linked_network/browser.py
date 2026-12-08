"""Playwright form driver and sequential workers for both /connected endpoints.

Each edited book is read just before the first write. A catalog-wide scan is optional.
Deletes are allowed only for ledger-managed edges;
site-generated *connection IDs* are never confused with book IDs.
"""
from __future__ import annotations

import time
import sqlite3
from threading import Event
from uuid import uuid4
from urllib.parse import urlsplit, parse_qs

try:
    from PyQt6.QtCore import QThread, pyqtSignal
except ImportError:
    class QThread:
        def __init__(self, *args, **kwargs): pass
        def msleep(self, ms): time.sleep(ms / 1000)
    class _FakeSignal:
        def connect(self, *args, **kwargs): pass
        def emit(self, *args, **kwargs): pass
    def pyqtSignal(*args, **kwargs): return _FakeSignal()

from full_cycle_app.browser.profiles import (get_shared_profile_dir, ProfileInUseError,
                                             get_profile_busy_user_message)
from full_cycle_app.browser.runtime import managed_chrome_profile
from .core import book_url, parse_book_id, HOSTS


class ConnectedError(RuntimeError):
    pass


class ConnectedRateLimit(ConnectedError):
    pass


class ConnectedAccessError(ConnectedError):
    """The visible Chrome page requires the user to complete access/login."""
    pass


def _check_url_and_response(page, site: str, response, source: int):
    if response is not None:
        code = int(response.status)
        if code == 429:
            raise ConnectedRateLimit('HTTP 429: сайт ограничил запросы; дальнейшая отправка остановлена')
        if code in (401, 403, 404, 410):
            raise ConnectedAccessError(
                f'HTTP {code}: страница связанных переводов книги #{source} недоступна. '
                f'Адрес: {book_url(site, source, connected=True)}. '
                'Проверьте вход и права в Chrome-профиле выбранного аккаунта. '
                'В первом проходе недоступная книга пропускается; ссылки не изменены.'
            )
        if code >= 400:
            raise ConnectedError(f'HTTP {code} при открытии {book_url(site, source, connected=True)}')
    actual = str(page.url or '')
    parsed = urlsplit(actual)
    if parsed.scheme != 'https' or parsed.hostname != HOSTS[site]:
        raise ConnectedError('Chrome перешёл на посторонний сайт; запись отменена')
    if parse_book_id(site, actual) != source or not parsed.path.rstrip('/').endswith('/connected'):
        # An ordinary account login redirects within the same site. Let the
        # user finish in the already visible Chrome rather than killing it.
        raise ConnectedAccessError(
            f'В Chrome открыта страница {actual} вместо связанных переводов книги #{source}. '
            'Возможно, требуется вход на этом домене.'
        )


def _open_connected(page, site: str, source: int):
    """Navigate inside the *visible installed Chrome*, never an HTTP client.

    The browser request may still receive HTTP errors from the site. If that
    happens before editing, the worker keeps this Chrome window open so the
    user can complete login or inspect the page manually.
    """
    try:
        page.bring_to_front()
    except (AttributeError, NotImplementedError):
        pass  # Lightweight fake pages used by unit tests.
    response = page.goto(book_url(site, source, connected=True), wait_until='domcontentloaded', timeout=35000)
    _check_url_and_response(page, site, response, source)
    # This is the editor's normal form appearing in the live browser tab,
    # not a separate access test. Allow delayed DOM hydration before reading.
    locator = getattr(page, 'locator', None)
    if callable(locator):
        try:
            page.locator('form#form-edit input[name="BookConnected[connected_id]"]').wait_for(
                state='attached', timeout=10000)
        except Exception as exc:
            raise ConnectedAccessError(
                f'Chrome открыл {book_url(site, source, connected=True)}, '
                'но форма добавления связи не появилась.'
            ) from exc
    return read_connections(page, site, source)


def parse_connected_payload(site: str, source: int, payload: dict) -> dict[int, dict]:
    """Parse site *rows* without mistaking repeated book IDs for corruption.

    One target can legitimately occupy several table rows on Rulate. The
    returned mapping has one vertex per target for graph algorithms, while
    row_count preserves physical occupancy for planning and writing.
    """
    if not isinstance(payload, dict) or not payload.get('form_ready'):
        raise ConnectedAccessError('Форма связанных переводов не найдена или нет прав редактирования')
    if parse_book_id(site, str(payload.get('form_action') or '')) != source:
        raise ConnectedError('Форма принадлежит другой книге')
    if not str(payload.get('form_action') or '').split('?')[0].rstrip('/').endswith('/connected'):
        raise ConnectedError('Неверный адрес формы связанных переводов')
    results: dict[int, dict] = {}
    for item in payload.get('rows') or []:
        href = str(item.get('href') or '')
        bid = parse_book_id(site, href)
        if not bid:
            # Cross-site linked translations are allowed on the form. Encode
            # their identifiers as negative so they remain pinned and count
            # towards the 8-link limit without colliding with local book IDs.
            other_site = 'rulate' if site == 'erolate' else 'erolate'
            external = parse_book_id(other_site, href)
            bid = -external if external else 0
        if not bid or bid == source:
            raise ConnectedError('Не получилось определить связанную книгу из строки таблицы')
        if bid in results:
            prior = results[bid]
            prior['row_count'] += 1
            prior['row_indices'].append(int(item.get('row_index') or 0))
            # A target with several physical rows must not be deleted by a
            # target-based operation: there is no unambiguous row identity.
            prior['delete_id'] = ''
            prior['delete_action'] = ''
            continue
        action = str(item.get('delete_action') or '')
        delete_id = str(item.get('delete_id') or '')
        permitted_delete = False
        if action and delete_id.isdecimal():
            parts = urlsplit(action)
            host_valid = not parts.hostname or (parts.scheme == 'https' and parts.hostname == HOSTS[site])
            permitted_delete = (host_valid and parse_book_id(site, action) == source
                                and parts.path.rstrip('/').endswith('/connected')
                                and parse_qs(parts.query).get('delete') == [delete_id])
        results[bid] = {'row_index': int(item.get('row_index') or 0),
                        'title': str(item.get('title') or ''),
                        'row_count': 1,
                        'row_indices': [int(item.get('row_index') or 0)],
                        'delete_id': delete_id if permitted_delete else '',
                        'delete_action': action if permitted_delete else ''}
    return results


def row_multiplicities(links: dict[int, dict]) -> dict[int, int]:
    """Actual rows per target; older fake pages without row_count count as 1."""
    return {int(bid): int(data.get('row_count', 1)) for bid, data in links.items()}


def occupied_rows(links: dict[int, dict]) -> int:
    return sum(row_multiplicities(links).values())


def read_connections(page, site: str, source: int) -> dict[int, dict]:
    """Only the linked translations table is inspected, not arbitrary book anchors."""
    payload = page.evaluate('''() => {
        const form = document.querySelector('form#form-edit');
        const field = form?.querySelector('input[name="BookConnected[connected_id]"]');
        const rows = [...document.querySelectorAll('.for_table_container table tbody tr')];
        return {
          form_ready: !!(field && form?.querySelector('button[type="submit"],input[type="submit"]')),
          form_action: form?.getAttribute('action') || '',
          rows: rows.map((row, index) => {
            const a = [...row.querySelectorAll('a[href]')].find(a => /\\/book\\/\\d+/.test(a.getAttribute('href') || ''));
            const df = row.querySelector('form[action*="connected"]');
            return {row_index:index, href:a?.getAttribute('href') || '',
                    title:(a?.textContent || '').trim(),
                    delete_id:df?.querySelector('input[name="delete"]')?.value || '',
                    delete_action:df?.getAttribute('action') || ''};
          })
        };
    }''')
    return parse_connected_payload(site, int(source), payload)


def _add_link(page, site: str, source: int, target: int):
    if source == target or target <= 0:
        raise ConnectedError('Нельзя связать книгу с самой собой')
    field = page.locator('form#form-edit input[name="BookConnected[connected_id]"]')
    form = page.locator('form#form-edit')
    if field.count() != 1 or form.count() != 1:
        raise ConnectedError('Форма добавления связи изменилась')
    # Connected translations can also point to another *site*. Keep this
    # network strictly inside the chosen site; never rely on a stale dropdown.
    choices = form.locator('select')
    if choices.count() != 1:
        raise ConnectedError('Не найден выбор сайта для связанного перевода')
    if choices.count():
        # The screenshot-confirmed form uses the option "Текущий сайт".
        options = choices.first.evaluate('''el => Array.from(el.options).map(x => ({value:x.value, label:x.textContent.trim()}))''')
        current = next((o for o in options if 'текущ' in o['label'].casefold() or
                        'current site' in o['label'].casefold()), None)
        if current is None:
            raise ConnectedError('Не найден режим «Текущий сайт» для связанного перевода')
        choices.first.select_option(value=current['value'])
    field.fill(str(target))
    form.locator('button[type="submit"],input[type="submit"]').first.click(timeout=15000)
    links = _open_connected(page, site, source)
    if target not in links:
        raise ConnectedError('Сайт не подтвердил добавление ссылки; результат требует проверки')
    return links


def _remove_link(page, site: str, source: int, target: int, row: dict):
    if int(row.get('row_count', 1)) != 1:
        raise ConnectedError('Удаление неоднозначно: на сайте несколько строк с этой книгой')
    if not row.get('delete_id') or not row.get('delete_action'):
        raise ConnectedError('Нет безопасной формы удаления для выбранной связи')
    index = int(row['row_index'])
    table_row = page.locator('.for_table_container table tbody tr').nth(index)
    form = table_row.locator('form[action*="connected"]')
    if form.count() != 1:
        raise ConnectedError('Форма удаления изменилась')
    actual_id = form.locator('input[name="delete"]').input_value(timeout=2000)
    if str(actual_id) != str(row['delete_id']):
        raise ConnectedError('Изменился идентификатор удаляемой связи')
    form.locator('button[type="submit"],input[type="submit"]').first.click(timeout=15000)
    links = _open_connected(page, site, source)
    if target in links:
        raise ConnectedError('Сайт не подтвердил удаление связи; результат требует проверки')
    return links


class _StoppableThread(QThread):
    log = pyqtSignal(str)
    failed = pyqtSignal(str)
    finished_work = pyqtSignal(object)

    def __init__(self, *, site: str, scope_id: int, account: dict, books: list[dict],
                 store, pause: float = 3.0, parent=None):
        super().__init__(parent)
        if site not in HOSTS:
            raise ValueError('Неизвестный сайт')
        self.site, self.scope_id = site, int(scope_id)
        self.account = dict(account)
        self.books = list(books)
        self.store = store
        self.pause = max(.5, float(pause))
        self._active = True

    def stop(self):
        self._active = False

    def _ensure(self):
        if not self._active:
            raise InterruptedError('Остановлено пользователем')

    def _pause(self):
        until = time.monotonic() + self.pause
        while time.monotonic() < until:
            self._ensure()
            self.msleep(100)

    def _browser(self):
        aid = int(self.account['id'])
        profile = get_shared_profile_dir(aid, login=self.account.get('login'))
        # The ordinary installed Chrome, in a real foreground window, with
        # the already authorized Rulate account's persisted user-data-dir.
        return managed_chrome_profile(profile, aid, headless=False, background_window=False)


class ConnectedScanWorker(_StoppableThread):
    scanned = pyqtSignal(int, int)

    def __init__(self, *, scan_id: str = '', group_key: str = '', **kwargs):
        super().__init__(**kwargs)
        self.scan_id = scan_id or uuid4().hex
        self.group_key = group_key

    def run(self):
        scan_id = self.scan_id
        skipped = []
        successful = 0
        try:
            with self._browser() as (_ctx, page):
                for index, book in enumerate(self.books):
                    self._ensure()
                    source = int(book['book_id'])
                    try:
                        targets = _open_connected(page, self.site, source)
                    except ConnectedAccessError as exc:
                        # A book-specific 403/404/410 or missing editor is
                        # normal on mixed-author catalogs. Never synthesize
                        # an empty target list: that would produce a bad plan.
                        reason = str(exc).splitlines()[0]
                        self.store.mark_scan_skipped(
                            self.site,self.scope_id,source,scan_id,reason)
                        skipped.append(source)
                        self.log.emit(f'Пропуск книги #{source}: {reason[:180]}')
                    else:
                        duplicate_rows = occupied_rows(targets) - len(targets)
                        if duplicate_rows:
                            self.log.emit(
                                f'Книга #{source}: {duplicate_rows} повторных строк '
                                'с уже найденными переводами; для графа учтены однократно, '
                                'для вместимости страницы — отдельно'
                            )
                        self.store.mark_snapshot(self.site, self.scope_id, source, targets, scan_id)
                        if self.group_key:
                            self.store.mark_group_scan_row(
                                self.site,self.scope_id,self.group_key,source,targets,scan_id)
                        successful += 1
                    self.scanned.emit(index + 1, len(self.books))
                    if index + 1 < len(self.books): self._pause()
            self.finished_work.emit({'scan_id':scan_id, 'count':successful,
                                     'skipped':skipped})
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except InterruptedError:
            # Stopping a one-click run is not a site failure. Keep every
            # verified row in SQLite so the next scan can resume safely.
            self.finished_work.emit({'scan_id':scan_id, 'count':successful,
                                     'skipped':skipped, 'stopped':True})
        except Exception as exc:
            self.failed.emit(f'Сканирование остановлено: {exc}')


class ConnectedProbeWorker(_StoppableThread):
    """Check editing access for one selected book without touching its links."""

    def run(self):
        try:
            if len(self.books) != 1:
                raise ConnectedError('Проверка доступа требует ровно одну выбранную книгу')
            source = int(self.books[0]['book_id'])
            with self._browser() as (_ctx, page):
                self._ensure()
                links = _open_connected(page, self.site, source)
            self.finished_work.emit({'source': source, 'targets': sorted(links),
                                     'url': book_url(self.site, source, connected=True)})
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f'Проверка доступа: {exc}')


class ConnectedSyncWorker(_StoppableThread):
    progress = pyqtSignal(object)
    manual_access_needed = pyqtSignal(str)
    source_checked = pyqtSignal(int, int)

    def __init__(self, *, operations: list[tuple[str, int, int]], observed: dict[int, set[int]],
                 scan_id: str, strict_snapshot: bool = True,
                 internal_only: bool = False, verify_all_sources: bool = False,
                 group_key: str = '', max_links: int = 8, **kwargs):
        super().__init__(**kwargs)
        self.operations = list(operations)
        self.observed = {int(s): set(targets) for s, targets in observed.items()}
        self.scan_id = str(scan_id)
        # True for a complete remote inventory; False for add-only, per-book reads.
        self.strict_snapshot = bool(strict_snapshot)
        self.internal_only = bool(internal_only)
        self.verify_all_sources = bool(verify_all_sources)
        self.group_key = str(group_key)
        self.max_links = int(max_links)
        self.allowed_ids = {int(book['book_id']) for book in self.books}
        self._manual_choice = Event()
        self._manual_continue = False

    def continue_after_manual_login(self, proceed: bool) -> None:
        """Called from the GUI while the visible Chrome window is still open."""
        self._manual_continue = bool(proceed)
        self._manual_choice.set()

    def stop(self):
        super().stop()
        self._manual_choice.set()

    def _open_with_manual_recovery(self, page, source: int) -> dict[int, dict]:
        """Try to work immediately; offer manual login only after real 403.

        No advance access test or catalog scan is performed. Crucially, this
        keeps Chrome open on the refused page rather than closing it before a
        user can investigate. We never retry an ambiguous POST here.
        """
        try:
            return _open_connected(page, self.site, source)
        except ConnectedAccessError as exc:
            if self.verify_all_sources:
                # The verified graph of Pass 2 has become invalid. We must
                # not wait for manual editing or continue posting stale edges.
                raise
            self._manual_continue = False
            self._manual_choice.clear()
            self.manual_access_needed.emit(
                f'{exc}\n\nChrome открыт на странице книги #{source}. '
                'Если требуется вход на выбранном домене, завершите его в '
                'ЭТОЙ вкладке Chrome и откройте раздел «Связанные переводы». '
                'Затем нажмите «Продолжить»; отправка начнётся с текущей книги.'
            )
            while not self._manual_choice.wait(0.2):
                self._ensure()
            self._ensure()
            if not self._manual_continue:
                raise InterruptedError('Ручное продолжение отменено пользователем')
            # The user has navigated the same Playwright-owned Chrome tab.
            # Do not issue another request or assume permissions; inspect
            # the form presently visible in the tab before any POST.
            _check_url_and_response(page, self.site, None, source)
            return read_connections(page, self.site, source)

    def run(self):
        if self.verify_all_sources:
            return self._run_verified_group()
        completed = 0
        current_source = None
        cached: dict[int, dict[int, dict]] = {}
        try:
            with self._browser() as (_ctx, page):
                for i, (action, source, target) in enumerate(self.operations):
                    self._ensure()
                    current_source = source
                    if action not in ('add', 'remove'):
                        raise ConnectedError('Неизвестная операция')
                    if self.internal_only and (
                            action != 'add' or source not in self.allowed_ids or
                            target not in self.allowed_ids):
                        raise ConnectedError('Выделенная сеть: связь выходит за выбранные книги')
                    if int(source) <= 0 or int(target) <= 0 or source == target:
                        raise ConnectedError('Некорректные ID в операции со связанными книгами')
                    if action == 'remove' and not self.strict_snapshot:
                        raise ConnectedError('Удаление требует полного проверенного снимка связей')
                    # Only read a particular book when that book is edited.
                    # Reuse the confirmed post-write state across same-source additions.
                    if source not in cached:
                        actual = self._open_with_manual_recovery(page, source)
                        if self.strict_snapshot and set(actual) != self.observed.get(source):
                            raise ConnectedError(
                                f'Книга #{source}: связи изменились с момента полной сверки. '
                                'Пересчитайте план после проверки изменений'
                            )
                        cached[source] = actual
                    actual = cached[source]
                    result = ''
                    if action == 'remove':
                        if not self.store.is_managed(self.site, self.scope_id, source, target):
                            raise ConnectedError('Удаление ручной связи запрещено')
                        if target not in actual:
                            raise ConnectedError('Связь исчезла до операции удаления')
                        after = _remove_link(page, self.site, source, target, actual[target])
                        self.store.confirmed_remove(self.site, self.scope_id, source, target)
                        result = 'removed'
                    elif target in actual:
                        # Existing links are not re-created and never become managed.
                        after = actual
                        result = 'already_present'
                    else:
                        if occupied_rows(actual) >= self.max_links:
                            raise ConnectedError(
                                f'Книга #{source}: на сайте уже {occupied_rows(actual)} связей '
                                '(строк таблицы, включая повторы). '
                                'Нельзя добавить ещё одну без пересмотра плана. '
                                'Существующие связи не удалены.'
                            )
                        # The helper reads the page back; an uncertain result is
                        # never retried automatically to avoid duplicate posts.
                        after = _add_link(page, self.site, source, target)
                        self.store.confirmed_add(
                            self.site, self.scope_id, source, target,
                            protected=self.internal_only,
                        )
                        result = 'added'
                    cached[source] = after
                    self.observed[source] = set(after)
                    self.store.mark_snapshot(self.site, self.scope_id, source, after, self.scan_id)
                    completed += 1
                    self.progress.emit({'done': completed, 'total': len(self.operations),
                                        'action': action, 'source': source, 'target': target,
                                        'result': result, 'targets': sorted(after)})
                    if i + 1 < len(self.operations):
                        self._pause()
            self.finished_work.emit({'done': completed, 'observed': self.observed})
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except InterruptedError:
            self.finished_work.emit({'done': completed, 'observed': self.observed, 'stopped': True})
        except Exception as exc:
            detail = f'После {completed} операций (книга #{current_source}): {exc}'
            try:
                self.store.log(self.site, self.scope_id, int(current_source or 0), 0, 'review', detail)
            except sqlite3.Error as ledger_error:
                # Preserve the actual browser/site error; logging is a separate
                # failure and must never mask the original reason.
                detail += f' (Ошибка записи журнала: {ledger_error})'
            self.failed.emit(detail + '. Проверьте текущие связи перед повтором.')

    def _run_verified_group(self):
        """Pass 2: revisit EVERY selected book; write only preplanned links.

        A mismatch causes a safe stop. The worker never guesses that a missing
        first-pass row was an empty book or silently recalculates mid-POST.
        """
        completed = checked = 0
        current_source = 0
        try:
            if not self.strict_snapshot or not self.internal_only or not self.group_key:
                raise ConnectedError('Второй проход требует завершённого первого прохода')
            if set(self.observed) != self.allowed_ids:
                raise ConnectedError('Первый проход не содержит всех выбранных книг')
            if any(action != 'add' or source not in self.allowed_ids or
                   target not in self.allowed_ids or source == target
                   for action, source, target in self.operations):
                raise ConnectedError('Второй проход допускает только внутренние добавления')
            expected_rows = self.store.group_row_multiplicities(
                self.site, self.scope_id, self.allowed_ids, self.scan_id,
                group_key=self.group_key)
            by_source: dict[int,list[int]] = {s: [] for s in self.allowed_ids}
            for _, source, target in self.operations:
                by_source[source].append(target)
            with self._browser() as (_ctx, page):
                for source in sorted(self.allowed_ids):
                    current_source = source
                    self._ensure()
                    try:
                        actual = self._open_with_manual_recovery(page,source)
                    except ConnectedAccessError as exc:
                        self.log.emit(f'Проход 2: книга #{source} стала недоступна; '
                                      'дальнейшая запись остановлена. Повторите проход 1')
                        self.finished_work.emit({
                            'done':completed,'observed':self.observed,
                            'verified_sources':checked,'stopped':True,
                            'unavailable_during_apply':source,
                        })
                        return
                    if (set(actual) != self.observed[source] or
                            row_multiplicities(actual) != expected_rows[source]):
                        raise ConnectedError(
                            f'Книга #{source}: состав или число строк связей изменились после первого прохода. '
                            'Запустите сканирование группы заново; уже записанные связи сохранены'
                        )
                    for target in by_source[source]:
                        self._ensure()
                        if target in actual:
                            result = 'already_present'
                            after = actual
                        else:
                            if occupied_rows(actual) >= self.max_links:
                                raise ConnectedError(
                                    f'Книга #{source}: лимит {self.max_links} строк занят; '
                                    'старые связи не удаляются'
                                )
                            after = _add_link(page,self.site,source,target)
                            if not set(actual).issubset(after):
                                raise ConnectedError(
                                    f'Книга #{source}: после записи исчезли старые связи. '
                                    'Проверьте страницу вручную; повторная отправка запрещена'
                                )
                            self.store.confirmed_add(
                                self.site,self.scope_id,source,target,group_key=self.group_key)
                            result = 'added'
                        actual = after
                        self.observed[source] = set(actual)
                        # Verified operations survive an interruption/restart.
                        self.store.mark_snapshot(self.site,self.scope_id,source,actual,self.scan_id)
                        self.store.mark_group_scan_row(
                            self.site,self.scope_id,self.group_key,source,actual,self.scan_id)
                        completed += 1
                        self.progress.emit({'done':completed,'total':len(self.operations),
                                            'action':'add','source':source,'target':target,
                                            'result':result,'targets':sorted(actual)})
                    self.observed[source] = set(actual)
                    checked += 1
                    self.source_checked.emit(checked,len(self.allowed_ids))
                    if checked < len(self.allowed_ids):
                        self._pause()
            self.finished_work.emit({'done':completed,'observed':self.observed,
                                     'verified_sources':checked})
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except InterruptedError:
            self.finished_work.emit({'done':completed,'observed':self.observed,
                                     'verified_sources':checked,'stopped':True})
        except Exception as exc:
            detail = f'Второй проход после {completed} операций, книга #{current_source}: {exc}'
            try:
                self.store.log(self.site,self.scope_id,current_source,0,'review',detail)
            except sqlite3.Error as log_error:
                detail += f' (журнал: {log_error})'
            self.failed.emit(detail)
