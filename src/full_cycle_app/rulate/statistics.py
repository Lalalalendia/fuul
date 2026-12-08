from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.statistics", **kwargs)

import traceback
from typing import Any

try:
    from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
except ImportError:  # pragma: no cover - allows storage/parser tests without GUI runtime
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
from full_cycle_app.rulate.members import collect_rulate_members_snapshot
from full_cycle_app.browser.profiles import get_shared_profile_dir


def build_stat_url(rulate_book_id: int) -> str:
    return f"{BASE_URL}/book/{int(rulate_book_id)}/stat"


def choose_stats_period(*, needs_full_history: bool, force_full_history: bool = False) -> tuple[str, str, bool]:
    """Return the single Rulate period that should be fetched for this sync.

    The all-time table already contains the daily rows needed to calculate
    today/7d/30d locally, so a first sync must not fetch ``Month`` first.
    Later refreshes fetch only ``Month`` to pick up recent corrections.
    """
    if bool(force_full_history) or bool(needs_full_history):
        return ("0", "Всё время", True)
    return ("2", "Месяц", False)




def prioritize_projects_by_last_stat_date(
    projects: list[dict[str, Any]],
    last_date_by_project: dict[int, str],
) -> list[dict[str, Any]]:
    """Return statistics sync order from stalest to freshest.

    Projects with no saved daily statistics are always first. Projects that
    do have statistics follow by their newest stored ``stat_date`` ascending
    (oldest first). Ties preserve the caller's original selection order.
    """
    indexed = list(enumerate(projects or []))

    def key(item: tuple[int, dict[str, Any]]) -> tuple[int, str, int]:
        original_pos, project = item
        pid = int(project.get("id") or 0)
        last_date = str(last_date_by_project.get(pid) or "").strip()
        if not last_date:
            return (0, "", original_pos)
        return (1, last_date, original_pos)

    return [project for _idx, project in sorted(indexed, key=key)]


def _parse_stat_rows(page) -> list[dict[str, Any]]:
    """Battle-tested Rulate #stat-table parser ported from the legacy statistics worker."""
    rows = page.evaluate(
        r"""
() => {
  function toInt(s){
    s = (s || "").replace(/\u00a0/g, " ").trim();
    if(!s) return 0;
    s = s.replace(/\s+/g, "");
    s = s.replace(/[^\d\-]/g, "");
    if(!s || s === "-") return 0;
    return parseInt(s, 10) || 0;
  }
  function toFloat(s){
    s = (s || "").replace(/\u00a0/g, " ").trim();
    if(!s) return 0.0;
    s = s.replace(/[^\d\.,\-]/g, "");
    if(!s || s === "-") return 0.0;
    if (s.includes(",") && s.includes(".")) s = s.replace(/,/g, "");
    else if (s.includes(",") && !s.includes(".")) s = s.replace(/,/g, ".");
    const v = parseFloat(s);
    return Number.isFinite(v) ? v : 0.0;
  }
  const table = document.querySelector("#stat-table");
  if (!table) return [];
  const out = [];
  for (const tr of Array.from(table.querySelectorAll("tbody tr"))) {
    const tds = Array.from(tr.querySelectorAll("td")).map(td => (td.textContent || "").trim());
    if (tds.length < 10) continue;
    const statDate = tds[0];
    if (!/^\d{4}-\d{2}-\d{2}$/.test(statDate)) continue;
    out.push({
      date: statDate,
      views: toInt(tds[1]),
      likes: toInt(tds[2]),
      thanks: toInt(tds[3]),
      bookmarks: toInt(tds[4]),
      income: toFloat(tds[5]),
      author_support: toFloat(tds[6]),
      purchases: toInt(tds[7]),
      subscriptions: toInt(tds[8]),
      audio: toInt(tds[9]),
    });
  }
  return out;
}
"""
    )
    return [dict(row) for row in (rows or []) if isinstance(row, dict)]


def _parse_stat_rows_safe(page, *, attempts: int = 4, delay_ms: int = 350) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for _attempt in range(1, max(1, int(attempts)) + 1):
        for selector in ("#stat-table", "#stat-table tbody tr"):
            try:
                page.wait_for_selector(selector, timeout=5_000)
            except Exception:
                pass
        try:
            return _parse_stat_rows(page)
        except Exception as exc:
            last_error = exc
            message = str(exc)
            if "Execution context was destroyed" in message or "Cannot find context" in message:
                try:
                    page.wait_for_timeout(delay_ms)
                except Exception:
                    pass
                continue
            raise
    if last_error is not None:
        raise last_error
    return []


def _switch_stat_period(page, period_value: str, label_text: str) -> None:
    """Use the same two selectors as the legacy worker: button value first, visible label second."""
    clicked = False
    try:
        button = page.locator(f'button[name="period"][value="{period_value}"]').first
        if button.count() > 0:
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=3_000):
                    button.click(timeout=1_500)
            except Exception:
                button.click(timeout=1_500)
            clicked = True
    except Exception:
        pass
    if not clicked:
        try:
            button = page.get_by_text(label_text, exact=True).first
            if button.count() > 0:
                try:
                    with page.expect_navigation(wait_until="domcontentloaded", timeout=3_000):
                        button.click(timeout=1_500)
                except Exception:
                    button.click(timeout=1_500)
                clicked = True
        except Exception:
            pass
    try:
        page.wait_for_load_state("domcontentloaded", timeout=5_000)
    except Exception:
        pass
    try:
        page.wait_for_timeout(500)
    except Exception:
        pass
    try:
        page.wait_for_selector("#stat-table", timeout=5_000)
    except Exception:
        pass


def collect_rulate_stats_snapshot(
    page,
    rulate_book_id: int,
    *,
    needs_full_history: bool,
    force_full_history: bool = False,
) -> dict[str, Any]:
    # Collects one statistics snapshot on an already-authorized Rulate page without opening another Chrome session.
    site_book_id = int(rulate_book_id or 0)
    if site_book_id <= 0:
        raise ValueError("Некорректный ID Rulate")
    period_value, period_label, full_history = choose_stats_period(
        needs_full_history=bool(needs_full_history),
        force_full_history=bool(force_full_history),
    )
    _perf_goto(page, build_stat_url(site_book_id), wait_until="domcontentloaded")
    try:
        page.wait_for_selector("#stat-table", timeout=7_000)
    except Exception as exc:
        raise RuntimeError("На странице Rulate не найдена таблица #stat-table; проверьте авторизацию") from exc
    _switch_stat_period(page, period_value, period_label)
    rows = _parse_stat_rows_safe(page)
    return {
        "rows": rows,
        "full_history": bool(full_history),
        "period_value": str(period_value),
        "period_label": str(period_label),
    }


def persist_rulate_stats_snapshot(
    project_store: ProjectStore,
    project_id: int,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    # Persists a collected statistics snapshot using the same durable rules for manual, full-sync and post-publish flows.
    pid = int(project_id or 0)
    if pid <= 0:
        raise ValueError("Некорректный project_id")
    data = dict(snapshot or {})
    rows = [dict(row) for row in (data.get("rows") or []) if isinstance(row, dict)]
    full_history = bool(data.get("full_history"))
    saved = project_store.save_rulate_daily_stats(pid, rows)
    oldest = ""
    registered_at_error = ""
    if full_history and rows:
        oldest = min(
            (str(item.get("date") or "") for item in rows if str(item.get("date") or "")),
            default="",
        )
        if oldest:
            try:
                project_store.update_project_rulate_registered_at(pid, oldest)
            except Exception as exc:
                registered_at_error = str(exc).strip() or exc.__class__.__name__
    project_store.mark_rulate_stats_sync(pid, full_history=full_history, error="")
    return {
        "saved": int(saved),
        "full_history": full_history,
        "oldest_date": oldest,
        "registered_at_error": registered_at_error,
        "period_label": str(data.get("period_label") or ""),
    }


class RulateStatsSyncWorker(QObject):
    """Collect daily sales/traffic statistics for projects belonging to one Rulate account."""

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
        force_full_history: bool = False,
        headless: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.project_store = project_store
        self.account_id = int(account_id or 0)
        self.project_ids = [int(value) for value in project_ids if int(value or 0) > 0]
        self.force_full_history = bool(force_full_history)
        self.headless = bool(headless)
        self._stop = False

    @pyqtSlot()
    def stop(self) -> None:
        self._stop = True

    @pyqtSlot()
    def run(self) -> None:
        try:
            if self.account_id <= 0:
                raise ValueError("Не выбран Rulate-аккаунт")
            account = self.project_store.get_account(self.account_id)
            if not account:
                raise ValueError("Rulate-аккаунт не найден")
            # One SQL query loads all selected projects together with their
            # newest statistics date and full-history state. The previous code
            # performed get_project + last-date queries for every selected book.
            projects = self.project_store.get_rulate_stats_sync_plan(self.account_id, self.project_ids)
            if not projects:
                self.finished.emit({"ok": True, "updated": 0, "errors": 0, "members_updated": 0, "member_errors": 0, "stopped": False})
                return

            # Network work is intentionally scheduled by data staleness, not
            # by table/project order: never-synced books first, then the book
            # with the oldest saved daily row, and freshest books last.
            last_date_by_project = {
                int(project.get("id") or 0): str(project.get("last_stat_date") or "")
                for project in projects
            }
            projects = prioritize_projects_by_last_stat_date(projects, last_date_by_project)

            missing_dates = sum(1 for project in projects if not last_date_by_project.get(int(project.get("id") or 0)))
            dated = [
                last_date_by_project.get(int(project.get("id") or 0), "")
                for project in projects
                if last_date_by_project.get(int(project.get("id") or 0), "")
            ]
            if dated:
                self.log.emit(
                    f"[STATS] Приоритет очереди: без данных={missing_dates}; "
                    f"затем от {min(dated)} к {max(dated)}"
                )
            elif missing_dates:
                self.log.emit(f"[STATS] Приоритет очереди: без данных={missing_dates}")

            login = str(account.get("login") or "")
            profile_dir = get_shared_profile_dir(self.account_id, login=login)
            updated = 0
            errors = 0
            members_updated = 0
            member_errors = 0
            total = len(projects)
            self.progress.emit(0)

            with managed_chrome_profile(profile_dir, self.account_id, headless=self.headless) as (_ctx, page):
                page.set_default_timeout(60_000)
                for pos, project in enumerate(projects, start=1):
                    if self._stop:
                        self.finished.emit({"ok": False, "updated": updated, "errors": errors, "members_updated": members_updated, "member_errors": member_errors, "stopped": True})
                        return
                    pid = int(project.get("id") or 0)
                    site_book_id = int(project.get("rulate_book_id") or 0)
                    title = str(project.get("title_ru") or f"Проект {pid}")
                    if site_book_id <= 0:
                        errors += 1
                        member_errors += 1
                        self.project_store.mark_rulate_stats_sync(pid, error="Некорректный ID Rulate")
                        self.project_store.mark_rulate_team_sync(pid, error="Некорректный ID Rulate")
                        self.progress.emit(min(100, round(pos * 100 / total)))
                        continue
                    need_full = not bool(int(project.get("full_history_synced") or 0))
                    mode_text = "полная история" if bool(self.force_full_history or need_full) else "последний месяц"
                    self.log.emit(
                        f"[STATS] {title}: открываю /book/{site_book_id}/stat | режим={mode_text}"
                    )
                    try:
                        snapshot = collect_rulate_stats_snapshot(
                            page,
                            site_book_id,
                            needs_full_history=need_full,
                            force_full_history=self.force_full_history,
                        )
                        if self._stop:
                            self.finished.emit({"ok": False, "updated": updated, "errors": errors, "members_updated": members_updated, "member_errors": member_errors, "stopped": True})
                            return
                        persisted = persist_rulate_stats_snapshot(self.project_store, pid, snapshot)
                        saved = int(persisted.get("saved") or 0)
                        registered_at_error = str(persisted.get("registered_at_error") or "")
                        if registered_at_error:
                            self.log.emit(f"[STATS] {title}: дата регистрации не сохранена: {registered_at_error}")
                        updated += 1
                        self.log.emit(f"[STATS] {title}: сохранено строк={saved} | режим={mode_text}")
                    except Exception as exc:
                        errors += 1
                        message = str(exc).strip() or exc.__class__.__name__
                        self.project_store.mark_rulate_stats_sync(pid, error=message)
                        self.log.emit(f"[STATS] {title}: ошибка: {message}")

                    # The same authorized Chrome page now visits /members. Team
                    # collection is independent from sales statistics: a layout
                    # failure on one endpoint must not discard the other result.
                    self.log.emit(f"[MEMBERS] {title}: открываю /book/{site_book_id}/members")
                    try:
                        members = collect_rulate_members_snapshot(page, site_book_id)
                        if self._stop:
                            self.finished.emit({"ok": False, "updated": updated, "errors": errors, "members_updated": members_updated, "member_errors": member_errors, "stopped": True})
                            return
                        team = self.project_store.save_rulate_book_team_snapshot(pid, members)
                        members_updated += 1
                        created_text = "новый снимок" if bool(team.get("created")) else "без изменений"
                        self.log.emit(
                            f"[MEMBERS] {title}: участников={int(team.get('member_count') or 0)} | "
                            f"доли={float(team.get('known_share_total') or 0):g}% | "
                            f"неизвестно={int(team.get('unknown_share_count') or 0)} | {created_text}"
                        )
                    except Exception as exc:
                        member_errors += 1
                        message = str(exc).strip() or exc.__class__.__name__
                        self.project_store.mark_rulate_team_sync(pid, error=message)
                        self.log.emit(f"[MEMBERS] {title}: ошибка: {message}")
                    self.progress.emit(min(100, round(pos * 100 / total)))

            self.finished.emit({
                "ok": errors == 0 and member_errors == 0,
                "updated": updated,
                "errors": errors,
                "members_updated": members_updated,
                "member_errors": member_errors,
                "stopped": False,
            })
        except Exception:
            self.failed.emit(traceback.format_exc())
