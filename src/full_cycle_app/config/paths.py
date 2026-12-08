from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path


_RUNTIME_ROOT: Path | None = None
_DATA_DIR: Path | None = None

_DATA_DIR_ENV = "FULL_CYCLE_DATA_DIR"
_LEGACY_DATA_DIR_ENV = "FULL_CYCLE_LEGACY_DATA_DIR"
_PORTABLE_FLAG = "portable.flag"
_MIGRATION_MARKER = ".data_migration.json"
_MIGRATION_MIN_FREE_MARGIN = 64 * 1024 * 1024
_MIGRATION_FREE_MARGIN_RATIO = 0.05
_LEGACY_IMPORT_PENDING = ".legacy_import_pending.json"
_LEGACY_IMPORT_STAGE_PREFIX = ".legacy-import-stage-"


class DataMigrationInsufficientSpace(RuntimeError):
    def __init__(self, *, required_bytes: int, free_bytes: int, source: Path, target: Path):
        self.required_bytes = int(required_bytes)
        self.free_bytes = int(free_bytes)
        self.source = Path(source)
        self.target = Path(target)
        super().__init__(
            "Недостаточно места для миграции данных: "
            f"нужно {_format_bytes(self.required_bytes)}, "
            f"свободно {_format_bytes(self.free_bytes)}"
        )


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_base_dir() -> Path:
    """Directory containing the executable (or repository root in development)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    # .../src/full_cycle_app/config/paths.py -> repository root
    return Path(__file__).resolve().parents[3]


def _fallback_runtime_root() -> Path:
    if os.name == "nt":
        local = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if local:
            return Path(local) / "FullCycleApp"
    return Path.home() / ".full_cycle_app"


def _explicit_data_dir() -> Path | None:
    raw = str(os.environ.get(_DATA_DIR_ENV) or "").strip()
    if not raw:
        return None
    path = Path(os.path.expandvars(raw)).expanduser()
    try:
        path = path.resolve()
    except OSError:
        path = path.absolute()
    # Some legacy modules still resolve writable state as Path.cwd() / "data".
    # Keep the override strict instead of silently splitting state across two folders.
    if path.name.casefold() != "data":
        raise ValueError(
            f"{_DATA_DIR_ENV} должен указывать на каталог с именем 'data' "
            f"(например D:\\FullCycleAppState\\data), получено: {path}"
        )
    return path



def _format_bytes(value: int) -> str:
    size = float(max(0, int(value)))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            break
        size /= 1024.0
    if unit == "B":
        return f"{int(size)} {unit}"
    return f"{size:.1f} {unit}"


def _looks_like_live_data(path: Path) -> bool:
    """Conservative check that a folder is an actual FullCycleApp data root."""
    preferred = (
        path / "projects.sqlite3",
        path / "source_parser" / "china_projects.db",
        path / "gemini" / "settings.json",
        path / "gemini" / "rpd_ledger.sqlite3",
    )
    for candidate in preferred:
        try:
            if candidate.is_file():
                return True
        except OSError:
            continue
    return False


def _select_runtime_paths(base: Path) -> tuple[Path, Path, str]:
    explicit = _explicit_data_dir()
    if explicit is not None:
        return explicit.parent, explicit, "env"

    if (base / _PORTABLE_FLAG).is_file():
        return base, base / "data", "portable"

    if is_frozen():
        root = _fallback_runtime_root()
        user_data = root / "data"

        # Once normal user storage has real state it remains authoritative, including
        # when a developer happens to launch an EXE from a dist/ folder later.
        if _looks_like_live_data(user_data):
            return root, user_data, "user"

        # Development PyInstaller layout:
        #   <repo>/dist/FullCycleApp/FullCycleApp.exe
        #   <repo>/data/...
        # Reuse the repository's live data in place instead of duplicating a potentially
        # huge working tree into %LOCALAPPDATA%. A packaged release copied elsewhere does
        # not match this layout and therefore still uses normal user storage.
        if base.parent.name.casefold() == "dist":
            repo_root = base.parent.parent
            repo_data = repo_root / "data"
            if _looks_like_live_data(repo_data):
                return repo_root, repo_data, "dist-development"

        return root, user_data, "user"

    return base, base / "data", "development"


def runtime_root_dir() -> Path:
    if _RUNTIME_ROOT is not None:
        return _RUNTIME_ROOT
    root, _, _ = _select_runtime_paths(app_base_dir())
    return root


def app_data_dir() -> Path:
    if _DATA_DIR is not None:
        return _DATA_DIR
    _, data_dir, _ = _select_runtime_paths(app_base_dir())
    return data_dir


def _internal_resource_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    roots.append(app_base_dir())
    if not is_frozen():
        roots.append(Path(__file__).resolve().parents[2])  # repository/src
        roots.append(Path(__file__).resolve().parents[1])  # full_cycle_app package root

    out: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = os.path.normcase(str(root.resolve()))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return tuple(out)


def find_bundled_resource(relative_path: str | Path) -> Path | None:
    rel = Path(relative_path)
    candidates: list[Path] = []
    for root in _internal_resource_roots():
        candidates.append(root / rel)
        # Some packagers preserve the repository's src/ prefix.
        candidates.append(root / "src" / rel)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _prepare_mutable_parser_config(data_dir: Path) -> None:
    """Redirect the parser mutable config to the runtime data directory for frozen builds."""
    try:
        from full_cycle_app.sources.parsers import constants as parser_constants
    except Exception:
        return

    if not is_frozen():
        # Development uses the packaged source resource directly.
        return

    target = data_dir / "config_lxml_parser.json"
    target.parent.mkdir(parents=True, exist_ok=True)

    if not target.exists():
        source = find_bundled_resource("full_cycle_app/resources/source_parser/config_lxml_parser.json")
        if source is not None:
            try:
                shutil.copy2(source, target)
            except OSError:
                # A read-only portable directory is still allowed to start;
                # the parser will report a clear config error if it later needs it.
                pass

    if target.exists():
        parser_constants.CONFIG_PATH = str(target)

    converted = data_dir / "converted_inputs"
    try:
        converted.mkdir(parents=True, exist_ok=True)
        parser_constants.CONVERTED_DIR = str(converted)
    except OSError:
        pass


def _contains_files(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        return any(item.is_file() for item in path.rglob("*"))
    except OSError:
        return False


def _legacy_freshness(path: Path) -> float:
    """Cheap score for choosing the newest legacy data directory among release siblings."""
    preferred = (
        path / "projects.sqlite3",
        path / "diagnostics.sqlite3",
        path / "source_parser" / "china_projects.db",
        path / "gemini" / "rpd_ledger.sqlite3",
    )
    mtimes: list[float] = []
    for candidate in preferred:
        try:
            if candidate.is_file():
                mtimes.append(candidate.stat().st_mtime)
        except OSError:
            continue
    if mtimes:
        return max(mtimes)
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _legacy_data_candidates(base: Path, target: Path) -> list[Path]:
    """Find conservative legacy locations without scanning outside the app/release tree."""
    candidates: list[Path] = []

    explicit = str(os.environ.get(_LEGACY_DATA_DIR_ENV) or "").strip()
    if explicit:
        candidates.append(Path(os.path.expandvars(explicit)).expanduser())

    # Old onedir layout: mutable state lived beside FullCycleApp.exe.
    candidates.append(base / "data")

    # PyInstaller development layout: <repo>/dist/FullCycleApp/FullCycleApp.exe
    # The repository's historical live data is <repo>/data.
    if base.parent.name.casefold() == "dist":
        candidates.append(base.parent.parent / "data")

    # Do not guess between arbitrary sibling releases. That used to pick stale or
    # unrelated copies when several FullCycleApp folders were kept side by side.
    # Importing an arbitrary old installation is now an explicit UI operation.

    out: list[Path] = []
    seen: set[str] = set()
    try:
        target_key = os.path.normcase(str(target.resolve()))
    except OSError:
        target_key = os.path.normcase(str(target.absolute()))
    for candidate in candidates:
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
        key = os.path.normcase(str(candidate))
        if key == target_key or key in seen:
            continue
        seen.add(key)
        if _contains_files(candidate):
            out.append(candidate)
    return out



def _path_key(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path.absolute()
    return os.path.normcase(str(resolved))


def find_legacy_data_dir(selected_folder: str | Path) -> Path:
    """Resolve a user-selected old program folder to its actual ``data`` root.

    The user may select the old application directory, repository directory, a
    release directory, or the ``data`` directory itself. Search is intentionally
    shallow and only accepts folders with recognizable FullCycleApp live state.
    """
    selected = Path(selected_folder).expanduser()
    try:
        selected = selected.resolve()
    except OSError:
        selected = selected.absolute()
    if not selected.is_dir():
        raise FileNotFoundError(f"Папка не найдена: {selected}")

    direct: list[Path] = []
    if selected.name.casefold() == "data":
        direct.append(selected)
    direct.extend(
        (
            selected / "data",
            selected / "FullCycleApp" / "data",
            selected / "full_cycle_app" / "data",
            selected / "dist" / "FullCycleApp" / "data",
        )
    )

    found: dict[str, Path] = {}
    for candidate in direct:
        if _looks_like_live_data(candidate):
            found[_path_key(candidate)] = candidate

    # Old copies are often wrapped in one or two extra version/archive folders.
    # Inspect only directories called ``data`` and never recursively scan their
    # contents as candidate roots.
    frontier: list[tuple[Path, int]] = [(selected, 0)]
    seen_dirs: set[str] = set()
    while frontier:
        current, depth = frontier.pop(0)
        key = _path_key(current)
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        if depth >= 3:
            continue
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            if child.name.casefold() == "data":
                if _looks_like_live_data(child):
                    found[_path_key(child)] = child
                continue
            # Avoid descending into huge mutable trees and build artifacts.
            folded = child.name.casefold()
            if folded in {"gemini", "source_parser", "db_backups", "_internal", "local-browsers", "node_modules", ".git"}:
                continue
            frontier.append((child, depth + 1))

    if not found:
        raise ValueError(
            "В выбранной папке не найден рабочий каталог FullCycleApp data. "
            "Ожидались projects.sqlite3, source_parser/china_projects.db "
            "или Gemini state."
        )

    candidates = sorted(found.values(), key=_legacy_freshness, reverse=True)
    return candidates[0]


def inspect_legacy_program_folder(selected_folder: str | Path) -> dict:
    """Describe exactly what a manual legacy import would copy."""
    source = find_legacy_data_dir(selected_folder)
    plan, selected_bytes, skipped_files, skipped_bytes = _migration_copy_plan(source)
    markers = {
        "projects_db": (source / "projects.sqlite3").is_file(),
        "diagnostics_db": (source / "diagnostics.sqlite3").is_file(),
        "source_db": (source / "source_parser" / "china_projects.db").is_file(),
        "gemini_settings": (source / "gemini" / "settings.json").is_file(),
        "gemini_ledger": (source / "gemini" / "rpd_ledger.sqlite3").is_file(),
        "ui_preferences": (source / "ui_preferences.json").is_file(),
    }
    try:
        gemini_projects = sum(
            1 for item in (source / "gemini" / "projects").iterdir()
            if item.is_dir() and item.name.startswith("project_")
        )
    except OSError:
        gemini_projects = 0
    return {
        "source_data_dir": source,
        "files": len(plan),
        "bytes": selected_bytes,
        "skipped_files": skipped_files,
        "skipped_bytes": skipped_bytes,
        "markers": markers,
        "gemini_projects": gemini_projects,
    }


def _unique_legacy_stage(runtime_root: Path) -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = runtime_root / f"{_LEGACY_IMPORT_STAGE_PREFIX}{stamp}-{os.getpid()}"
    stage = base
    suffix = 1
    while stage.exists():
        stage = Path(f"{base}-{suffix}")
        suffix += 1
    return stage


def _manual_import_marker_path(runtime_root: Path) -> Path:
    return runtime_root / _LEGACY_IMPORT_PENDING


def cancel_pending_legacy_import() -> bool:
    """Remove a staged manual import without touching current live data."""
    root = runtime_root_dir()
    marker = _manual_import_marker_path(root)
    if not marker.is_file():
        return False
    stage: Path | None = None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        raw = str(payload.get("stage") or "").strip()
        if raw:
            stage = Path(raw)
    except Exception:
        pass
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    if stage is not None and stage.is_dir():
        shutil.rmtree(stage, ignore_errors=True)
    return True


def pending_legacy_import_info() -> dict | None:
    marker = _manual_import_marker_path(runtime_root_dir())
    if not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except Exception:
        return {"error": "Повреждён файл pending-import", "marker": str(marker)}
    payload["marker"] = str(marker)
    return payload


def stage_legacy_program_import(selected_folder: str | Path) -> dict:
    """Copy selected live state to a staging folder for safe next-start import.

    Current SQLite files are never replaced while the GUI has open handles. On the
    next start ``prepare_runtime_environment`` atomically swaps the staged data in.
    """
    source = find_legacy_data_dir(selected_folder)
    target = app_data_dir()
    root = runtime_root_dir()
    root.mkdir(parents=True, exist_ok=True)

    if _path_key(source) == _path_key(target):
        raise ValueError("Выбрана текущая папка data; импортировать её саму в себя нельзя.")

    cancel_pending_legacy_import()
    plan, selected_bytes, skipped_files, skipped_bytes = _migration_copy_plan(source)
    if not plan:
        raise ValueError("В старой программе не найдено данных для импорта.")

    required_bytes = _migration_required_space(selected_bytes)
    try:
        free_bytes = int(shutil.disk_usage(root).free)
    except OSError:
        free_bytes = required_bytes
    if free_bytes < required_bytes:
        raise DataMigrationInsufficientSpace(
            required_bytes=required_bytes,
            free_bytes=free_bytes,
            source=source,
            target=target,
        )

    stage = _unique_legacy_stage(root)
    stage.mkdir(parents=True, exist_ok=False)
    try:
        for src_file, relative, _size in plan:
            dst_file = stage / relative
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
        if not _looks_like_live_data(stage):
            raise RuntimeError("Подготовленная копия не содержит распознаваемого рабочего состояния.")
        payload = {
            "schema": 1,
            "created_at_unix": int(time.time()),
            "source": str(source),
            "stage": str(stage),
            "target": str(target),
            "files": len(plan),
            "bytes": selected_bytes,
            "skipped_files": skipped_files,
            "skipped_bytes": skipped_bytes,
        }
        marker = _manual_import_marker_path(root)
        marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def _unique_preimport_backup(target: Path) -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = target.with_name(f"{target.name}_before_legacy_import_{stamp}")
    candidate = base
    suffix = 1
    while candidate.exists():
        candidate = target.with_name(f"{base.name}_{suffix}")
        suffix += 1
    return candidate


def _apply_pending_legacy_import(runtime_root: Path, target: Path) -> dict | None:
    marker = _manual_import_marker_path(runtime_root)
    if not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[DATA-IMPORT WARN] invalid pending marker: {exc}", flush=True)
        return None

    stage_raw = str(payload.get("stage") or "").strip()
    source_raw = str(payload.get("source") or "").strip()
    stage = Path(stage_raw) if stage_raw else Path()
    if not stage.is_dir() or not _looks_like_live_data(stage):
        print(f"[DATA-IMPORT WARN] staged legacy data is missing or invalid: {stage_raw}", flush=True)
        return None

    expected_target = str(payload.get("target") or "").strip()
    if expected_target and _path_key(Path(expected_target)) != _path_key(target):
        print(
            "[DATA-IMPORT WARN] runtime data path changed since import was staged; "
            f"expected={expected_target} actual={target}",
            flush=True,
        )
        return None

    target.parent.mkdir(parents=True, exist_ok=True)
    rollback: Path | None = None
    try:
        if target.exists():
            if _contains_files(target):
                rollback = _unique_preimport_backup(target)
                os.replace(target, rollback)
            else:
                shutil.rmtree(target, ignore_errors=True)
        os.replace(stage, target)
    except Exception:
        # If the final swap failed after moving current data away, restore it.
        if rollback is not None and rollback.exists() and not target.exists():
            try:
                os.replace(rollback, target)
            except OSError:
                pass
        raise

    _write_migration_marker(target, Path(source_raw) if source_raw else target)
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass

    result = dict(payload)
    result["applied"] = True
    result["target"] = str(target)
    result["rollback"] = str(rollback) if rollback is not None else ""
    print(
        "[DATA-IMPORT] manual legacy import applied "
        f"source={source_raw} target={target} rollback={result['rollback'] or '-'}",
        flush=True,
    )
    return result


_LAST_MANUAL_IMPORT_RESULT: dict | None = None


def last_manual_import_result() -> dict | None:
    return dict(_LAST_MANUAL_IMPORT_RESULT) if _LAST_MANUAL_IMPORT_RESULT else None


def _write_migration_marker(stage: Path, source: Path) -> None:
    payload = {
        "schema": 1,
        "migrated_at_unix": int(time.time()),
        "source": str(source),
    }
    try:
        (stage / _MIGRATION_MARKER).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        # The marker is diagnostic only; failure must not invalidate a complete copy.
        pass


def _is_migration_history_path(relative: Path) -> bool:
    """Return True for bulky historical artifacts that are not live application state."""
    parts = tuple(part.casefold() for part in relative.parts)
    if not parts:
        return False

    top = parts[0]
    name = relative.name.casefold()

    # Database backup archives and ad-hoc recovery trees are rollback history. The legacy
    # directory remains untouched, so copying them to the new runtime adds no safety.
    if top == "db_backups" or top.startswith("db_backup_"):
        return True

    # Gemini request/response diagnostics can be many gigabytes and are not required to
    # resume current translation state. Preserve project EPUB/OEBPS/glossary/map files.
    if len(parts) >= 4 and parts[0] == "gemini" and parts[1] == "projects" and "diagnostics" in parts[3:]:
        return True

    # Rejected queue snapshots and recovery/corruption leftovers are forensic history.
    if ".rejected." in name:
        return True
    if top.startswith("projects_corrupt_") or top.startswith("diagnostics_corrupt_"):
        return True
    if top.startswith("projects_before_"):
        return True
    if top.startswith("projects_recovered"):
        return True
    if top == "projects_final.sqlite3":
        return True

    return False


def _migration_copy_plan(source: Path) -> tuple[list[tuple[Path, Path, int]], int, int, int]:
    """Build a deterministic selective migration plan.

    Returns (files, selected_bytes, skipped_files, skipped_bytes). The source remains the
    rollback copy, so historical backup/diagnostic artifacts deliberately stay there.
    """
    files: list[tuple[Path, Path, int]] = []
    selected_bytes = 0
    skipped_files = 0
    skipped_bytes = 0

    try:
        candidates = sorted((item for item in source.rglob("*") if item.is_file()), key=lambda p: p.as_posix())
    except OSError:
        candidates = []

    for item in candidates:
        try:
            relative = item.relative_to(source)
            size = max(0, int(item.stat().st_size))
        except (OSError, ValueError):
            continue
        if _is_migration_history_path(relative):
            skipped_files += 1
            skipped_bytes += size
            continue
        files.append((item, relative, size))
        selected_bytes += size

    return files, selected_bytes, skipped_files, skipped_bytes


def _cleanup_stale_migration_stages(target: Path) -> None:
    parent = target.parent
    try:
        entries = list(parent.glob(f".{target.name}.migrating-*"))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
        except OSError:
            pass


def _migration_required_space(selected_bytes: int) -> int:
    selected = max(0, int(selected_bytes))
    margin = max(_MIGRATION_MIN_FREE_MARGIN, int(selected * _MIGRATION_FREE_MARGIN_RATIO))
    return selected + margin


def _copy_legacy_data_atomic(source: Path, target: Path) -> None:
    """Copy live legacy state atomically without duplicating historical archives."""
    target_parent = target.parent
    target_parent.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_migration_stages(target)

    plan, selected_bytes, skipped_files, skipped_bytes = _migration_copy_plan(source)
    required_bytes = _migration_required_space(selected_bytes)
    try:
        free_bytes = int(shutil.disk_usage(target_parent).free)
    except OSError:
        free_bytes = required_bytes

    print(
        "[DATA-MIGRATION] plan "
        f"files={len(plan)} size={_format_bytes(selected_bytes)} "
        f"skipped_history={skipped_files}/{_format_bytes(skipped_bytes)} "
        f"free={_format_bytes(free_bytes)}",
        flush=True,
    )

    if free_bytes < required_bytes:
        raise DataMigrationInsufficientSpace(
            required_bytes=required_bytes,
            free_bytes=free_bytes,
            source=source,
            target=target,
        )

    stage = target_parent / f".{target.name}.migrating-{os.getpid()}"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=False)

    try:
        for src_file, relative, _size in plan:
            dst_file = stage / relative
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)

        _write_migration_marker(stage, source)

        if target.exists():
            # Migration is only allowed into an empty destination.
            if _contains_files(target):
                raise RuntimeError(f"Целевой каталог данных уже содержит файлы: {target}")
            shutil.rmtree(target)
        os.replace(stage, target)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise

def _maybe_migrate_legacy_data(base: Path, target: Path) -> Path | None:
    """One-time migration for the first build that switches to user storage."""
    if _contains_files(target):
        return None
    candidates = _legacy_data_candidates(base, target)
    if not candidates:
        return None
    source = candidates[0]
    _copy_legacy_data_atomic(source, target)
    return source


def prepare_runtime_environment() -> Path:
    """Prepare writable paths before importing MainWindow or parser modules."""
    global _RUNTIME_ROOT, _DATA_DIR

    global _LAST_MANUAL_IMPORT_RESULT

    base = app_base_dir()
    runtime_root, data_dir, mode = _select_runtime_paths(base)

    # A user-selected old installation always wins over heuristic migration. The
    # staged copy is applied before any SQLite handles are opened by MainWindow.
    _LAST_MANUAL_IMPORT_RESULT = None
    try:
        _LAST_MANUAL_IMPORT_RESULT = _apply_pending_legacy_import(runtime_root, data_dir)
    except Exception as exc:
        print(f"[DATA-IMPORT WARN] pending manual import failed; current data kept: {exc}", flush=True)

    # Only the normal frozen user-storage mode performs automatic import. An
    # explicit override and portable.flag are authoritative and never copied into.
    migrated_from: Path | None = None
    if mode == "user":
        try:
            migrated_from = _maybe_migrate_legacy_data(base, data_dir)
        except DataMigrationInsufficientSpace as exc:
            # Insufficient disk space is expected on machines where the working data
            # lives on a larger secondary drive. Do not start a partial copy: keep
            # using the untouched legacy directory for this run.
            legacy = _legacy_data_candidates(base, data_dir)
            if legacy:
                data_dir = legacy[0]
                runtime_root = data_dir.parent
                mode = "legacy-fallback"
                print(
                    "[DATA-MIGRATION SKIP] insufficient space; "
                    f"required={_format_bytes(exc.required_bytes)} "
                    f"free={_format_bytes(exc.free_bytes)}; "
                    f"using legacy data in place: {data_dir}",
                    flush=True,
                )
            else:
                raise
        except Exception as exc:
            # Never hide existing user state because a copy failed. Fall back to
            # the best legacy directory for this run; the source remains untouched.
            legacy = _legacy_data_candidates(base, data_dir)
            if legacy:
                data_dir = legacy[0]
                runtime_root = data_dir.parent
                mode = "legacy-fallback"
                print(f"[DATA-MIGRATION WARN] copy failed; using legacy data in place: {exc}", flush=True)
            else:
                raise

    data_dir.mkdir(parents=True, exist_ok=True)
    runtime_root.mkdir(parents=True, exist_ok=True)

    _RUNTIME_ROOT = runtime_root
    _DATA_DIR = data_dir
    try:
        os.chdir(runtime_root)
    except OSError:
        pass

    if migrated_from is not None:
        print(f"[DATA-MIGRATION] {migrated_from} -> {data_dir}", flush=True)
    print(f"[DATA] mode={mode} path={data_dir}", flush=True)

    _prepare_mutable_parser_config(data_dir)

    # Legacy parser code can point PLAYWRIGHT_BROWSERS_PATH at an empty
    # .local-browsers directory. Full-cycle uses installed Chrome instead.
    try:
        from full_cycle_app.browser.runtime import normalize_playwright_browser_path
        normalize_playwright_browser_path()
    except Exception:
        pass

    return data_dir
