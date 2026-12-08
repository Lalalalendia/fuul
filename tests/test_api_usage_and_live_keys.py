from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.usage import estimate_translation_usage


CONTROLLER = Path("src/full_cycle_app/translation/controller.py")
DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
SETTINGS = Path("src/full_cycle_app/translation/ui/settings.py")
DIAGNOSTICS = Path("src/full_cycle_app/translation/gemini/utils/run_diagnostics.py")


def _make_project(store: ProjectStore) -> tuple[int, int]:
    account_id = store.add_account(login="usage-owner", site_user_id=9001)
    project_id = store.add_project(
        rulate_book_id=9002,
        rulate_url="https://tl.rulate.ru/book/9002",
        title_ru="Usage test",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=33,
        source_url="https://101kks.com/book/33.html",
        domain="101kks.com",
        external_book_id="33",
        toc_count=10,
    )
    return project_id, source_id


def test_project_api_usage_ledger_is_idempotent_and_aggregates(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id, source_id = _make_project(store)
        usage = {
            "provider_requests": 7,
            "request_attempts": 8,
            "requests_by_key": {"…abcd": 4, "…efgh": 3},
            "requests_by_type": {"translation": 5, "missing_repair": 2},
            "token_totals": {"prompt": 1000, "output": 800, "thought": 200, "total": 2000},
            "tokens_by_key": {
                "…abcd": {"prompt": 600, "output": 400, "thought": 100, "total": 1100},
                "…efgh": {"prompt": 400, "output": 400, "thought": 100, "total": 900},
            },
        }
        first_id = store.record_project_api_usage(
            project_id=project_id,
            project_source_id=source_id,
            session_id="session-1",
            operation="translation",
            model="gemini-test",
            status="completed",
            chapter_count=3,
            api_usage=usage,
        )
        second_id = store.record_project_api_usage(
            project_id=project_id,
            project_source_id=source_id,
            session_id="session-1",
            operation="translation",
            model="gemini-test",
            status="completed",
            chapter_count=3,
            api_usage=usage,
        )
        assert first_id == second_id
        rows = store.list_project_api_usage(project_id)
        assert len(rows) == 1
        assert rows[0]["key_count"] == 2
        assert rows[0]["total_tokens"] == 2000
        summary = store.get_project_api_usage_summary(project_id)
        assert summary["sessions"] == 1
        assert summary["provider_requests"] == 7
        assert summary["input_tokens"] == 1000
        assert summary["output_tokens"] == 800
        assert summary["thought_tokens"] == 200
        assert summary["total_tokens"] == 2000
        assert summary["max_keys_used"] == 2
    finally:
        store.close()


def test_translation_estimator_uses_real_and_missing_chapters(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id, source_id = _make_project(store)
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "1",
                    "chapter_url": "https://example/1",
                    "source_text": "第一章\n\n" + "这是测试文本。" * 300,
                },
                {
                    "chapter_index": 2,
                    "chapter_title": "2",
                    "chapter_url": "https://example/2",
                    "source_text": "第二章\n\n" + "这是另一个测试文本。" * 280,
                },
            ],
        )
        estimate = estimate_translation_usage(store, source_id, [1, 2, 3, 4], project_id=project_id)
        assert estimate["chapter_count"] == 4
        assert estimate["known_chapters"] == 2
        assert estimate["estimated_chapters"] == 2
        assert estimate["input_tokens"] > 0
        assert estimate["output_tokens"] > 0
        assert estimate["base_requests"] >= 4
        assert estimate["planned_requests"] >= estimate["base_requests"]
    finally:
        store.close()


def test_live_key_ui_and_controller_use_existing_engine_live_scale_contract() -> None:
    controller = read_feature_source(CONTROLLER)
    dialogs = read_feature_source(DIALOGS)
    assert "def add_live_api_keys" in controller
    assert '"event": "live_session_capacity_update"' in controller
    assert 'QPushButton("＋ API ключи")' in dialogs
    assert "add_translation_keys_requested" in dialogs


def test_settings_show_live_usage_estimate_and_diagnostics_expose_tokens() -> None:
    settings = read_feature_source(SETTINGS)
    diagnostics = read_feature_source(DIAGNOSTICS)
    assert "usage_estimate" in settings
    assert "estimate_key_capacity" in settings
    assert "format_usage_estimate" in settings
    assert "token_totals" in diagnostics.split("def summary_snapshot", 1)[1].split("def finish", 1)[0]
    assert "tokens_by_key" in diagnostics.split("def summary_snapshot", 1)[1].split("def finish", 1)[0]
