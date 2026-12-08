from __future__ import annotations

from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.common.performance import PerformanceProfiler
from full_cycle_app.storage.store import ProjectStore


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
PROJECTS = Path("src/full_cycle_app/storage/store.py")


def _store(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    # Создаёт минимальный account/project registry для проверки persisted runtime summary.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="perf", site_user_id=19001, account_url="https://tl.rulate.ru/users/19001")
    project_id = store.add_project(
        rulate_book_id=99001,
        rulate_url="https://tl.rulate.ru/book/99001",
        title_ru="Registry test",
        account_id=account_id,
    )
    store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://example.test/read/1/",
        domain="example.test",
        external_book_id="1",
        toc_count=20,
    )
    return store, account_id, project_id


def test_runtime_summary_tracks_trailing_delayed_chapters(tmp_path: Path) -> None:
    # Проверяет, что delayed buffer считается при записи TOC и затем читается из project registry.
    store, account_id, project_id = _store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {"rulate_chapter_id": 1, "chapter_url": "https://tl.rulate.ru/book/99001/1", "toc_order": 1},
                {
                    "rulate_chapter_id": 2,
                    "chapter_url": "https://tl.rulate.ru/book/99001/2",
                    "toc_order": 2,
                    "is_delayed": True,
                    "scheduled_at": "2026-08-22T06:00:00",
                },
                {
                    "rulate_chapter_id": 3,
                    "chapter_url": "https://tl.rulate.ru/book/99001/3",
                    "toc_order": 3,
                    "is_delayed": True,
                    "scheduled_at": "2026-08-23T06:00:00",
                },
            ],
        )
        row = store.list_projects(account_id)[0]
        assert row["delayed_chapter_count"] == 2
        assert row["delayed_until"] == "2026-08-23T06:00:00"

        store.mark_rulate_chapter_deleted(project_id, 3)
        row = store.get_project_list_row(project_id)
        assert row is not None
        assert row["delayed_chapter_count"] == 1
        assert row["delayed_until"] == "2026-08-22T06:00:00"
    finally:
        store.close()


def test_main_project_projection_does_not_load_prompt_or_scan_rulate_chapters() -> None:
    # Защищает лёгкий main-list query от возврата тяжёлого prompt и повторного aggregate scan rulate_chapters.
    text = read_feature_source(PROJECTS)
    block = text.split("def list_projects", 1)[1].split("def get_project_list_row", 1)[0]
    assert "translation_prompt_text" not in block
    assert "FROM rulate_chapters" not in block
    assert "project_runtime_summary" in block


def test_main_window_uses_incremental_project_row_refresh_for_hot_paths() -> None:
    # Защищает worker hot paths от возврата к полному beginResetModel/list_projects refresh.
    text = read_feature_source(MAIN_WINDOW)
    assert "def _refresh_project_row" in text
    assert "def _queue_project_row_refresh" in text
    assert "def _flush_project_row_refreshes" in text
    assert "self._projects_model.upsert_row(row)" in text
    assert "self._source_refresh_timer.timeout.connect(self._flush_project_row_refreshes)" in text
    publisher = text.split("def _on_publisher_chapter_published", 1)[1].split("def _on_publisher_finished", 1)[0]
    assert "self._refresh_project_row(project_id)" in publisher
    assert "self._reload_projects()" not in publisher


def test_system_metrics_are_batched_and_persisted(tmp_path: Path) -> None:
    # Проверяет runtime sample и его пакетную запись в profiler SQLite без требования живого Chrome.
    profiler = PerformanceProfiler()
    profiler.configure(tmp_path)
    try:
        sample = profiler.sample_system_metrics()
        assert sample["python_threads"] >= 1
        assert "projects_db_mb" in sample
        assert "browser_count" in sample
        session_id = profiler.session_id
        profiler.flush()
        profiler.reset_session()
        saved = profiler.load_session(session_id)
        assert saved["system"]["python_threads"] >= 1
        assert "prep_provider_entries" in saved["system"]
    finally:
        profiler.close()


def test_performance_page_exposes_system_runtime_metrics() -> None:
    # Защищает 5-секундный runtime sampling и отображение RAM/CPU/Chrome/DB/cache на вкладке «Профиль».
    performance_ui = read_feature_source(Path("src/full_cycle_app/ui/performance.py"))
    main = read_feature_source(MAIN_WINDOW)
    assert "self.system_summary = QLabel()" in performance_ui
    assert "browser_rss_mb" in performance_ui
    assert "projects_wal_mb" in performance_ui
    assert "prep_provider_entries" in performance_ui
    assert "self._performance_sample_timer.setInterval(5_000)" in main
    assert "performance_profiler.sample_system_metrics()" in main


def test_runtime_summary_backfills_missing_registry_rows(tmp_path: Path) -> None:
    # Проверяет one-time migration/backfill для уже существующей пользовательской БД.
    store, account_id, project_id = _store(tmp_path)
    store.replace_rulate_chapter_snapshot(
        project_id,
        [
            {"rulate_chapter_id": 11, "chapter_url": "https://tl.rulate.ru/book/99001/11", "toc_order": 1},
            {
                "rulate_chapter_id": 12,
                "chapter_url": "https://tl.rulate.ru/book/99001/12",
                "toc_order": 2,
                "is_delayed": True,
                "scheduled_at": "2026-08-24T06:00:00",
            },
        ],
    )
    with store._lock:
        store._conn.execute("DELETE FROM project_runtime_summary WHERE project_id = ?", (project_id,))
        store._conn.commit()
    db_path = store.db_path
    store.close()

    reopened = ProjectStore(db_path)
    try:
        row = reopened.list_projects(account_id)[0]
        assert row["delayed_chapter_count"] == 1
        assert row["delayed_until"] == "2026-08-24T06:00:00"
    finally:
        reopened.close()
