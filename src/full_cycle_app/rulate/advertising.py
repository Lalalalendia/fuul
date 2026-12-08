from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.advertising", **kwargs)

import time
import traceback
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

try:
    from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
except ImportError:  # pragma: no cover - storage/helper tests can run without GUI runtime
    class QObject:
        def __init__(self, *args, **kwargs):
            super().__init__()

    class _SignalStub:
        def connect(self, *args, **kwargs):
            return None
        def emit(self, *args, **kwargs):
            return None

    def pyqtSignal(*args, **kwargs):
        return _SignalStub()

    def pyqtSlot(*args, **kwargs):
        def decorator(fn):
            return fn
        return decorator

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import get_shared_profile_dir


def build_advertising_url(rulate_book_id: int) -> str:
    return f"{BASE_URL}/book/{int(rulate_book_id)}/edit/info?tab=advert_site"


def build_account_url(site_user_id: int) -> str:
    return f"{BASE_URL}/users/{int(site_user_id)}"


def build_ad_history_url(site_user_id: int) -> str:
    return f"{build_account_url(site_user_id)}/adverts"


def _normalize_ad_history_date(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text or text == "-":
        return ""
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def normalize_ad_history_type(label: Any) -> str:
    text = str(label or "").strip().casefold()
    if "\u0440\u0435\u043a\u043e\u043c\u0435\u043d\u0434" in text:
        return "site_recommend"
    if "\u043a\u0430\u0442\u0430\u043b\u043e\u0433" in text:
        return "catalog"
    if "\u0436\u0430\u043d\u0440" in text:
        return "genre"
    if "\u043f\u0440\u0438\u043b\u043e\u0436" in text:
        return "app"
    if "\u0433\u043b\u0430\u0432\u043d" in text:
        return "site_main"
    if "\u0441\u043e\u0446" in text:
        return "social"
    return "history_other"


def normalize_ad_history_status(data_status: Any, visible_status: Any) -> str:
    raw = str(data_status or "").strip().casefold()
    visible = str(visible_status or "").strip().casefold()
    text = f"{raw} {visible}".strip()
    if "completed" in text or "\u0437\u0430\u0432\u0435\u0440\u0448" in text:
        return "completed"
    if "cancel" in text or "\u043e\u0442\u043c\u0435\u043d" in text:
        return "cancelled"
    if "active" in text or "\u0430\u043a\u0442\u0443\u0430\u043b" in text or "\u0430\u043a\u0442\u0438\u0432" in text:
        return "active"
    if "pending" in text or "scheduled" in text or "\u043e\u0436\u0438\u0434" in text or "\u0437\u0430\u043f\u043b\u0430\u043d" in text:
        return "scheduled"
    return raw or visible or "completed"


def _parse_ad_history_rows(page) -> list[dict[str, Any]]:
    rows = page.evaluate(
        r"""
() => {
  const out = [];
  for (const tr of Array.from(document.querySelectorAll("tr"))) {
    const cells = Array.from(tr.querySelectorAll(":scope > td"));
    if (cells.length < 5) continue;
    const texts = cells.map(td => (td.textContent || "").replace(/\u00a0/g, " ").trim());
    const remoteId = parseInt((texts[0] || "").replace(/\D+/g, ""), 10) || 0;
    if (!remoteId) continue;
    const bookLink = tr.querySelector('a[href*="/book/"]');
    const href = bookLink ? (bookLink.getAttribute("href") || "") : "";
    const match = href.match(/\/book\/(\d+)/);
    const bookId = match ? (parseInt(match[1], 10) || 0) : 0;
    if (!bookId) continue;
    out.push({
      remote_advert_id: remoteId,
      rulate_book_id: bookId,
      title: bookLink ? (bookLink.textContent || "").trim() : (texts[1] || ""),
      ad_label: texts[2] || "",
      start_date: texts[3] || "",
      end_date: texts[4] || "",
      visible_status: texts[texts.length - 1] || "",
      data_status: (tr.dataset && tr.dataset.status) ? tr.dataset.status : "",
    });
  }
  return out;
}
"""
    )
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def _discover_next_ad_history_url(page) -> str:
    try:
        return str(page.evaluate(
            r"""
() => {
  const links = Array.from(document.querySelectorAll('a[href]'));
  const relevant = links.filter(a => {
    const href = a.href || a.getAttribute('href') || '';
    return /\/adverts(?:\?|$)/i.test(href) || /Adverts_page=/i.test(href);
  });
  for (const a of relevant) {
    const rel = (a.getAttribute('rel') || '').toLowerCase();
    const cls = ((a.className || '') + ' ' + ((a.parentElement && a.parentElement.className) || '')).toLowerCase();
    const text = (a.textContent || '').trim().toLowerCase();
    if (rel.includes('next') || cls.includes('next') || text === 'next' || text === '\u0441\u043b\u0435\u0434\u0443\u044e\u0449\u0430\u044f' || text === '\u0434\u0430\u043b\u0435\u0435' || text === '\u203a' || text === '\u00bb') {
      if (!cls.includes('disabled')) return a.href || '';
    }
  }
  return '';
}
"""
        ) or "")
    except Exception:
        return ""


def _settle_ad_history_rows(
    page,
    *,
    timeout_ms: int = 600_000,
    stable_ms: int = 5_000,
    stop_check=None,
) -> int:
    """Wait for the very large advert-history table to finish growing.

    Some accounts have several thousand advert rows.  Rulate can spend minutes
    producing the page, so the old ~10 second settling loop could start parsing
    a partial table.  We keep scrolling and watching the row count until it has
    been stable for a few seconds, with a hard ten-minute ceiling.
    """
    deadline = time.monotonic() + max(1.0, float(timeout_ms) / 1000.0)
    stable_for = max(0.5, float(stable_ms) / 1000.0)
    last_count = -1
    stable_since = time.monotonic()

    while time.monotonic() < deadline:
        if stop_check is not None:
            stop_check()
        try:
            count = int(page.evaluate("document.querySelectorAll('tr').length") or 0)
        except Exception:
            break
        now = time.monotonic()
        if count != last_count:
            last_count = count
            stable_since = now
        elif count > 0 and now - stable_since >= stable_for:
            break
        try:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(750)
        except Exception:
            break

    return max(0, last_count)


def _open_ad_history_from_account(
    page,
    *,
    site_user_id: int,
    timeout_ms: int = 600_000,
    stop_check=None,
    log=None,
) -> str:
    """Open the account first, then enter its advert history.

    Directly opening /adverts from about:blank is unreliable for accounts with a
    very large history.  Opening the profile first mirrors the working manual
    flow and also gives Rulate the normal referrer/navigation context.
    """
    account_url = build_account_url(site_user_id)
    advert_url = build_ad_history_url(site_user_id)

    def emit(message: str) -> None:
        if log is not None:
            log(message)

    if stop_check is not None:
        stop_check()
    emit(f"[ADS-HISTORY] open account first: {account_url}")
    _perf_goto(page, account_url, wait_until="domcontentloaded", timeout=min(int(timeout_ms), 120_000))
    try:
        page.wait_for_selector("body", state="attached", timeout=30_000)
    except Exception:
        pass
    if stop_check is not None:
        stop_check()

    # Prefer a real profile-page click so the transition has exactly the same
    # browser/referrer behaviour as a user opening the Advertising section.
    selector = 'a[href*="/adverts"]'
    try:
        link = page.locator(selector).first
        href = str(link.get_attribute("href", timeout=5_000) or "").strip()
    except Exception:
        link = None
        href = ""

    emit("[ADS-HISTORY] opening Advertising; Rulate may need up to 10 minutes to build the history page")
    ad_deadline = time.monotonic() + max(1.0, float(timeout_ms) / 1000.0)

    def remaining_ms() -> int:
        return max(1_000, int((ad_deadline - time.monotonic()) * 1000.0))

    clicked = False
    if link is not None and href:
        try:
            # Do not wait for the full page load inside click().  The server can
            # be silent for minutes before committing the huge response.
            link.click(timeout=min(30_000, remaining_ms()), no_wait_after=True)
            clicked = True
        except Exception:
            clicked = False

    if clicked:
        # A successful click gets the entire ten-minute budget; if the server
        # never commits the history response we fail instead of starting another
        # ten-minute retry cycle.
        page.wait_for_url("**/adverts*", wait_until="commit", timeout=remaining_ms())
    else:
        # Fallback still happens from the already-open account page and carries
        # its referrer, rather than navigating directly from about:blank.
        _perf_goto(page, advert_url, wait_until="commit", timeout=remaining_ms(), referer=account_url)

    if stop_check is not None:
        stop_check()
    try:
        page.wait_for_selector("tr td", state="attached", timeout=remaining_ms())
    except Exception as exc:
        # A timeout may still leave a usable partially rendered document.  Let
        # the caller's parser decide; only fail when there are no data cells.
        try:
            cell_count = int(page.evaluate("document.querySelectorAll('tr td').length") or 0)
        except Exception:
            raise exc
        if cell_count <= 0:
            raise exc
    if stop_check is not None:
        stop_check()
    return str(getattr(page, "url", "") or advert_url)


def _parse_iso_date(raw: Any) -> date | None:
    text = str(raw or "").strip().split(",", 1)[0].strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def estimate_project_ad_price(
    project_store: ProjectStore,
    project: dict[str, Any],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Return legacy Rulate recommend-ad price tier for one project.

    Current Rulate pricing is 70 rub/day for books younger than 60 days
    and 110 rub/day afterwards.  Registration date is the oldest all-time
    statistics day when no explicit value was persisted yet.
    """
    now = today or date.today()
    pid = int(project.get("id") or 0)
    registered_raw = str(project.get("rulate_registered_at") or "").strip()
    registered = _parse_iso_date(registered_raw)
    source = "registered"
    if registered is None and pid > 0:
        bounds = project_store.get_rulate_stats_date_bounds([pid])
        fallback = str(bounds.get("min_date") or "").strip()
        registered = _parse_iso_date(fallback)
        if registered is not None:
            source = "stats"
            registered_raw = fallback
            try:
                project_store.update_project_rulate_registered_at(pid, fallback)
            except Exception:
                pass
    days_since = max(0, (now - registered).days) if registered is not None else 0
    price = 110 if days_since >= 60 else 70
    return {
        "registered_at": registered_raw,
        "days_since_registration": days_since,
        "price_per_day": price,
        "date_source": source if registered is not None else "unknown",
    }


class _Stopped(RuntimeError):
    pass


class RulateAdHistorySyncWorker(QObject):
    """Import the authenticated Rulate advert history for one account."""

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        account_id: int,
        headless: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.project_store = project_store
        self.account_id = int(account_id or 0)
        self.headless = bool(headless)
        self._stop = False

    @pyqtSlot()
    def stop(self) -> None:
        self._stop = True

    def _check_stop(self) -> None:
        if self._stop:
            raise _Stopped("Advert history sync stopped")

    @pyqtSlot()
    def run(self) -> None:
        try:
            if self.account_id <= 0:
                raise ValueError("Rulate account is not selected")
            account = self.project_store.get_account(self.account_id)
            if not account:
                raise ValueError("Rulate account not found")
            site_user_id = int(account.get("site_user_id") or 0)
            if site_user_id <= 0:
                raise ValueError("Rulate site user id is missing")
            login = str(account.get("login") or "")
            profile_dir = get_shared_profile_dir(self.account_id, login=login)
            start_url = build_ad_history_url(site_user_id)
            rows_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
            seen_urls: set[str] = set()
            page_count = 0
            self.progress.emit(0)

            with managed_chrome_profile(profile_dir, self.account_id, headless=self.headless) as (_ctx, page):
                page.set_default_timeout(60_000)
                try:
                    page.set_default_navigation_timeout(600_000)
                except Exception:
                    pass

                # Important: do not hit the giant /adverts endpoint from
                # about:blank.  Open the account first, then enter Advertising
                # and allow Rulate up to ten minutes to generate the table.
                self.progress.emit(3)
                opened_url = _open_ad_history_from_account(
                    page,
                    site_user_id=site_user_id,
                    timeout_ms=600_000,
                    stop_check=self._check_stop,
                    log=self.log.emit,
                )
                self.progress.emit(8)
                next_url = opened_url or start_url
                first_page = True
                while next_url:
                    self._check_stop()
                    absolute = urljoin(BASE_URL, next_url)
                    if absolute in seen_urls:
                        break
                    seen_urls.add(absolute)
                    page_count += 1
                    self.log.emit(f"[ADS-HISTORY] page {page_count}: {absolute}")
                    if not first_page:
                        _perf_goto(page, absolute, wait_until="commit", timeout=600_000, referer=build_account_url(site_user_id))
                        try:
                            page.wait_for_selector("tr td", state="attached", timeout=600_000)
                        except Exception:
                            pass
                    first_page = False
                    _settle_ad_history_rows(
                        page,
                        timeout_ms=600_000,
                        stable_ms=5_000,
                        stop_check=self._check_stop,
                    )
                    self._check_stop()
                    parsed = _parse_ad_history_rows(page)
                    for raw in parsed:
                        start_date = _normalize_ad_history_date(raw.get("start_date"))
                        end_date = _normalize_ad_history_date(raw.get("end_date")) or start_date
                        if not start_date:
                            continue
                        start_dt = _parse_iso_date(start_date)
                        end_dt = _parse_iso_date(end_date) or start_dt
                        if start_dt is None:
                            continue
                        if end_dt is None or end_dt < start_dt:
                            end_dt = start_dt
                            end_date = start_date
                        label = str(raw.get("ad_label") or "").strip()
                        item = {
                            "remote_advert_id": int(raw.get("remote_advert_id") or 0),
                            "rulate_book_id": int(raw.get("rulate_book_id") or 0),
                            "title": str(raw.get("title") or "").strip(),
                            "ad_label": label,
                            "ad_type": normalize_ad_history_type(label),
                            "start_date": start_date,
                            "end_date": end_date,
                            "days_count": max(1, (end_dt - start_dt).days + 1),
                            "status": normalize_ad_history_status(raw.get("data_status"), raw.get("visible_status")),
                            "details": f"Rulate advert history #{int(raw.get('remote_advert_id') or 0)}",
                        }
                        key = (
                            int(item["remote_advert_id"] or 0),
                            int(item["rulate_book_id"] or 0),
                            str(item["start_date"]),
                            str(item["ad_label"]),
                        )
                        rows_by_key[key] = item
                    self.log.emit(f"[ADS-HISTORY] parsed rows: {len(parsed)}; unique total: {len(rows_by_key)}")
                    self.progress.emit(min(90, 10 + page_count * 10))
                    next_candidate = _discover_next_ad_history_url(page)
                    if not next_candidate or urljoin(BASE_URL, next_candidate) in seen_urls:
                        break
                    next_url = next_candidate

            self._check_stop()
            result = self.project_store.upsert_rulate_ad_history(self.account_id, list(rows_by_key.values()))
            result["pages"] = page_count
            result["stopped"] = False
            self.progress.emit(100)
            self.finished.emit(result)
        except _Stopped:
            self.finished.emit({"stopped": True, "found": 0, "matched": 0, "inserted": 0, "updated": 0, "unmatched": 0})
        except Exception:
            self.failed.emit(traceback.format_exc())


class RulateAdPurchaseWorker(QObject):
    """Buy site recommendation ads using the legacy proven Rulate flow."""

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        account_id: int,
        project_ids: list[int],
        start_date: str,
        end_date: str,
        headless: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.project_store = project_store
        self.account_id = int(account_id or 0)
        self.project_ids = [int(value) for value in project_ids if int(value or 0) > 0]
        self.start_date = str(start_date or "").strip()
        self.end_date = str(end_date or "").strip()
        self.headless = bool(headless)
        self._stop = False

    @pyqtSlot()
    def stop(self) -> None:
        self._stop = True

    def _check_stop(self) -> None:
        if self._stop:
            raise _Stopped("Покупка рекламы остановлена пользователем")

    def _real_dom_click(self, page, locator, label: str) -> str:
        locator.wait_for(state="visible", timeout=10_000)
        try:
            locator.scroll_into_view_if_needed(timeout=2_000)
        except Exception:
            pass
        try:
            locator.click(timeout=5_000)
            page.wait_for_timeout(250)
            return "playwright_click"
        except Exception as exc:
            self.log.emit(f"[ADS] {label}: обычный click не сработал: {exc}")
        try:
            locator.click(timeout=5_000, force=True)
            page.wait_for_timeout(250)
            return "force_click"
        except Exception:
            pass
        try:
            locator.evaluate(
                """
                el => {
                    const r = el.getBoundingClientRect();
                    const o = {bubbles:true,cancelable:true,composed:true,view:window,
                               clientX:r.left+r.width/2,clientY:r.top+r.height/2,button:0,buttons:1};
                    try { el.focus(); } catch (_) {}
                    el.dispatchEvent(new PointerEvent('pointerdown', o));
                    el.dispatchEvent(new MouseEvent('mousedown', o));
                    el.dispatchEvent(new PointerEvent('pointerup', o));
                    el.dispatchEvent(new MouseEvent('mouseup', o));
                    el.dispatchEvent(new MouseEvent('click', o));
                }
                """
            )
            page.wait_for_timeout(300)
            return "dom_mouse_sequence"
        except Exception:
            pass
        try:
            locator.dispatch_event("click")
            page.wait_for_timeout(250)
            return "dispatch_event_click"
        except Exception:
            pass
        locator.evaluate("el => el.click()")
        page.wait_for_timeout(250)
        return "element_click"

    def _pick_date_from_open_calendar(self, page, target_str: str) -> None:
        target_dt = datetime.strptime(target_str, "%Y-%m-%d")
        target_day = str(target_dt.day)
        target_month_title = target_dt.strftime("%B %Y")
        calendar = page.locator("div.datepicker-days").last
        calendar.wait_for(state="visible", timeout=10_000)
        for _ in range(24):
            try:
                title = (calendar.locator("th.datepicker-switch").text_content(timeout=1_000) or "").strip()
            except Exception:
                title = ""
            if title == target_month_title:
                break
            try:
                current_dt = datetime.strptime(title, "%B %Y")
            except Exception as exc:
                raise RuntimeError(f"Не удалось распарсить месяц календаря: {title!r}") from exc
            if (current_dt.year, current_dt.month) < (target_dt.year, target_dt.month):
                calendar.locator("th.next").click(timeout=3_000)
            elif (current_dt.year, current_dt.month) > (target_dt.year, target_dt.month):
                calendar.locator("th.prev").click(timeout=3_000)
            else:
                break
            page.wait_for_timeout(200)
        else:
            raise RuntimeError(f"Не удалось перейти к месяцу {target_month_title}")
        cells = calendar.locator("td.day:not(.old):not(.new):not(.disabled)")
        for idx in range(cells.count()):
            cell = cells.nth(idx)
            try:
                text = (cell.text_content(timeout=500) or "").strip()
            except Exception:
                text = ""
            if text == target_day:
                cell.click(timeout=5_000)
                page.wait_for_timeout(300)
                return
        raise RuntimeError(f"Не найден день {target_day} в календаре")

    def _click_order_and_accept_confirm(self, page, button) -> str:
        dialog_seen = {"ok": False, "message": ""}

        def on_dialog(dialog):
            dialog_seen["ok"] = True
            dialog_seen["message"] = str(dialog.message or "")
            self.log.emit(f"[ADS] подтверждение Rulate: {dialog_seen['message']}")
            dialog.accept()

        page.once("dialog", on_dialog)
        button.evaluate("el => el.click()")
        page.wait_for_timeout(800)
        if dialog_seen["ok"]:
            return "element_click+dialog"
        try:
            page.once("dialog", on_dialog)
            button.dispatch_event("click")
            page.wait_for_timeout(800)
        except Exception:
            pass
        return "dispatch_event+dialog" if dialog_seen["ok"] else "element_click_no_dialog"

    def _has_active_campaign(self, page, start_str: str, end_str: str) -> bool:
        start_ru = datetime.strptime(start_str, "%Y-%m-%d").strftime("%d.%m.%Y")
        end_ru = datetime.strptime(end_str, "%Y-%m-%d").strftime("%d.%m.%Y")
        one_day = start_str == end_str
        try:
            page.wait_for_function(
                """
                ([startRu, endRu, oneDay]) => Array.from(
                    document.querySelectorAll('table.profile-history-table tbody tr')
                ).some(row => {
                    const tds = row.querySelectorAll('td');
                    if (!tds || tds.length < 5) return false;
                    const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
                    const type = norm(tds[1]?.textContent);
                    const start = norm(tds[2]?.textContent);
                    const end = norm(tds[3]?.textContent);
                    if (!type.includes('В рекомендации') || start !== startRu) return false;
                    return oneDay || end === endRu;
                })
                """,
                arg=[start_ru, end_ru, one_day],
                timeout=15_000,
            )
            return True
        except Exception:
            return False

    def _buy_one(self, page, start_str: str, end_str: str) -> dict[str, Any]:
        page.set_default_timeout(60_000)
        group = page.locator(
            "div.control-group",
            has=page.locator("label.control-label", has_text="Вывести в рекомендации"),
        ).first
        try:
            group.wait_for(state="visible", timeout=15_000)
        except Exception:
            return {"ok": False, "error": "Не найден блок «Вывести в рекомендации»"}
        start_input = group.locator("#recommend-start").first
        end_input = group.locator("#recommend-end").first
        button = group.locator("button.order-recommend-btn").first
        error_span = group.locator("span.error").first
        for locator in (start_input, end_input, button):
            try:
                locator.wait_for(state="visible", timeout=10_000)
            except Exception:
                return {"ok": False, "error": "Не найдены поля или кнопка recommend-рекламы"}
        try:
            before_error = (error_span.text_content(timeout=1_000) or "").strip()
        except Exception:
            before_error = ""
        try:
            self._real_dom_click(page, start_input, "recommend-start")
            self._pick_date_from_open_calendar(page, start_str)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось выбрать первую дату: {exc}"}
        if start_str != end_str:
            try:
                self._real_dom_click(page, end_input, "recommend-end")
                self._pick_date_from_open_calendar(page, end_str)
            except Exception as exc:
                return {"ok": False, "error": f"Не удалось выбрать вторую дату: {exc}"}
        else:
            page.wait_for_timeout(800)
        try:
            actual_start = (start_input.input_value(timeout=1_000) or "").strip()
        except Exception:
            actual_start = ""
        try:
            actual_end = (end_input.input_value(timeout=1_000) or "").strip()
        except Exception:
            actual_end = ""
        if actual_start != start_str:
            return {"ok": False, "error": f"Первая дата не применилась: {actual_start!r}"}
        if start_str != end_str and actual_end != end_str:
            return {"ok": False, "error": f"Вторая дата не применилась: {actual_end!r}"}
        page.wait_for_timeout(700)
        try:
            method = self._click_order_and_accept_confirm(page, button)
            self.log.emit(f"[ADS] заказ: click={method}")
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось нажать кнопку заказа: {exc}"}
        try:
            page.wait_for_load_state("networkidle", timeout=5_000)
        except Exception:
            pass
        page.wait_for_timeout(2_500)
        try:
            after_error = (error_span.text_content(timeout=1_000) or "").strip()
        except Exception:
            after_error = ""
        if after_error and after_error != before_error:
            return {"ok": False, "error": after_error}
        if self._has_active_campaign(page, start_str, end_str):
            return {"ok": True, "details": f"campaign_active {start_str}..{end_str}"}
        return {"ok": False, "error": f"После заказа не найдена активная кампания {start_str}..{end_str}"}

    @pyqtSlot()
    def run(self) -> None:
        try:
            if self.account_id <= 0:
                raise ValueError("Не выбран Rulate-аккаунт")
            if not self.project_ids:
                raise ValueError("Не выбраны книги для рекламы")
            start = _parse_iso_date(self.start_date)
            end = _parse_iso_date(self.end_date)
            if start is None or end is None or end < start:
                raise ValueError("Некорректный диапазон дат рекламы")
            days_count = (end - start).days + 1
            account = self.project_store.get_account(self.account_id)
            if not account:
                raise ValueError("Rulate-аккаунт не найден")
            projects = []
            for pid in self.project_ids:
                project = self.project_store.get_project(pid)
                if project and int(project.get("account_id") or 0) == self.account_id:
                    projects.append(project)
            if not projects:
                raise ValueError("У выбранного аккаунта нет подходящих проектов")
            login = str(account.get("login") or "")
            profile_dir = get_shared_profile_dir(self.account_id, login=login)
            ok_count = skipped_count = failed_count = 0
            total_spent = 0.0
            failed_books: list[dict[str, Any]] = []
            total = len(projects)
            self.progress.emit(0)
            with managed_chrome_profile(profile_dir, self.account_id, headless=self.headless) as (_ctx, page):
                page.set_default_timeout(60_000)
                for pos, project in enumerate(projects, start=1):
                    self._check_stop()
                    pid = int(project.get("id") or 0)
                    site_book_id = int(project.get("rulate_book_id") or 0)
                    title = str(project.get("title_ru") or f"Проект {pid}")
                    if site_book_id <= 0:
                        failed_count += 1
                        failed_books.append({"project_id": pid, "title": title, "reason": "Нет Rulate ID"})
                        continue
                    price = estimate_project_ad_price(self.project_store, project)
                    per_day = float(price["price_per_day"])
                    total_price = per_day * days_count
                    if self.project_store.has_overlap_rulate_ad_campaign(
                        pid, start_date=self.start_date, end_date=self.end_date
                    ):
                        skipped_count += 1
                        self.log.emit(f"[ADS] [{pos}/{total}] {title}: пропуск, диапазон уже записан в БД")
                        self.progress.emit(round(pos * 100 / total))
                        continue
                    self.log.emit(
                        f"[ADS] [{pos}/{total}] {title}: {self.start_date}..{self.end_date} | "
                        f"{per_day:.0f} руб/день | ~{total_price:.0f} руб"
                    )
                    try:
                        _perf_goto(page, build_advertising_url(site_book_id), wait_until="domcontentloaded")
                        self._check_stop()
                        result = self._buy_one(page, self.start_date, self.end_date)
                        self._check_stop()
                        if not result.get("ok"):
                            raise RuntimeError(str(result.get("error") or "Не удалось заказать рекламу"))
                        details = str(result.get("details") or "")
                        self.project_store.add_rulate_ad_campaign(
                            project_id=pid,
                            account_id=self.account_id,
                            rulate_book_id=site_book_id,
                            start_date=self.start_date,
                            end_date=self.end_date,
                            days_count=days_count,
                            price_per_day=per_day,
                            total_price=total_price,
                            details=details,
                        )
                        ok_count += 1
                        total_spent += total_price
                        self.log.emit(f"[ADS] [{pos}/{total}] {title}: куплено")
                    except _Stopped:
                        raise
                    except Exception as exc:
                        failed_count += 1
                        reason = str(exc).strip() or exc.__class__.__name__
                        failed_books.append({"project_id": pid, "title": title, "reason": reason})
                        self.log.emit(f"[ADS] [{pos}/{total}] {title}: ошибка: {reason}")
                    self.progress.emit(round(pos * 100 / total))
            self.finished.emit({
                "ok": failed_count == 0,
                "stopped": False,
                "count": total,
                "ok_count": ok_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
                "total_spent": total_spent,
                "failed_books": failed_books,
            })
        except _Stopped as exc:
            self.finished.emit({"ok": True, "stopped": True, "error": str(exc)})
        except Exception:
            self.failed.emit(traceback.format_exc())
