"""Scoped browser operations: Erolate catalogue read, Rulate migration-fragment write."""
from __future__ import annotations

import time
from html import unescape

try:
    from PyQt6.QtCore import QThread, pyqtSignal
except ImportError:  # Pure storage/HTML unit tests need no Qt runtime.
    class QThread:
        def __init__(self, *a, **kw):
            pass
        def msleep(self, ms):
            time.sleep(ms / 1000)
    class _Signal:
        def connect(self, *a, **kw):
            pass
        def emit(self, *a, **kw):
            pass
    def pyqtSignal(*a, **kw):
        return _Signal()

from full_cycle_app.browser.profiles import get_shared_profile_dir, ProfileInUseError, get_profile_busy_user_message
from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.erolate.core import (
    NOTICE_MARKER, erolate_stat_url, normalize_erolate_records, erolate_book_url,
)
from full_cycle_app.advertising.fragment import (
    _goto_last_fragments_page_if_needed, _js_click, _ensure_editor_enabled,
    _fill_open_editor, append_ad_fragment,
)


def _scoped_erolate_href(raw: str) -> bool:
    from full_cycle_app.erolate.core import parse_erolate_book_id
    return parse_erolate_book_id(raw) > 0


def extract_erolate_stat_books(page) -> list[dict]:
    # One DOM evaluation avoids thousands of individual Playwright round-trips.
    anchors = page.evaluate("""() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
        href: a.getAttribute('href') || '', title: (a.innerText || a.textContent || '').trim()
    })).filter(a => a.href.includes('/book/'))""")
    return normalize_erolate_records(anchors or [])


def _erolate_notice_row(page):
    rows = page.locator("#Tr tr:has(div.text)")
    for index in range(rows.count() - 1, -1, -1):
        row = rows.nth(index)
        try:
            raw = str(row.locator("div.text").first.inner_html(timeout=2000) or "")
            rendered = str(row.locator("div.text").first.inner_text(timeout=2000) or "")
            if NOTICE_MARKER.casefold() in raw.casefold() or (
                "Переводы переехали на Erolate" in rendered and "erolate.org/book/" in raw
            ):
                return row
        except Exception:
            continue
    return None


def upsert_erolate_notice(page, html: str, *, ensure_running) -> str:
    """Only replace our Erolate notice, never an ordinary Rulate ad or story text."""
    ensure_running()
    _goto_last_fragments_page_if_needed(page)
    row = _erolate_notice_row(page)
    if row is None:
        append_ad_fragment(page, html, ensure_running=ensure_running)
        return "create"
    edit = row.locator('a.edit[title*="Редактировать перевод"]').first
    if edit.count() == 0:
        edit = row.locator("a.edit").first
    if edit.count() == 0:
        raise RuntimeError("У Erolate-фрагмента нет кнопки редактирования")
    _js_click(edit)
    _ensure_editor_enabled(page, reopen_last=True, row_getter=_erolate_notice_row)
    _fill_open_editor(page, html)
    return "replace"


def missing_erolate_notice_links(html: str, book_ids: list[int]) -> list[int]:
    """Check all four promoted links in read-back HTML (which may encode &)."""
    source = unescape(str(html or ""))
    return [int(book_id) for book_id in book_ids
            if erolate_book_url(int(book_id)) not in source]


class ErolateBooksWorker(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    log = pyqtSignal(str)

    def __init__(self, *, rulate_account: dict, erolate_user_id: int, parent=None):
        super().__init__(parent)
        self.account = dict(rulate_account)
        self.user_id = int(erolate_user_id)

    def run(self):
        account_id = int(self.account["id"])
        profile = get_shared_profile_dir(account_id, login=self.account.get("login"))
        try:
            with managed_chrome_profile(profile, account_id, headless=False) as (_ctx, page):
                url = erolate_stat_url(self.user_id)
                self.log.emit(f"Erolate: читаю список книг {url}")
                response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
                if response and int(response.status) == 429:
                    raise RuntimeError("HTTP 429: Erolate ограничил запросы")
                page.wait_for_timeout(700)
                if "erolate.org" not in str(page.url or ""):
                    raise RuntimeError("Неожиданный переход со страницы Erolate")
                records = extract_erolate_stat_books(page)
                if not records:
                    raise RuntimeError("Не найдены ссылки книг. Проверьте авторизацию и вид страницы /stat; старый каталог сохранён")
                self.completed.emit(records)
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(str(exc))


class ErolateAdWorker(QThread):
    item_done = pyqtSignal(object)
    item_review = pyqtSignal(object)
    log = pyqtSignal(str)
    completed = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, *, rulate_account: dict, tasks: list[dict], pause_seconds: float = 2.0, parent=None):
        super().__init__(parent)
        self.account = dict(rulate_account)
        self.tasks = [dict(x) for x in tasks]
        self.pause_seconds = max(0.0, float(pause_seconds))
        self._active = True

    def stop(self):
        self._active = False

    def _check(self):
        if not self._active:
            raise InterruptedError("Остановлено")

    def run(self):
        account_id = int(self.account["id"])
        profile = get_shared_profile_dir(account_id, login=self.account.get("login"))
        try:
            with managed_chrome_profile(profile, account_id, headless=False) as (_ctx, page):
                page.set_default_timeout(30000)
                for pos, source in enumerate(self.tasks):
                    if not self._active:
                        break
                    task = dict(source)
                    # A crash after a browser write must never silently lead to auto-retry.
                    self.item_review.emit({**task, "error": "Отправка начата; результат ещё не подтверждён"})
                    try:
                        url = str(task["chapter_url"])
                        self.log.emit(f"Erolate реклама {pos+1}/{len(self.tasks)}: {task['project_title']}")
                        resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        if resp and int(resp.status) == 429:
                            raise RuntimeError("HTTP 429: Rulate ограничил запросы; остановлено")
                        self._check()
                        self.log.emit(f"Открыта глава: {task['chapter_id']}; добавляю отдельный рекламный фрагмент")
                        action = upsert_erolate_notice(page, task["html"], ensure_running=self._check)
                        self._check()
                        # Confirm from reloaded remote DOM, not merely click success.
                        resp = page.reload(wait_until="domcontentloaded", timeout=30000)
                        if resp and int(resp.status) == 429:
                            raise RuntimeError("HTTP 429: не удалось подтвердить запись")
                        page.wait_for_timeout(250)
                        _goto_last_fragments_page_if_needed(page)
                        row = _erolate_notice_row(page)
                        if row is None:
                            raise RuntimeError("После обновления страницы Erolate-фрагмент не найден")
                        text = str(row.locator("div.text").first.inner_html(timeout=3000) or "")
                        advertised = task.get("advertised_book_ids") or [int(task["erolate_book_id"])]
                        missing = missing_erolate_notice_links(text, advertised)
                        if missing:
                            raise RuntimeError(f"После загрузки отсутствуют ссылки Erolate: {missing}")
                        self.item_done.emit({**task, "action": action})
                    except InterruptedError:
                        break
                    except Exception as exc:
                        msg = str(exc)
                        self.item_review.emit({**task, "error": msg})
                        self.log.emit(f"Требует проверки: {task['project_title']} — {msg}")
                        if "429" in msg:
                            break
                    if pos + 1 < len(self.tasks) and self._active:
                        until = time.monotonic() + self.pause_seconds
                        while self._active and time.monotonic() < until:
                            self.msleep(100)
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.completed.emit()


class ErolateVerifyWorker(QThread):
    """Read-only reconciliation after interrupted advertising on existing Rulate chapters."""

    item_present = pyqtSignal(object)
    item_missing = pyqtSignal(object)
    item_review = pyqtSignal(object)
    log = pyqtSignal(str)
    completed = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, *, rulate_account: dict, tasks: list[dict], parent=None):
        super().__init__(parent)
        self.account = dict(rulate_account)
        self.tasks = [dict(t) for t in tasks]
        self._active = True

    def stop(self):
        self._active = False

    def run(self):
        account_id = int(self.account["id"])
        profile = get_shared_profile_dir(account_id, login=self.account.get("login"))
        try:
            with managed_chrome_profile(profile, account_id, headless=False) as (_ctx, page):
                for task in self.tasks:
                    if not self._active:
                        break
                    try:
                        response = page.goto(task["chapter_url"], wait_until="domcontentloaded", timeout=30000)
                        if response and int(response.status) == 429:
                            raise RuntimeError("HTTP 429: Rulate ограничил запросы; проверка остановлена")
                        page.wait_for_timeout(250)
                        _goto_last_fragments_page_if_needed(page)
                        if page.locator("#Tr").count() <= 0:
                            raise RuntimeError("Фрагменты Rulate недоступны: отсутствие рекламы не подтверждено")
                        row = _erolate_notice_row(page)
                        if row is None:
                            self.item_missing.emit(task)
                            self.log.emit(f"Не найдено уведомление: {task['project_title']}")
                        else:
                            raw = str(row.locator("div.text").first.inner_html(timeout=3000) or "")
                            advertised = task.get("advertised_book_ids") or [int(task["erolate_book_id"])]
                            missing = missing_erolate_notice_links(raw, advertised)
                            if missing:
                                raise RuntimeError(f"Найдено уведомление, но отсутствуют ссылки Erolate: {missing}")
                            self.item_present.emit(task)
                            self.log.emit(f"Ссылка подтверждена: {task['project_title']}")
                    except Exception as exc:
                        self.item_review.emit({**task, "error": str(exc)})
                        if "429" in str(exc):
                            break
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.completed.emit()
