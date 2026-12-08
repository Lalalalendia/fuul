"""M06 compare real SQLite Backup API outputs with the original Python backup manager."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
SOURCE = "src/full_cycle_app/storage/backup.py"
EXPECTED = sorted(("projects.sqlite3", "erolate.sqlite3", "connected_network.sqlite3",
                   "diagnostics.sqlite3", "source_parser/china_projects.db",
                   "gemini/rpd_ledger.sqlite3",
                   "gemini/projects/project_001/translation_quality.sqlite",
                   "gemini/projects/project_002/translation_quality.sqlite"))
EXCLUDED = ("browser_profile/History", "gemini/projects/project_001/queue_snapshot.db",
            "other.sqlite3", "gemini/projects/not_project/translation_quality.sqlite")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_db(path, label):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript('''CREATE TABLE sample(id INTEGER PRIMARY KEY, label TEXT UNIQUE, payload BLOB, number INTEGER);
CREATE TABLE "таблица 中文"(id INTEGER PRIMARY KEY, note TEXT);
CREATE VIEW sample_view AS SELECT id,label FROM sample;
CREATE TRIGGER sample_trigger AFTER INSERT ON sample BEGIN INSERT INTO "таблица 中文"(id,note) VALUES (NEW.id,NEW.label); END;''')
        conn.execute("INSERT INTO sample(label,payload,number) VALUES (?,?,?)",
                     (label, b"\x00\x01\xff", None))
        conn.commit()


def logical(path):
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        return list(conn.iterdump())


def invoke(candidate, root, stage):
    return subprocess.run([str(candidate), "snapshot", str(root), str(stage)],
                          capture_output=True, encoding="utf-8", timeout=90, check=False)


def unchanged(root, before):
    for rel, expected in before.items():
        assert digest(root / rel) == expected, f"source changed: {rel}"


def scenario(candidate, temp):
    from full_cycle_app.storage.backup import DatabaseBackupManager
    root = temp / "данные # 中文"
    records = []
    missing = temp / "missing data"
    empty_stage = temp / "empty-stage"
    result = invoke(candidate, missing, empty_stage)
    assert result.returncode == 0 and json.loads(result.stdout)["database_count"] == 0
    assert not missing.exists() and not empty_stage.exists()
    records.append("missing profile does not create source or stage")

    for rel in (*EXPECTED, *EXCLUDED):
        make_db(root / rel, rel + " — 原文")
    manager = DatabaseBackupManager(root)
    assert [manager._relative_name(p) for p in manager.discover_databases()] == EXPECTED

    with closing(sqlite3.connect(root / "projects.sqlite3")) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO sample(label,payload,number) VALUES (?,?,?)",
                       ("committed WAL 中文", b"\x99", 42))
        writer.commit()
        assert (root / "projects.sqlite3-wal").stat().st_size > 0
        writer.execute("INSERT INTO sample(label,payload,number) VALUES (?,?,?)",
                       ("uncommitted must not leak", b"\x01", 100))

        # Create the reference archive through the original application, not a
        # reimplementation of its SQLite backup routine.
        info = manager.create_backup(reason="manual", skip_if_unchanged=False, prune=False)
        manager.inspect_backup(info.path, verify_databases=True)
        reference = temp / "reference"
        with zipfile.ZipFile(info.path) as archive:
            for rel in EXPECTED:
                target = reference / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read("files/" + rel))

        before = {rel: digest(root / rel) for rel in (*EXPECTED, *EXCLUDED)}
        before["projects.sqlite3-wal"] = digest(root / "projects.sqlite3-wal")
        archive_hash = digest(info.path)
        stage = temp / "new snapshot 中文"
        result = invoke(candidate, root, stage)
        assert result.returncode == 0 and not result.stderr, result.stderr
        report = json.loads(result.stdout)
        entries = report["databases"]
        assert [x["path"] for x in entries] == EXPECTED
        assert report["database_count"] == len(EXPECTED)
        assert report["total_bytes"] == sum(x["size"] for x in entries)
        for entry in entries:
            rel = entry["path"]
            target = stage / "files" / rel
            assert entry["size"] == target.stat().st_size
            assert entry["sha256"] == digest(target)
            assert entry["quick_check"] == "ok"
            assert logical(target) == logical(reference / rel), rel
            assert not any(Path(str(target) + s).exists() for s in ("-wal", "-shm", "-journal"))
        assert sorted(p.relative_to(stage / "files").as_posix()
                      for p in (stage / "files").rglob("*") if p.is_file()) == EXPECTED
        with closing(sqlite3.connect(stage / "files/projects.sqlite3")) as conn:
            labels = [r[0] for r in conn.execute("SELECT label FROM sample ORDER BY id")]
            assert labels[-1] == "committed WAL 中文"
            assert "uncommitted must not leak" not in labels
        unchanged(root, before)
        assert digest(info.path) == archive_hash
        records.extend(["Python allowlist and exclusions", "8 full logical snapshots match Python ZIP",
                        "manifest sizes and hashes", "committed WAL included", "uncommitted WAL excluded",
                        "standalone snapshots", "original DB/WAL and archive bytes unchanged"])
        # Test-only packaging bridge: original Python inspect_backup must accept
        # the Rust snapshot payloads. Rust ZIP publication itself is NOT tested.
        bridge = temp / "compatibility.zip"
        manifest = dict(info.manifest)
        manifest.update(report)
        with zipfile.ZipFile(bridge, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                archive.write(stage / "files" / entry["path"], "files/" + entry["path"])
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        assert manager.inspect_backup(bridge, verify_databases=True).database_count == len(EXPECTED)
        records.append("original Python verifies test-packaged Rust payloads")
        # No overwrite: existing stage and all of its output must survive.
        stage_hashes = {x["path"]: digest(stage / "files" / x["path"]) for x in entries}
        repeated = invoke(candidate, root, stage)
        assert repeated.returncode != 0 and not repeated.stdout
        assert all(digest(stage / "files" / rel) == value for rel,value in stage_hashes.items())
        records.append("existing stage not overwritten")
        # New second stage has equivalent contents even with the open writer.
        again = temp / "second-stage"
        result = invoke(candidate, root, again)
        assert result.returncode == 0 and not result.stderr, result.stderr
        assert json.loads(result.stdout)["database_count"] == len(EXPECTED)
        for rel in EXPECTED:
            assert logical(again / "files" / rel) == logical(stage / "files" / rel)
        unchanged(root, before)
        records.append("repeatable logical snapshot")
        writer.rollback()

    nested = root / "forbidden-stage"
    result = invoke(candidate, root, nested)
    assert result.returncode != 0 and not nested.exists()
    records.append("stage inside live data directory rejected")
    # Ensure failure after earlier healthy files were staged removes the entire
    # new unpublished set and does not touch the corrupt input.
    corrupt = root / "source_parser/china_projects.db"
    corrupt.write_bytes(b"not SQLite")
    before = {rel: digest(root / rel) for rel in (*EXPECTED, *EXCLUDED)}
    failed = temp / "failure-stage"
    result = invoke(candidate, root, failed)
    assert result.returncode != 0 and not result.stdout and not failed.exists(), result.stderr
    unchanged(root, before)
    records.append("corrupt DB fails closed and removes partial stage")
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    oracle = (ROOT / SOURCE).read_bytes()
    with zipfile.ZipFile(ROOT / "full_cycle_app99.zip") as archive:
        assert archive.read(SOURCE) == oracle
    sys.path.insert(0, str(ROOT / "src"))
    candidate = args.candidate.resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-snapshot-") as directory:
        temp = Path(directory)
        home = temp / "home"
        home.mkdir()
        os.environ.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home/"local"),
                          APPDATA=str(home/"roaming"), FULL_CYCLE_DATA_DIR=str(temp/"isolated"/"data"),
                          PYTHONDONTWRITEBYTECODE="1")
        records = scenario(candidate, temp)
    report = {"status":"PASS", "python_sha":BASELINE, "oracle_sha256":hashlib.sha256(oracle).hexdigest(),
              "candidate_sha256":digest(candidate), "sqlite_python":sqlite3.sqlite_version,
              "checks":len(records), "databases_per_set":len(EXPECTED), "records":records,
              "scope":"private SQLite snapshot staging, logical Python ZIP payload compatibility; Python test packaging only, no Rust ZIP publication, retention, restore or live data"}
    (args.out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
