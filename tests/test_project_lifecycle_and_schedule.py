from source_contracts import read_feature_source
from datetime import datetime
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.schedule import parse_rulate_schedule_text


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"
CARD = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"


def _make_project(store: ProjectStore) -> int:
    account_id = store.add_account(login="owner", site_user_id=909)
    project_id = store.add_project(
        rulate_book_id=501,
        rulate_url="https://tl.rulate.ru/book/501",
        title_ru="Книга",
        account_id=account_id,
    )
    store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://101kks.com/book/1.html",
        domain="101kks.com",
        external_book_id="1",
        toc_count=200,
    )
    return project_id


def test_schedule_parser_understands_rulate_russian_dates_and_year_rollover() -> None:
    now = datetime(2026, 8, 15, 3, 0)
    assert parse_rulate_schedule_text("Глава 10 24 августа в 12ч", now=now) == "2026-08-24T12:00"
    assert parse_rulate_schedule_text("31 декабря в 23:30", now=now) == "2026-12-31T23:30"
    assert parse_rulate_schedule_text("24 авг. в 18ч", now=now) == "2026-08-24T18:00"
    assert parse_rulate_schedule_text("2 января в 8ч", now=now) == "2027-01-02T08:00"
    assert parse_rulate_schedule_text("без даты", now=now) == ""


def test_project_store_persists_lifecycle_and_delayed_buffer_metadata(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {
                    "toc_order": 1,
                    "rulate_chapter_id": 11,
                    "chapter_number": 1,
                    "chapter_title": "Глава 1",
                    "chapter_url": "https://tl.rulate.ru/book/501/11",
                },
                {
                    "toc_order": 2,
                    "rulate_chapter_id": 12,
                    "chapter_number": 2,
                    "chapter_title": "Глава 2",
                    "chapter_url": "https://tl.rulate.ru/book/501/12",
                    "is_delayed": True,
                    "scheduled_at": "2026-08-24T12:00",
                    "scheduled_text": "24 августа в 12ч",
                },
            ],
        )
        row = store.list_projects()[0]
        assert row["lifecycle_status"] == "active"
        assert row["source_chapter_count"] == 200
        assert row["rulate_chapter_count"] == 2
        assert row["delayed_chapter_count"] == 1
        assert row["delayed_until"] == "2026-08-24T12:00"

        metadata = store.list_rulate_chapter_metadata(project_id)
        assert metadata[1]["scheduled_at"] == "2026-08-24T12:00"
        assert metadata[1]["scheduled_text"] == "24 августа в 12ч"

        store.set_project_lifecycle_status(project_id, "archive")
        assert store.get_project(project_id)["lifecycle_status"] == "archive"
    finally:
        store.close()


def test_project_ui_exposes_lifecycle_buffer_readiness_and_autorun_only_active() -> None:
    main = read_feature_source(MAIN)
    card = read_feature_source(CARD)
    assert '"Переведено", "Запас", "Готовность"' in main
    assert "_translation_summary" in main
    assert "_delayed_buffer_summary" in main
    assert "_readiness_summary" in main
    assert 'lifecycle != "active"' in main
    assert "project_lifecycle_filter" in main
    assert "lifecycle_status_changed" in card
    status_source = (ROOT / "src/full_cycle_app/projects/ui/card/view_helpers.py").read_text(encoding="utf-8")
    assert "active" in status_source and "Активный" in status_source
    assert "completed" in status_source and "Завершён" in status_source
    assert "archive" in status_source and "Архив" in status_source
    assert 'self.projects_table = QTableView()' in main
    assert 'class ProjectTableModel(QAbstractTableModel)' in main
    assert 'buffer_bar = QProgressBar()' not in main
    assert 'label = f"{days} дн."' in main
    assert 'self._rows.sort(key=_default_project_sort_key)' in main
    assert 'header.setSortIndicatorClearable(True)' in main


def test_delayed_buffer_counts_only_trailing_delayed_chapters(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _make_project(store)
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {
                    "toc_order": 1,
                    "rulate_chapter_id": 21,
                    "chapter_number": 1,
                    "chapter_title": "Глава 1",
                    "chapter_url": "https://tl.rulate.ru/book/501/21",
                    "is_delayed": True,
                    "scheduled_at": "2026-09-30T12:00",
                },
                {
                    "toc_order": 2,
                    "rulate_chapter_id": 22,
                    "chapter_number": 2,
                    "chapter_title": "Глава 2",
                    "chapter_url": "https://tl.rulate.ru/book/501/22",
                },
                {
                    "toc_order": 3,
                    "rulate_chapter_id": 23,
                    "chapter_number": 3,
                    "chapter_title": "Глава 3",
                    "chapter_url": "https://tl.rulate.ru/book/501/23",
                    "is_delayed": True,
                    "scheduled_at": "2026-08-20T12:00",
                },
                {
                    "toc_order": 4,
                    "rulate_chapter_id": 24,
                    "chapter_number": 4,
                    "chapter_title": "Глава 4",
                    "chapter_url": "https://tl.rulate.ru/book/501/24",
                    "is_delayed": True,
                    "scheduled_at": "2026-08-22T12:00",
                },
            ],
        )
        row = store.list_projects()[0]
        assert row["delayed_chapter_count"] == 2
        assert row["delayed_until"] == "2026-08-22T12:00"

        summary = store.get_project_statistics_summary(project_id)
        assert summary["delayed_chapters"] == 2
        assert summary["delayed_until"] == "2026-08-22T12:00"
    finally:
        store.close()


def test_project_card_has_selected_source_toc_action_and_batch_worker_is_persistent() -> None:
    main = read_feature_source(MAIN)
    card = read_feature_source(CARD)
    batch = read_feature_source((ROOT / "src" / "full_cycle_app" / "sources" / "parsers" / "batch_catalog_worker.py"))
    assert 'QPushButton("Собрать оглавление")' in card
    assert "source_toc_requested = pyqtSignal(object)" in card
    assert "_request_selected_source_toc" in card
    assert "SourceCatalogBatchWorker" in main
    assert "persistent Chrome" in main
    assert "Chrome ready" in batch
    assert "for job in group_jobs" in batch
