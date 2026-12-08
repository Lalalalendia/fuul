from __future__ import annotations

from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate import statistics as statistics_module


WORKER = Path("src/full_cycle_app/publishing/worker.py")
CONTROLLER = Path("src/full_cycle_app/publishing/controller.py")


class _Page:
    def __init__(self) -> None:
        # Stores selectors requested by the statistics helper.
        self.waited: list[tuple[str, int]] = []

    def wait_for_selector(self, selector: str, *, timeout: int):
        # Records selector waits without requiring a real browser.
        self.waited.append((str(selector), int(timeout)))
        return object()


def _make_project(store: ProjectStore) -> int:
    # Creates one Rulate-linked project for persistence checks.
    account_id = store.add_account(login="post-publish-stats", site_user_id=500)
    return store.add_project(
        rulate_book_id=777,
        rulate_url="https://tl.rulate.ru/book/777",
        title_ru="Stats after publish",
        account_id=account_id,
    )


def test_collect_snapshot_reuses_current_authorized_page(monkeypatch) -> None:
    # Verifies the post-publish helper navigates the existing page to /stat and parses one selected period.
    page = _Page()
    calls: list[tuple] = []
    monkeypatch.setattr(
        statistics_module,
        "_perf_goto",
        lambda current_page, url, **kwargs: calls.append((current_page, str(url), dict(kwargs))),
    )
    monkeypatch.setattr(
        statistics_module,
        "_switch_stat_period",
        lambda current_page, value, label: calls.append(("period", current_page, str(value), str(label))),
    )
    monkeypatch.setattr(
        statistics_module,
        "_parse_stat_rows_safe",
        lambda current_page: [{"date": "2026-08-20", "views": 10}],
    )

    snapshot = statistics_module.collect_rulate_stats_snapshot(
        page,
        777,
        needs_full_history=False,
    )

    assert calls[0][0] is page
    assert calls[0][1].endswith("/book/777/stat")
    assert calls[1] == ("period", page, "2", "Месяц")
    assert page.waited == [("#stat-table", 7000)]
    assert snapshot["period_label"] == "Месяц"
    assert snapshot["full_history"] is False
    assert snapshot["rows"][0]["views"] == 10


def test_persist_snapshot_uses_same_statistics_storage_rules(tmp_path) -> None:
    # Verifies post-publish statistics update daily rows, sync state and first full-history registration date.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        result = statistics_module.persist_rulate_stats_snapshot(
            store,
            project_id,
            {
                "full_history": True,
                "period_label": "Всё время",
                "rows": [
                    {"date": "2026-08-20", "views": 20, "income": 3.5},
                    {"date": "2026-08-01", "views": 5, "income": 1.0},
                ],
            },
        )

        assert result["saved"] == 2
        assert result["oldest_date"] == "2026-08-01"
        assert store.rulate_stats_needs_full_history(project_id) is False
        saved = store.list_rulate_daily_stats(project_id)
        assert [row["stat_date"] for row in saved] == ["2026-08-20", "2026-08-01"]
        assert str(store.get_project(project_id).get("rulate_registered_at") or "").startswith("2026-08-01")
    finally:
        store.close()


def test_visual_uploader_collects_statistics_after_final_toc_snapshot() -> None:
    # Locks the required browser order: publish queue, fresh TOC snapshot, then book statistics on the same page.
    text = WORKER.read_text(encoding="utf-8")
    toc_pos = text.rfind("snapshot = collect_rulate_book_page_snapshot(page)")
    stats_pos = text.rfind("stats_snapshot = collect_rulate_stats_snapshot(")
    assert toc_pos >= 0
    assert stats_pos > toc_pos
    assert "self.final_stats_snapshot = dict(stats_snapshot)" in text
    assert "Перехожу в статистику книги Rulate" in text


def test_publisher_persists_post_publish_statistics_before_terminal_summary() -> None:
    # Verifies the controller durably stores the worker snapshot before emitting the publish summary.
    text = CONTROLLER.read_text(encoding="utf-8")
    persist_pos = text.index("persist_rulate_stats_snapshot(")
    summary_pos = text.index('"stats_synced": stats_synced')
    emit_pos = text.index("self.finished.emit(summary)")
    assert persist_pos < summary_pos < emit_pos
    assert "stats_needs_full_history=self.project_store.rulate_stats_needs_full_history" in text
