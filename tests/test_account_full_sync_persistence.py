from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def test_account_full_sync_run_survives_restart(tmp_path: Path):
    db_path = tmp_path / "projects.sqlite3"
    store = ProjectStore(db_path)
    try:
        account_id = store.add_account(login="owner", site_user_id=1234)
        options = {
            "lifecycles": ["active", "completed"],
            "stages": ["books", "rulate", "sources", "source_toc", "stats"],
            "force": False,
        }
        run_id = store.create_account_full_sync_run(account_id, options)
        store.update_account_full_sync_run(
            run_id,
            status="paused",
            current_stage="sources",
            stage_index=2,
            last_error="simulated stop",
        )
        store.log_account_full_sync_event(run_id, stage="sources", message="checkpoint")
    finally:
        store.close()

    reopened = ProjectStore(db_path)
    try:
        run = reopened.get_pending_account_full_sync_run()
        assert run is not None
        assert run["id"] == run_id
        assert run["current_stage"] == "sources"
        assert run["stage_index"] == 2
        assert run["options"]["stages"][-1] == "stats"
        events = reopened.list_account_full_sync_events(run_id)
        assert events[-1]["message"] == "checkpoint"
        reopened.update_account_full_sync_run(run_id, status="completed", finished=True)
        assert reopened.get_pending_account_full_sync_run() is None
    finally:
        reopened.close()
