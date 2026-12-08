from __future__ import annotations

import json
from pathlib import Path

from full_cycle_app.browser import runtime as browser_runtime


ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "src" / "full_cycle_app" / "publishing" / "controller.py"
WORKER = ROOT / "src" / "full_cycle_app" / "publishing" / "worker.py"


def test_chrome_crash_marker_is_normalized_before_profile_launch(tmp_path: Path) -> None:
    # Проверяет удаление stale crash-state без потери остальных Chrome preferences.
    preferences = tmp_path / "profile" / "Default" / "Preferences"
    preferences.parent.mkdir(parents=True)
    preferences.write_text(
        json.dumps(
            {
                "profile": {"exit_type": "Crashed", "exited_cleanly": False, "name": "Person 1"},
                "download": {"default_directory": "D:/Books"},
            }
        ),
        encoding="utf-8",
    )

    assert browser_runtime._mark_chrome_profile_clean(preferences.parents[1]) is True
    payload = json.loads(preferences.read_text(encoding="utf-8"))
    assert payload["profile"]["exit_type"] == "Normal"
    assert payload["profile"]["exited_cleanly"] is True
    assert payload["profile"]["name"] == "Person 1"
    assert payload["download"]["default_directory"] == "D:/Books"
    assert browser_runtime._mark_chrome_profile_clean(preferences.parents[1]) is False


def test_managed_chrome_args_suppress_crash_restore_ui() -> None:
    # Проверяет обязательные startup-флаги для app-owned Chrome независимо от caller args.
    args = browser_runtime._chrome_launch_args(["--custom-test-flag"])
    assert "--custom-test-flag" in args
    assert "--disable-session-crashed-bubble" in args
    assert "--no-first-run" in args
    assert "--no-default-browser-check" in args
    assert "--disable-search-engine-choice-screen" in args
    assert len(args) == len(set(args))


def test_publish_path_does_not_block_on_network_cover_refresh() -> None:
    # Фиксирует быстрый publish preflight: реклама берётся из локальной БД без HTTP cover sweep.
    controller = CONTROLLER.read_text(encoding="utf-8")
    worker = WORKER.read_text(encoding="utf-8")
    assert "list_ad_projects(" in controller
    assert "ads_requested = any(" in controller
    assert "list_ad_cover_candidates(" not in controller
    assert "refresh_ad_pool_covers" not in worker
    assert "Проверяю обложки рекламного пула" not in worker
    assert "Рекламный пул готов из локальной БД" in worker
