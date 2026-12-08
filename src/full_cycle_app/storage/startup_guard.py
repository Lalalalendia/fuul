"""Keep everyday automatic SQLite backups off the GUI startup critical path.

The old application took a full ZIP snapshot before *every* run whose database
changed.  This guard preserves the pre-migration snapshot, but only when a new
build or a changed core database schema could require migration.  It never uses
DB mtimes or row counts: those change during ordinary work.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote


_GUARD_VERSION = 1
_CORE_DATABASES = (
    "projects.sqlite3",
    "diagnostics.sqlite3",
    "source_parser/china_projects.db",
    "gemini/rpd_ledger.sqlite3",
)


class StartupBackupGuard:
    """Persist the build/schema last successfully opened by the application."""

    def __init__(self, data_dir: Path | str, package_dir: Path | str | None = None):
        self.data_dir = Path(data_dir).resolve()
        self.package_dir = Path(package_dir or Path(__file__).resolve().parents[1])
        self.marker_path = self.data_dir / "db_backups" / ".startup_backup_guard.json"

    def _build_fingerprint(self) -> str:
        digest = hashlib.sha256()
        modules = sorted(self.package_dir.rglob("*.py")) if self.package_dir.is_dir() else []
        if modules:
            for module in modules:
                digest.update(module.relative_to(self.package_dir).as_posix().encode("utf-8"))
                digest.update(b"\x00")
                with module.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            return digest.hexdigest()
        # PyInstaller bundles don't necessarily retain .py source files.
        # Use executable identity without hashing the entire large executable.
        binary = Path(sys.executable)
        stat = binary.stat()
        digest.update(str(binary.resolve()).encode("utf-8"))
        digest.update(str((stat.st_size, stat.st_mtime_ns)).encode("ascii"))
        return digest.hexdigest()

    @staticmethod
    def _schema_version(db_path: Path) -> dict[str, str | int] | None:
        if not db_path.is_file():
            return None
        # Read-only URI: never create or modify a database while checking the gate.
        name = quote(db_path.resolve().as_posix(), safe="/:")
        conn = sqlite3.connect(f"file:{name}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute("PRAGMA schema_version").fetchone()
            if not row:
                raise RuntimeError(f"Cannot inspect SQLite schema: {db_path}")
            ddl = hashlib.sha256()
            for obj in conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "ORDER BY type, name, tbl_name"
            ):
                ddl.update(json.dumps(tuple(obj), ensure_ascii=False).encode("utf-8"))
                ddl.update(b"\n")
            return {"cookie": int(row[0]), "ddl": ddl.hexdigest()}
        finally:
            conn.close()

    def state(self) -> dict:
        return {
            "version": _GUARD_VERSION,
            "build": self._build_fingerprint(),
            "core_schema": {
                rel: self._schema_version(self.data_dir / rel)
                for rel in _CORE_DATABASES
            },
        }

    def requires_pre_migration_backup(self) -> tuple[bool, str]:
        current = self.state()
        try:
            old = json.loads(self.marker_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return True, "нет подтверждения предыдущего успешного запуска"
        if not isinstance(old, dict) or old.get("version") != _GUARD_VERSION:
            return True, "неизвестная версия отметки о запуске"
        if old.get("build") != current["build"]:
            return True, "изменились исполняемые модули"
        if old.get("core_schema") != current["core_schema"]:
            return True, "изменилась схема одной из основных баз"
        return False, "код и основные схемы не изменились"

    def mark_ready(self) -> None:
        """Call only *after* MainWindow/ProjectStore migrations finished successfully."""
        self.marker_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.state()
        handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".startup_guard_", suffix=".tmp",
            dir=self.marker_path.parent, delete=False,
        )
        name = Path(handle.name)
        try:
            with handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.marker_path)
        finally:
            name.unlink(missing_ok=True)
