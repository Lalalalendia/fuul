from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.account_books", **kwargs)

import re
import traceback
from urllib.parse import urljoin, urlsplit

try:
    from PyQt6.QtCore import QThread, pyqtSignal
except ImportError:  # pragma: no cover - parser/storage tests can run without the GUI runtime
    class _SignalStub:
        def connect(self, *args, **kwargs):
            return None
        def emit(self, *args, **kwargs):
            return None

    def pyqtSignal(*args, **kwargs):
        return _SignalStub()

    class QThread:
        def __init__(self, *args, **kwargs):
            super().__init__()

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import (
    ProfileInUseError,
    get_profile_busy_user_message,
    get_shared_profile_dir,
)


_BOOK_ID_RE = re.compile(r"/book/(\d+)(?:/stat)?(?:$|[/?#])", re.IGNORECASE)


def normalize_rulate_book_url(url: str) -> str:
    """Return canonical /book/<id> URL for a link discovered on an account page."""
    value = str(url or "").strip()
    if not value:
        return ""
    absolute = urljoin(BASE_URL + "/", value)
    match = re.search(r"(https?://[^/]+/book/\d+)", absolute, flags=re.IGNORECASE)
    return match.group(1).rstrip("/") if match else ""


def normalize_account_book_records(records: list[dict]) -> list[dict]:
    """Normalize and de-duplicate raw book links while preserving page order."""
    books: list[dict] = []
    seen_ids: set[int] = set()
    for raw in records or []:
        if not isinstance(raw, dict):
            continue
        raw_href = str(raw.get("href") or "").strip()
        raw_title = re.sub(r"\s+", " ", str(raw.get("title") or "")).strip()
        if not raw_href or not raw_title:
            continue
        url = normalize_rulate_book_url(raw_href)
        match = _BOOK_ID_RE.search(url)
        if not match:
            continue
        book_id = int(match.group(1))
        if book_id <= 0 or book_id in seen_ids:
            continue
        title = raw_title
        if " / " in title:
            left, right = [part.strip() for part in title.split("/", 1)]
            if right:
                title = right
        elif "/" in title:
            left, right = [part.strip() for part in title.split("/", 1)]
            if right:
                title = right
        title = re.sub(r"\s+", " ", title).strip()
        if not title:
            continue
        seen_ids.add(book_id)
        books.append({"book_id_site": book_id, "book_name": title, "book_url": url})
    return books


def account_catalog_is_complete(
    *, account_user_id: int, page_url: str, selector: str,
    raw_count: int, books: list[dict], has_more_pages: bool,
    stable_ids: bool, has_limited_period: bool = False,
) -> tuple[bool, str]:
    """Fail closed: only a stable account-statistics book list may archive books."""
    url = urlsplit(str(page_url or ""))
    base = urlsplit(BASE_URL)
    wanted = f"/users/{int(account_user_id or 0)}/stat"
    if url.netloc.lower() != base.netloc.lower() or not url.path.rstrip("/").startswith(wanted):
        return False, "страница статистики аккаунта не подтверждена"
    stat_table_selector = ".for_table_container table tbody tr"
    if selector != stat_table_selector and ("/stat" not in selector or "/book/" not in selector):
        return False, "список собран из общих ссылок, а не таблицы статистики"
    if has_more_pages:
        return False, "список статистики разбит на страницы"
    if has_limited_period:
        return False, "в статистике выбран ограниченный период вместо всей истории"
    if not stable_ids:
        return False, "список книг изменялся во время чтения"
    if raw_count <= 0 or not books:
        return False, "статистика не содержит распознанных книг"
    valid_count = len(books)
    if valid_count * 10 < raw_count * 8:
        return False, "слишком много нераспознанных ссылок в статистике"
    if len({int(row.get("book_id_site") or 0) for row in books}) != valid_count:
        return False, "повторные ID в списке статистики"
    return True, ""


class AccountCatalogPageReader:
    """Browser page reader shared by account-book import and account TOC sync."""

    def _soft_click(self, page, selectors: list[str], label: str) -> bool:
        for selector in selectors:
            self._check_running()
            try:
                locator = page.locator(selector).first
                if locator.count() <= 0 or not locator.is_visible(timeout=1_500):
                    continue
                self._log(f"[BOOKS_IMPORT] {label}: {selector}")
                locator.click(timeout=3_000, no_wait_after=True)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=7_000)
                except Exception:
                    pass
                page.wait_for_timeout(900)
                return True
            except Exception:
                continue
        return False

    def _prepare_stat_page(self, page) -> None:
        # Select project-level statistics without narrowing to a recent month.
        self._soft_click(
            page,
            [
                'label.radio:has-text("по переводам")',
                'label.radio:has-text("Переводы")',
                'label:has-text("по переводам")',
                'label:has-text("Переводы")',
                'text="по переводам"',
                'text="Переводы"',
            ],
            "режим «по переводам»",
        )
        # Do not force the month filter: inactive/old books could disappear
        # from a month-limited result and would then be falsely archived.
        self._soft_click(
            page,
            [
                'button:has-text("Всё время")',
                'button:has-text("Все время")',
                'a:has-text("Всё время")',
                'a:has-text("Все время")',
                'label:has-text("За всё время")',
                'label:has-text("За все время")',
            ],
            "период «всё время»",
        )

    def _collect_raw_links(self, page) -> list[dict]:
        """Read one row per book from the account statistics table first.

        Rulate can change a title link into a clickable table cell. In that
        case, a book ID must still be evidenced by a book URL or data-book-id;
        plain title text never proves the ID.
        """
        self._last_links_selector = ""
        self._last_table_row_count = 0
        self._last_book_link_count = 0
        self._check_running()
        try:
            snapshot = page.evaluate(r"""() => {
                const table = document.querySelector('.for_table_container table');
                if (!table) return {found: false, rows: []};
                const trs = [...table.querySelectorAll('tbody tr')];
                return {found: true, rows: trs.map(tr => {
                    const cell = tr.querySelector('td');
                    if (!cell) return {href: '', title: ''};
                    const links = [...cell.querySelectorAll('a[href]')];
                    const link = links.find(a => /\/book\/\d+/.test(a.getAttribute('href') || ''));
                    const candidates = [
                        link?.getAttribute('href') || '',
                        cell.getAttribute('data-href') || '',
                        cell.getAttribute('onclick') || '',
                        tr.getAttribute('data-href') || '',
                        tr.getAttribute('onclick') || ''
                    ];
                    let href = '';
                    for (const value of candidates) {
                        const match = value.match(/\/book\/(\d+)/i);
                        if (match) {href = `/book/${match[1]}`; break;}
                    }
                    if (!href) {
                        const id = cell.getAttribute('data-book-id') || tr.getAttribute('data-book-id') || '';
                        if (/^\d+$/.test(id) && Number(id) > 0) href = `/book/${id}`;
                    }
                    const title = (cell.innerText || cell.textContent || '').replace(/\s+/g, ' ').trim();
                    return {href, title};
                })};
            }""")
            if isinstance(snapshot, dict) and snapshot.get("found"):
                rows = list(snapshot.get("rows") or [])
                self._last_links_selector = ".for_table_container table tbody tr"
                self._last_table_row_count = len(rows)
                self._last_book_link_count = sum(bool(row.get("href")) for row in rows if isinstance(row, dict))
                self._log(
                    "[BOOKS_IMPORT] строки статистики: "
                    f"{self._last_table_row_count}, распознано ссылок: {self._last_book_link_count}"
                )
                return [dict(row) for row in rows if isinstance(row, dict)]
        except Exception as exc:
            self._log(f"[BOOKS_IMPORT] чтение таблицы не удалось: {exc}")

        # Older Rulate layouts used /book/<id>/stat anchors without a table.
        # Do not accept an unrelated page as complete based on these links.
        selectors = (
            'a[href^="/book/"][href$="/stat"]',
            'a[href*="/book/"][href*="/stat"]',
            'a[href*="/book/"]',
        )
        for selector in selectors:
            self._check_running()
            try:
                links = page.locator(selector)
                count = links.count()
            except Exception:
                continue
            self._log(f"[BOOKS_IMPORT] links {selector}: {count}")
            if count <= 0:
                continue
            self._last_links_selector = selector
            rows: list[dict] = []
            for index in range(count):
                self._check_running()
                try:
                    item = links.nth(index)
                    rows.append({
                        "href": str(item.get_attribute("href") or ""),
                        "title": str(item.inner_text() or ""),
                    })
                except Exception:
                    continue
            self._last_book_link_count = len(rows)
            return rows
        return []

    @staticmethod
    def _has_more_pages(page) -> bool:
        # A single visible page is not proof that the entire catalog was fetched.
        # For uncertain pagination, decline archival rather than delete visibility.
        return bool(page.evaluate("""() => {
            const links = document.querySelectorAll(
                'a[rel="next"], .pagination a[href], .pager a[href], .yiiPager a[href]'
            );
            for (const link of links) {
                const parent = link.closest('li,span');
                if (parent && (parent.classList.contains('disabled') || parent.classList.contains('active'))) continue;
                if (link.getAttribute('aria-disabled') === 'true') continue;
                const href = link.getAttribute('href') || '';
                if (href && href !== '#' && href !== window.location.href) return true;
            }
            return !!document.querySelector('button.load-more:not([disabled]), a.load-more[href]');
        }"""))

    @staticmethod
    def _has_limited_period(page) -> bool:
        # A month/day summary is not a trustworthy whole-account inventory.
        return bool(page.evaluate(r"""() => {
            const selected = document.querySelectorAll(
                'button.active, a.active, label.active, input[type="radio"]:checked, select option:checked'
            );
            return [...selected].some(node => {
                const text = (node.matches('input')
                    ? (node.closest('label')?.textContent || '')
                    : (node.textContent || '')).trim().toLowerCase();
                return /^(?:за\s+)?(?:день|недел[юя]|месяц|сутки)$/.test(text);
            });
        }"""))

    def read_account_catalog_from_page(self, page, *, site_user_id: int) -> dict:
        """Read current account /stat page; return normalized rows and safety proof."""
        self._check_running()
        self._prepare_stat_page(page)
        # A fixed 800 ms sleep is not proof that the account table is ready.
        try:
            page.wait_for_selector(".for_table_container table tbody tr", timeout=15_000)
        except (AttributeError, TimeoutError):
            pass  # Legacy markup will use the anchor fallback.
        except Exception as exc:
            self._log(f"[BOOKS_IMPORT] ожидание таблицы: {exc}")
        raw = self._collect_raw_links(page)
        books = normalize_account_book_records(raw)
        selector = str(getattr(self, "_last_links_selector", ""))
        page.wait_for_timeout(350)
        self._check_running()
        repeated = normalize_account_book_records(self._collect_raw_links(page))
        stable = (
            {row["book_id_site"] for row in repeated} == {row["book_id_site"] for row in books}
            and selector == str(getattr(self, "_last_links_selector", ""))
        )
        try:
            paginated = self._has_more_pages(page)
            limited_period = self._has_limited_period(page)
        except Exception:
            paginated = True  # uncertain page structure => no archive
            limited_period = False
        complete, reason = account_catalog_is_complete(
            account_user_id=site_user_id,
            page_url=str(page.url),
            selector=selector,
            raw_count=len(raw),
            books=books,
            has_more_pages=paginated,
            stable_ids=stable,
            has_limited_period=limited_period,
        )
        self._check_running()
        return {
            "books": books,
            "catalog_complete": complete,
            "archive_skip_reason": reason,
            "raw_count": len(raw),
            "table_rows": int(getattr(self, "_last_table_row_count", 0)),
            "book_links": int(getattr(self, "_last_book_link_count", 0)),
        }



class RulateAccountBooksWorker(AccountCatalogPageReader, QThread):
    """Battle-tested account book importer ported from the legacy uploader."""

    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, account: dict, headless: bool = False, parent=None):
        super().__init__(parent)
        self.account = dict(account or {})
        self.headless = bool(headless)
        self._running = True

    def stop(self) -> None:
        self._running = False

    def _check_running(self) -> None:
        if not self._running:
            raise InterruptedError("Импорт книг остановлен пользователем")

    def _log(self, message: str) -> None:
        self.status.emit(str(message or ""))

    def run(self) -> None:
        try:
            account_id = int(self.account.get("id") or 0)
            login = str(self.account.get("login") or "").strip()
            site_user_id = int(self.account.get("site_user_id") or 0)
            if account_id <= 0 or site_user_id <= 0 or not login:
                raise ValueError("У аккаунта отсутствуют id/login/site_user_id")

            profile_dir = get_shared_profile_dir(account_id, login=login)
            profile_dir.mkdir(parents=True, exist_ok=True)
            stat_url = f"{BASE_URL}/users/{site_user_id}/stat"
            self._log(f"[BOOKS_IMPORT] аккаунт {login} | {stat_url}")
            self.progress.emit(5)
            self._check_running()

            with managed_chrome_profile(profile_dir, account_id, headless=self.headless) as (_ctx, page):
                page.set_default_timeout(60_000)
                self._log("[BOOKS_IMPORT] открываю статистику аккаунта")
                _perf_goto(page, stat_url, wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_timeout(800)
                self.progress.emit(25)
                self._check_running()

                self.progress.emit(45)
                catalog = self.read_account_catalog_from_page(page, site_user_id=site_user_id)
                books = list(catalog["books"])
                if not books:
                    raise RuntimeError(
                        "Страница статистики не дала ни одной распознанной книги. "
                        f"Фактический URL: {page.url}; "
                        f"строк таблицы: {catalog['table_rows']}; "
                        f"подходящих ссылок: {catalog['book_links']}. "
                        "Проверьте авторизацию аккаунта в Chrome и структуру первой строки таблицы. "
                        f"Причина: {catalog['archive_skip_reason']}"
                    )
                catalog_complete = bool(catalog["catalog_complete"])
                archive_skip_reason = str(catalog["archive_skip_reason"])
                self.progress.emit(90)

            if not catalog_complete:
                self._log(f"[BOOKS_IMPORT] Автоархив отключён: {archive_skip_reason}")
            self._log(f"[BOOKS_IMPORT] найдено книг: {len(books)}")
            self.progress.emit(100)
            self.completed.emit(
                {
                    "account_id": account_id,
                    "site_user_id": site_user_id,
                    "login": login,
                    "books": books,
                    "count": len(books),
                    "catalog_complete": catalog_complete,
                    "archive_skip_reason": archive_skip_reason,
                }
            )
        except InterruptedError as exc:
            self.failed.emit(str(exc))
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f"{exc}\n\n{traceback.format_exc()}")
