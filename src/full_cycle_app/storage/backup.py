from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


_FORMAT_VERSION = 1
_PENDING_RESTORE = "restore_pending.json"
_AUTOMATIC_REASONS = {"startup", "periodic"}
_MAX_BACKUPS = 7


class DatabaseBackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    created_at: str
    reason: str
    database_count: int
    total_bytes: int
    manifest: dict[str, Any]


class DatabaseBackupManager:
    """Consistent SQLite backup/restore for databases owned by Full Cycle App.

    Browser-profile SQLite files are intentionally excluded. queue_snapshot.db is
    also excluded: it is a transient crash-recovery checkpoint tied to the exact
    translation session/source EPUB and should not be resurrected by a data restore.
    """

    def __init__(self, data_dir: str | Path):
        # Инициализирует backup storage и сразу применяет общий лимит хранения в семь архивов.
        self.data_dir = Path(data_dir).resolve()
        self.backup_dir = self.data_dir / "db_backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.prune_backups()

    # ------------------------------------------------------------------
    # Discovery / signatures
    # ------------------------------------------------------------------
    def discover_databases(self) -> list[Path]:
        candidates: list[Path] = [
            self.data_dir / "projects.sqlite3",
            self.data_dir / "erolate.sqlite3",
            self.data_dir / "connected_network.sqlite3",
            self.data_dir / "diagnostics.sqlite3",
            self.data_dir / "source_parser" / "china_projects.db",
            self.data_dir / "gemini" / "rpd_ledger.sqlite3",
        ]
        gemini_projects = self.data_dir / "gemini" / "projects"
        if gemini_projects.exists():
            candidates.extend(sorted(gemini_projects.glob("project_*/translation_quality.sqlite")))

        out: list[Path] = []
        seen: set[str] = set()
        for path in candidates:
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            key = os.path.normcase(str(resolved))
            if key in seen or not path.is_file():
                continue
            seen.add(key)
            out.append(path)
        return sorted(out, key=lambda item: self._relative_name(item))

    def _relative_name(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.data_dir).as_posix()
        except (OSError, ValueError):
            raise DatabaseBackupError(f"Database path is outside data directory: {path}")

    @staticmethod
    def _file_stat_signature(path: Path) -> dict[str, int]:
        try:
            stat = path.stat()
        except OSError:
            return {"size": -1, "mtime_ns": -1}
        return {"size": int(stat.st_size), "mtime_ns": int(stat.st_mtime_ns)}

    def source_signature(self, databases: list[Path] | None = None) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for path in databases or self.discover_databases():
            item: dict[str, Any] = {
                "path": self._relative_name(path),
                "db": self._file_stat_signature(path),
            }
            # WAL carries the newest committed pages until checkpoint. Including its
            # stat makes unchanged detection reliable even when the main db mtime is stable.
            wal = Path(str(path) + "-wal")
            if wal.exists():
                item["wal"] = self._file_stat_signature(wal)
            items.append(item)
        return {"databases": items}

    # ------------------------------------------------------------------
    # Backup creation
    # ------------------------------------------------------------------
    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _quick_check(path: Path) -> str:
        conn = sqlite3.connect(str(path), timeout=30.0)
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            row = conn.execute("PRAGMA quick_check").fetchone()
            return str(row[0] if row else "")
        finally:
            conn.close()

    @staticmethod
    def _snapshot_sqlite(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(source), timeout=30.0, check_same_thread=False)
        dst = sqlite3.connect(str(destination), timeout=30.0, check_same_thread=False)
        try:
            src.execute("PRAGMA busy_timeout = 10000")
            src.execute("PRAGMA query_only = ON")
            src.backup(dst, pages=2048, sleep=0.02)
            dst.commit()
        finally:
            dst.close()
            src.close()

    @staticmethod
    def _reason_slug(reason: str) -> str:
        clean = "".join(ch.lower() if ch.isalnum() else "_" for ch in str(reason or "manual"))
        clean = "_".join(part for part in clean.split("_") if part)
        return (clean or "manual")[:32]

    def _latest_matching_signature(self, *, automatic_only: bool) -> dict[str, Any] | None:
        for info in self.list_backups():
            if automatic_only and info.reason not in _AUTOMATIC_REASONS:
                continue
            signature = info.manifest.get("source_signature")
            if isinstance(signature, dict):
                return signature
        return None

    @staticmethod
    def _automatic_data_signature(signature: dict[str, Any] | None) -> dict[str, Any] | None:
        if signature is None:
            return None
        # Logs alone must not trigger copying every book database on each launch.
        # Diagnostics are still included whenever a real automatic backup runs,
        # and manual/safety backups always include every discovered database.
        return {"databases": [item for item in signature.get("databases", [])
                              if item.get("path") != "diagnostics.sqlite3"]}

    def create_backup(
        self,
        *,
        reason: str = "manual",
        skip_if_unchanged: bool = False,
        prune: bool = True,
    ) -> BackupInfo | None:
        # Создаёт consistent ZIP backup; auto runs используют более дешёвое сжатие, manual/safety — прежнее.
        with self._lock:
            databases = self.discover_databases()
            if not databases:
                return None
            signature = self.source_signature(databases)
            if skip_if_unchanged:
                previous = self._latest_matching_signature(automatic_only=True)
                if self._automatic_data_signature(previous) == self._automatic_data_signature(signature):
                    return None

            now = datetime.now(timezone.utc)
            stamp = now.astimezone().strftime("%Y%m%d_%H%M%S")
            slug = self._reason_slug(reason)
            archive = self.backup_dir / f"db_{stamp}_{slug}_{uuid.uuid4().hex[:6]}.zip"
            staging = Path(tempfile.mkdtemp(prefix=".db_backup_", dir=str(self.backup_dir)))
            try:
                files_root = staging / "files"
                entries: list[dict[str, Any]] = []
                total_bytes = 0
                for source in databases:
                    relative = self._relative_name(source)
                    destination = files_root / Path(relative)
                    self._snapshot_sqlite(source, destination)
                    check = self._quick_check(destination)
                    if check.lower() != "ok":
                        raise DatabaseBackupError(f"quick_check failed for {relative}: {check}")
                    size = int(destination.stat().st_size)
                    total_bytes += size
                    entries.append(
                        {
                            "path": relative,
                            "size": size,
                            "quick_check": check,
                        }
                    )

                manifest: dict[str, Any] = {
                    "format_version": _FORMAT_VERSION,
                    "created_at": now.isoformat(),
                    "created_at_local": now.astimezone().isoformat(),
                    "reason": str(reason or "manual"),
                    "database_count": len(entries),
                    "total_bytes": total_bytes,
                    "source_signature": signature,
                    "databases": entries,
                }
                temp_archive = archive.with_suffix(".zip.tmp")
                compression_level = 1 if str(reason or "").strip().lower() in _AUTOMATIC_REASONS else 6
                with zipfile.ZipFile(
                    temp_archive,
                    "w",
                    compression=zipfile.ZIP_DEFLATED,
                    compresslevel=compression_level,
                    allowZip64=True,
                ) as zf:
                    for entry in entries:
                        rel = str(entry["path"])
                        digest = hashlib.sha256()
                        with (files_root / Path(rel)).open("rb") as source_handle, zf.open(
                            f"files/{PurePosixPath(rel).as_posix()}", "w", force_zip64=True,
                        ) as member:
                            for block in iter(lambda: source_handle.read(1024 * 1024), b""):
                                digest.update(block)
                                member.write(block)
                        entry["sha256"] = digest.hexdigest()
                    zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                os.replace(temp_archive, archive)

                info = self.inspect_backup(archive, verify_databases=False)
                if prune:
                    self.prune_backups()
                return info
            finally:
                shutil.rmtree(staging, ignore_errors=True)
                temp = archive.with_suffix(".zip.tmp")
                try:
                    if temp.exists():
                        temp.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Listing / validation
    # ------------------------------------------------------------------
    @staticmethod
    def _safe_relative_db_path(value: str) -> PurePosixPath:
        rel = PurePosixPath(str(value or ""))
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            raise DatabaseBackupError(f"Unsafe database path in backup: {value!r}")
        return rel

    def inspect_backup(self, path: str | Path, *, verify_databases: bool = False) -> BackupInfo:
        archive = Path(path)
        if not archive.is_file():
            raise DatabaseBackupError(f"Backup not found: {archive}")
        try:
            with zipfile.ZipFile(archive, "r") as zf:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                if int(manifest.get("format_version") or 0) != _FORMAT_VERSION:
                    raise DatabaseBackupError("Unsupported backup format")
                entries = list(manifest.get("databases") or [])
                for entry in entries:
                    rel = self._safe_relative_db_path(str(entry.get("path") or ""))
                    member = f"files/{rel.as_posix()}"
                    info = zf.getinfo(member)
                    if int(info.file_size) != int(entry.get("size") or -1):
                        raise DatabaseBackupError(f"Size mismatch in backup: {rel.as_posix()}")

                if verify_databases:
                    temp_dir = Path(tempfile.mkdtemp(prefix=".db_verify_", dir=str(self.backup_dir)))
                    try:
                        for entry in entries:
                            rel = self._safe_relative_db_path(str(entry.get("path") or ""))
                            member = f"files/{rel.as_posix()}"
                            target = temp_dir / Path(rel.as_posix())
                            target.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(member, "r") as src, target.open("wb") as dst:
                                shutil.copyfileobj(src, dst)
                            if self._sha256(target) != str(entry.get("sha256") or ""):
                                raise DatabaseBackupError(f"SHA256 mismatch: {rel.as_posix()}")
                            check = self._quick_check(target)
                            if check.lower() != "ok":
                                raise DatabaseBackupError(f"quick_check failed: {rel.as_posix()}: {check}")
                    finally:
                        shutil.rmtree(temp_dir, ignore_errors=True)
        except (KeyError, ValueError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
            raise DatabaseBackupError(f"Invalid backup {archive.name}: {exc}") from exc

        return BackupInfo(
            path=archive,
            created_at=str(manifest.get("created_at") or ""),
            reason=str(manifest.get("reason") or ""),
            database_count=int(manifest.get("database_count") or len(manifest.get("databases") or [])),
            total_bytes=int(manifest.get("total_bytes") or 0),
            manifest=manifest,
        )

    def list_backups(self) -> list[BackupInfo]:
        items: list[BackupInfo] = []
        for path in self.backup_dir.glob("db_*.zip"):
            try:
                items.append(self.inspect_backup(path, verify_databases=False))
            except DatabaseBackupError:
                continue
        items.sort(key=lambda item: item.created_at, reverse=True)
        return items

    def delete_backup(self, path: str | Path) -> None:
        archive = Path(path).resolve()
        try:
            archive.relative_to(self.backup_dir.resolve())
        except ValueError as exc:
            raise DatabaseBackupError("Refusing to delete a backup outside db_backups") from exc
        archive.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Restore is staged and applied before MainWindow opens any DB.
    # ------------------------------------------------------------------
    @property
    def pending_restore_path(self) -> Path:
        return self.backup_dir / _PENDING_RESTORE

    def schedule_restore(self, path: str | Path) -> BackupInfo:
        with self._lock:
            info = self.inspect_backup(path, verify_databases=True)
            resolved = info.path.resolve()
            try:
                resolved.relative_to(self.backup_dir.resolve())
            except ValueError as exc:
                raise DatabaseBackupError("Restore source must be inside db_backups") from exc
            payload = {
                "backup": resolved.name,
                "scheduled_at": datetime.now(timezone.utc).isoformat(),
            }
            temp = self.pending_restore_path.with_suffix(".json.tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.pending_restore_path)
            return info

    def cancel_pending_restore(self) -> None:
        self.pending_restore_path.unlink(missing_ok=True)

    def _extract_verified_backup(self, archive: Path, destination: Path) -> tuple[dict[str, Any], list[tuple[PurePosixPath, Path]]]:
        info = self.inspect_backup(archive, verify_databases=False)
        extracted: list[tuple[PurePosixPath, Path]] = []
        with zipfile.ZipFile(archive, "r") as zf:
            for entry in info.manifest.get("databases") or []:
                rel = self._safe_relative_db_path(str(entry.get("path") or ""))
                member = f"files/{rel.as_posix()}"
                target = destination / Path(rel.as_posix())
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if self._sha256(target) != str(entry.get("sha256") or ""):
                    raise DatabaseBackupError(f"SHA256 mismatch during restore: {rel.as_posix()}")
                check = self._quick_check(target)
                if check.lower() != "ok":
                    raise DatabaseBackupError(f"quick_check failed during restore: {rel.as_posix()}: {check}")
                extracted.append((rel, target))
        return info.manifest, extracted

    def apply_pending_restore(self) -> dict[str, Any] | None:
        with self._lock:
            marker = self.pending_restore_path
            if not marker.is_file():
                return None
            try:
                payload = json.loads(marker.read_text(encoding="utf-8"))
                backup_name = Path(str(payload.get("backup") or "")).name
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                raise DatabaseBackupError(f"Cannot read pending restore: {exc}") from exc
            archive = self.backup_dir / backup_name
            if not archive.is_file():
                raise DatabaseBackupError(f"Scheduled restore backup not found: {backup_name}")

            emergency: BackupInfo | None = None
            emergency_error = ""
            try:
                emergency = self.create_backup(reason="pre_restore", skip_if_unchanged=False, prune=False)
            except Exception as exc:  # restore remains possible even if the current DB is already damaged
                emergency_error = str(exc)

            restore_dir = Path(tempfile.mkdtemp(prefix=".db_restore_", dir=str(self.backup_dir)))
            restored: list[str] = []
            try:
                manifest, extracted = self._extract_verified_backup(archive, restore_dir)
                for rel, source in extracted:
                    target = self.data_dir / Path(rel.as_posix())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    temp_target = target.with_name(target.name + ".restoretmp")
                    shutil.copy2(source, temp_target)
                    os.replace(temp_target, target)
                    for suffix in ("-wal", "-shm", "-journal"):
                        Path(str(target) + suffix).unlink(missing_ok=True)
                    restored.append(rel.as_posix())
                marker.unlink(missing_ok=True)
                self.prune_backups()
                return {
                    "backup": archive.name,
                    "created_at": str(manifest.get("created_at") or ""),
                    "restored": restored,
                    "emergency_backup": emergency.path.name if emergency else "",
                    "emergency_backup_error": emergency_error,
                }
            finally:
                shutil.rmtree(restore_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Retention
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_created_at(value: str) -> datetime:
        try:
            dt = datetime.fromisoformat(str(value or ""))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return datetime.fromtimestamp(0, tz=timezone.utc)

    def prune_backups(self) -> None:
        # Оставляет не более семи последних бэкапов, сохраняя назначенный restore-снимок до перезапуска.
        items = self.list_backups()
        if len(items) <= _MAX_BACKUPS:
            return

        pinned_name = ""
        try:
            if self.pending_restore_path.is_file():
                payload = json.loads(self.pending_restore_path.read_text(encoding="utf-8"))
                pinned_name = Path(str(payload.get("backup") or "")).name
        except (OSError, ValueError, json.JSONDecodeError):
            pinned_name = ""

        keep = list(items[:_MAX_BACKUPS])
        pinned = next((item for item in items if item.path.name == pinned_name), None)
        if pinned is not None and all(item.path.resolve() != pinned.path.resolve() for item in keep):
            keep[-1] = pinned
        keep_paths = {item.path.resolve() for item in keep}
        for item in items:
            if item.path.resolve() in keep_paths:
                continue
            try:
                item.path.unlink()
            except OSError:
                pass

