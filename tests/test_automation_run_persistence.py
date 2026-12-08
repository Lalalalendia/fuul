from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _make_project(store: ProjectStore) -> tuple[int, int]:
    account_id = store.add_account(login="auto-owner", site_user_id=99101)
    project_id = store.add_project(
        rulate_book_id=9001,
        rulate_url="https://tl.rulate.ru/book/9001",
        title_ru="Auto Book",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=77,
        source_url="https://101kks.com/book/77.html",
        domain="101kks.com",
        external_book_id="77",
        toc_count=300,
    )
    return project_id, source_id


def test_automation_cursor_only_moves_forward(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id, _source_id = _make_project(store)
        assert store.get_automation_project_state(project_id)["last_auto_chapter_index"] == 0
        store.set_automation_cursor(project_id, 15, rulate_chapter_id=1500)
        store.set_automation_cursor(project_id, 12, rulate_chapter_id=1200)
        state = store.get_automation_project_state(project_id)
        assert state["last_auto_chapter_index"] == 15
        assert state["last_auto_rulate_id"] == 1500
    finally:
        store.close()


def test_automation_run_survives_restart_and_can_resume(tmp_path: Path) -> None:
    db_path = tmp_path / "projects.sqlite3"
    store = ProjectStore(db_path)
    try:
        project_id, source_id = _make_project(store)
        plan = [{
            "project_id": project_id,
            "project_source_id": source_id,
            "source_book_id": 77,
            "account_id": 1,
            "start_index": 21,
            "end_index": 25,
            "chapter_count": 5,
            "status": "pending",
            "stage": "rulate_sync",
        }]
        run_id = store.create_automation_run(plan)
        store.update_automation_run(
            run_id,
            status="paused",
            current_project_id=project_id,
            current_stage="translation_running",
            current_chapter=23,
            last_error="simulated crash",
        )
    finally:
        store.close()

    reopened = ProjectStore(db_path)
    try:
        run = reopened.get_active_automation_run()
        assert run is not None
        assert run["id"] == run_id
        assert run["status"] == "paused"
        assert run["current_stage"] == "translation_running"
        assert run["current_chapter"] == 23
        assert run["plan"][0]["start_index"] == 21
        reopened.finish_automation_run(run_id)
        assert reopened.get_active_automation_run() is None
    finally:
        reopened.close()


def test_glossary_chapter_coverage_is_durable_per_project_source(tmp_path: Path) -> None:
    db_path = tmp_path / "projects.sqlite3"
    store = ProjectStore(db_path)
    try:
        project_id, source_id = _make_project(store)
        assert store.list_glossary_processed_chapter_indexes(project_id, source_id) == set()
        store.mark_glossary_chapters_processed(project_id, source_id, [21, 22, 22, 25])
        assert store.list_glossary_processed_chapter_indexes(project_id, source_id) == {21, 22, 25}
    finally:
        store.close()

    reopened = ProjectStore(db_path)
    try:
        assert reopened.list_glossary_processed_chapter_indexes(project_id, source_id) == {21, 22, 25}
    finally:
        reopened.close()


def test_automation_event_journal_survives_completed_run(tmp_path: Path) -> None:
    db_path = tmp_path / "projects.sqlite3"
    store = ProjectStore(db_path)
    try:
        project_id, source_id = _make_project(store)
        run_id = store.create_automation_run([{
            "project_id": project_id,
            "project_source_id": source_id,
            "start_index": 31,
            "end_index": 32,
            "status": "pending",
            "stage": "rulate_sync",
        }])
        store.append_automation_event(
            run_id,
            project_id=project_id,
            stage="rulate_sync",
            message="TOC sync started",
        )
        store.append_automation_event(
            run_id,
            project_id=project_id,
            stage="publish",
            chapter_index=31,
            message="chapter published",
        )
        store.finish_automation_run(run_id)
    finally:
        store.close()

    reopened = ProjectStore(db_path)
    try:
        runs = reopened.list_automation_runs()
        assert runs[0]["id"] == run_id
        assert runs[0]["status"] == "completed"
        events = reopened.list_automation_events(run_id)
        assert [event["message"] for event in events] == ["TOC sync started", "chapter published"]
        assert events[1]["chapter_index"] == 31
    finally:
        reopened.close()


def test_automation_ui_contracts_are_present() -> None:
    main = read_feature_source(Path("src/full_cycle_app/ui/main_window/window.py"))
    ui = read_feature_source(Path("src/full_cycle_app/automation/ui/window.py"))
    preflight = main.split("def _manual_translation_preflight", 1)[1].split("def _format_auto_ranges", 1)[0]
    assert "Не готовы:" in preflight
    assert "Продолжить без глоссария?" in preflight
    assert 'QPushButton("🤖 Авторежим")' in main
    assert 'QPushButton("📜 Автолог")' in main
    assert "AutoRunLogDialog" in ui
    assert "append_automation_event" in main
    assert '"Последняя авто", "Старт", "Глав"' in ui
    assert "AutoRunReviewDialog" in ui
