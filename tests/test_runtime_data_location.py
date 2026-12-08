from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from full_cycle_app.config import paths


def _reset_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths, "_RUNTIME_ROOT", None)
    monkeypatch.setattr(paths, "_DATA_DIR", None)
    monkeypatch.setattr(paths, "_prepare_mutable_parser_config", lambda _data_dir: None)
    monkeypatch.delenv("FULL_CYCLE_DATA_DIR", raising=False)
    monkeypatch.delenv("FULL_CYCLE_LEGACY_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


def test_frozen_default_migrates_live_state_but_skips_history(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "release" / "FullCycleApp"
    legacy = base / "data"
    legacy.mkdir(parents=True)
    (legacy / "projects.sqlite3").write_bytes(b"legacy-db")
    (legacy / "diagnostics.sqlite3").write_bytes(b"diag-db")
    (legacy / "ui_preferences.json").write_text('{"theme": "dark"}', encoding="utf-8")
    (legacy / "source_parser").mkdir()
    (legacy / "source_parser" / "china_projects.db").write_bytes(b"china")
    (legacy / "gemini" / "projects" / "project_1" / "OEBPS" / "chapters").mkdir(parents=True)
    (legacy / "gemini" / "projects" / "project_1" / "OEBPS" / "chapters" / "chapter_1.html").write_text(
        "live chapter", encoding="utf-8"
    )

    # Historical payload must remain only in the untouched legacy rollback tree.
    (legacy / "db_backups").mkdir()
    (legacy / "db_backups" / "old.zip").write_bytes(b"old-backup")
    (legacy / "db_backup_20260818" / "recovery").mkdir(parents=True)
    (legacy / "db_backup_20260818" / "recovery" / "recovered.sql").write_text("old", encoding="utf-8")
    diag = legacy / "gemini" / "projects" / "project_1" / "diagnostics" / "run-1" / "attempts" / "000001"
    diag.mkdir(parents=True)
    (diag / "response.txt").write_text("huge historical response", encoding="utf-8")
    (legacy / "projects_corrupt_20260818.sqlite3").write_bytes(b"corrupt")

    user_root = tmp_path / "LocalAppData" / "FullCycleApp"
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: user_root)

    data_dir = paths.prepare_runtime_environment()

    assert data_dir == user_root / "data"
    assert (data_dir / "projects.sqlite3").read_bytes() == b"legacy-db"
    assert (data_dir / "diagnostics.sqlite3").read_bytes() == b"diag-db"
    assert (data_dir / "source_parser" / "china_projects.db").read_bytes() == b"china"
    assert (data_dir / "gemini" / "projects" / "project_1" / "OEBPS" / "chapters" / "chapter_1.html").is_file()
    assert not (data_dir / "db_backups").exists()
    assert not (data_dir / "db_backup_20260818").exists()
    assert not (data_dir / "gemini" / "projects" / "project_1" / "diagnostics").exists()
    assert not (data_dir / "projects_corrupt_20260818.sqlite3").exists()
    assert (data_dir / ".data_migration.json").is_file()

    # Copy-only migration keeps the old tree intact as rollback/history storage.
    assert (legacy / "db_backups" / "old.zip").is_file()
    assert (diag / "response.txt").is_file()

    # A later release keeps already-migrated user state instead of recopying legacy.
    (data_dir / "projects.sqlite3").write_bytes(b"new-state")
    (legacy / "projects.sqlite3").write_bytes(b"stale-legacy")
    monkeypatch.setattr(paths, "_RUNTIME_ROOT", None)
    monkeypatch.setattr(paths, "_DATA_DIR", None)
    second = paths.prepare_runtime_environment()
    assert second == data_dir
    assert (second / "projects.sqlite3").read_bytes() == b"new-state"


def test_frozen_dist_build_reuses_repository_data_in_place(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    repo = tmp_path / "full_cycle_app"
    base = repo / "dist" / "FullCycleApp"
    base.mkdir(parents=True)
    repo_data = repo / "data"
    repo_data.mkdir()
    (repo_data / "projects.sqlite3").write_bytes(b"repo-live-data")

    user_root = tmp_path / "LocalAppData" / "FullCycleApp"
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: user_root)

    data_dir = paths.prepare_runtime_environment()

    assert data_dir == repo_data
    assert paths.runtime_root_dir() == repo
    assert (data_dir / "projects.sqlite3").read_bytes() == b"repo-live-data"
    assert not user_root.exists()


def test_frozen_dist_without_live_repo_data_still_uses_user_storage(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    repo = tmp_path / "full_cycle_app"
    base = repo / "dist" / "FullCycleApp"
    base.mkdir(parents=True)
    user_root = tmp_path / "LocalAppData" / "FullCycleApp"

    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: user_root)

    data_dir = paths.prepare_runtime_environment()
    assert data_dir == user_root / "data"


def test_insufficient_space_skips_copy_and_uses_legacy_in_place(monkeypatch, tmp_path, capsys):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "release" / "FullCycleApp"
    legacy = base / "data"
    legacy.mkdir(parents=True)
    (legacy / "projects.sqlite3").write_bytes(b"x" * 1024)

    user_root = tmp_path / "LocalAppData" / "FullCycleApp"
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: user_root)

    real_usage = shutil.disk_usage

    def _tiny_disk(path):
        usage = real_usage(path)
        return shutil._ntuple_diskusage(usage.total, usage.used, 1)

    monkeypatch.setattr(paths.shutil, "disk_usage", _tiny_disk)

    data_dir = paths.prepare_runtime_environment()
    output = capsys.readouterr().out

    assert data_dir == legacy.resolve()
    assert "[DATA-MIGRATION SKIP] insufficient space" in output
    assert "using legacy data in place" in output
    assert not (user_root / "data" / "projects.sqlite3").exists()
    assert not list(user_root.glob(".data.migrating-*"))


def test_stale_migration_stage_is_removed_before_copy(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    source = tmp_path / "legacy" / "data"
    target = tmp_path / "user" / "data"
    source.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    (source / "projects.sqlite3").write_bytes(b"db")
    stale = target.parent / ".data.migrating-99999"
    stale.mkdir()
    (stale / "partial.bin").write_bytes(b"partial")

    paths._copy_legacy_data_atomic(source, target)

    assert (target / "projects.sqlite3").read_bytes() == b"db"
    assert not stale.exists()


def test_portable_flag_keeps_data_beside_executable(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "FullCycleApp"
    base.mkdir()
    (base / "portable.flag").write_text("", encoding="utf-8")
    (base / "data").mkdir()
    (base / "data" / "projects.sqlite3").write_bytes(b"portable")

    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: tmp_path / "should-not-be-used")

    data_dir = paths.prepare_runtime_environment()

    assert data_dir == base / "data"
    assert (data_dir / "projects.sqlite3").read_bytes() == b"portable"


def test_explicit_data_dir_wins_over_portable_flag(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "FullCycleApp"
    base.mkdir()
    (base / "portable.flag").write_text("", encoding="utf-8")
    explicit = tmp_path / "CustomState" / "data"
    monkeypatch.setenv("FULL_CYCLE_DATA_DIR", str(explicit))
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)

    data_dir = paths.prepare_runtime_environment()

    assert data_dir == explicit.resolve()
    assert paths.runtime_root_dir() == explicit.resolve().parent


def test_explicit_data_dir_rejects_ambiguous_non_data_folder(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    monkeypatch.setenv("FULL_CYCLE_DATA_DIR", str(tmp_path / "CustomState"))

    with pytest.raises(ValueError, match="каталог с именем 'data'"):
        paths.app_data_dir()


def test_manual_import_finds_data_when_user_selects_old_program_folder(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    old_program = tmp_path / "OldFullCycleApp"
    old_data = old_program / "data"
    old_data.mkdir(parents=True)
    (old_data / "projects.sqlite3").write_bytes(b"old-projects")
    (old_data / "source_parser").mkdir()
    (old_data / "source_parser" / "china_projects.db").write_bytes(b"old-source")
    (old_data / "db_backups").mkdir()
    (old_data / "db_backups" / "huge.zip").write_bytes(b"history")

    resolved = paths.find_legacy_data_dir(old_program)
    info = paths.inspect_legacy_program_folder(old_program)

    assert resolved == old_data.resolve()
    assert info["source_data_dir"] == old_data.resolve()
    assert info["markers"]["projects_db"] is True
    assert info["markers"]["source_db"] is True
    assert info["skipped_files"] == 1


def test_manual_import_can_find_data_inside_wrapped_old_release(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    archive = tmp_path / "OldVersions"
    old_data = archive / "FullCycleApp-2026-08" / "FullCycleApp" / "data"
    old_data.mkdir(parents=True)
    (old_data / "projects.sqlite3").write_bytes(b"db")

    assert paths.find_legacy_data_dir(archive) == old_data.resolve()


def test_manual_import_is_staged_and_applied_only_on_next_prepare(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "FullCycleApp"
    base.mkdir()
    (base / "portable.flag").write_text("", encoding="utf-8")
    current = base / "data"
    current.mkdir()
    (current / "projects.sqlite3").write_bytes(b"current")
    (current / "ui_preferences.json").write_text('{"current": true}', encoding="utf-8")

    old_program = tmp_path / "OldProgram"
    old_data = old_program / "data"
    old_data.mkdir(parents=True)
    (old_data / "projects.sqlite3").write_bytes(b"legacy")
    (old_data / "ui_preferences.json").write_text('{"legacy": true}', encoding="utf-8")
    (old_data / "db_backups").mkdir()
    (old_data / "db_backups" / "old.zip").write_bytes(b"do-not-copy")

    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: tmp_path / "unused")

    # Establish runtime globals like a running application.
    assert paths.prepare_runtime_environment() == current
    staged = paths.stage_legacy_program_import(old_program)
    assert Path(staged["stage"]).is_dir()
    assert (current / "projects.sqlite3").read_bytes() == b"current"
    assert paths.pending_legacy_import_info() is not None

    # Simulate application restart.
    monkeypatch.setattr(paths, "_RUNTIME_ROOT", None)
    monkeypatch.setattr(paths, "_DATA_DIR", None)
    imported = paths.prepare_runtime_environment()

    assert imported == current
    assert (current / "projects.sqlite3").read_bytes() == b"legacy"
    assert (current / "ui_preferences.json").read_text(encoding="utf-8") == '{"legacy": true}'
    assert not (current / "db_backups").exists()
    rollback_dirs = list(base.glob("data_before_legacy_import_*"))
    assert len(rollback_dirs) == 1
    assert (rollback_dirs[0] / "projects.sqlite3").read_bytes() == b"current"
    result = paths.last_manual_import_result()
    assert result and result["applied"] is True
    assert result["rollback"] == str(rollback_dirs[0])
    assert paths.pending_legacy_import_info() is None


def test_manual_import_rejects_current_data_folder(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    base = tmp_path / "FullCycleApp"
    base.mkdir()
    (base / "portable.flag").write_text("", encoding="utf-8")
    data = base / "data"
    data.mkdir()
    (data / "projects.sqlite3").write_bytes(b"db")
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    paths.prepare_runtime_environment()

    with pytest.raises(ValueError, match="саму в себя"):
        paths.stage_legacy_program_import(data)


def test_automatic_migration_no_longer_guesses_arbitrary_sibling_release(monkeypatch, tmp_path):
    _reset_runtime(monkeypatch, tmp_path)
    releases = tmp_path / "releases"
    base = releases / "FullCycleApp-new"
    base.mkdir(parents=True)
    stale_data = releases / "FullCycleApp-old" / "data"
    stale_data.mkdir(parents=True)
    (stale_data / "projects.sqlite3").write_bytes(b"stale")

    target_root = tmp_path / "LocalAppData" / "FullCycleApp"
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "app_base_dir", lambda: base)
    monkeypatch.setattr(paths, "_fallback_runtime_root", lambda: target_root)

    data_dir = paths.prepare_runtime_environment()

    assert data_dir == target_root / "data"
    assert not (data_dir / "projects.sqlite3").exists()
