"""R4a process-level closed-profile checkpoint and M06 restore/recovery.

Three synthetic DBs and a standalone queue with the legacy snapshot envelope.
No live profile, real credentials or production installer. The metadata
recovery result is a separate preview, not replacement of a working profile.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from profile_twin_probe import ROOT, DATABASES, create_layout, run, protected_bytes


def record(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seed(root):
    install, data = create_layout(root)
    for rel in DATABASES:
        with closing(sqlite3.connect(data / rel)) as db, db:
            db.execute("create table retained(id integer primary key, title text)")
            db.execute("insert into retained values(1, ?)", ("before " + rel,))
    project = data / "gemini/projects/project_001"
    project.mkdir(parents=True)
    (project / "translation_map.json").write_text('{"chapter.xhtml":{"_ru":"output.xhtml"}}',
                                                   encoding="utf-8")
    (project / "project_glossary.json").write_text('[{"original":"fixture","rus":"example"}]',
                                                    encoding="utf-8")
    queue = project / "queue_snapshot.db"
    with closing(sqlite3.connect(queue)) as db, db:
        db.executescript("""
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,payload TEXT NOT NULL,status TEXT NOT NULL,
                worker_id TEXT,sequence INTEGER,priority INTEGER DEFAULT 0 NOT NULL,
                estimated_request_cost INTEGER NOT NULL DEFAULT 1,task_type TEXT NOT NULL DEFAULT '');
            CREATE TABLE task_errors(error_id INTEGER PRIMARY KEY,task_id TEXT,error_type TEXT,timestamp REAL);
            CREATE TABLE chunk_results(task_id TEXT PRIMARY KEY,translated_content TEXT,provider_id TEXT);
            CREATE TABLE glossary_results(id INTEGER PRIMARY KEY,task_id TEXT,timestamp REAL,
                chapters_json TEXT,original TEXT,rus TEXT,note TEXT);
            CREATE TABLE meta_info(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO meta_info VALUES('epub_sig','0123456789abcdef0123456789abcdef');
            INSERT INTO tasks(task_id,payload,status) VALUES('t1','[]','completed'),('t2','[]','pending');
        """)
    names = ["gemini/settings.json", "ui_preferences.json",
             "gemini/projects/project_001/translation_map.json",
             "gemini/projects/project_001/project_glossary.json",
             "gemini/projects/project_001/queue_snapshot.db"]
    return install, data, names


def metadata_hashes(data, names):
    return {rel: record(data / rel) for rel in names}


def rows(data):
    result = {}
    for rel in DATABASES:
        with closing(sqlite3.connect(data / rel)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            result[rel] = db.execute("SELECT title FROM retained").fetchone()[0]
    return result


def mutate(data, names):
    for rel in DATABASES:
        with closing(sqlite3.connect(data / rel)) as db, db:
            db.execute("UPDATE retained SET title=?", ("after " + rel,))
    (data / names[0]).write_text('{"fixture_only":false}', encoding="utf-8")
    with closing(sqlite3.connect(data / names[-1])) as db, db:
        db.execute("UPDATE tasks SET status='completed' WHERE task_id='t2'")


def sidecar_refusal(launcher, root, data):
    with closing(sqlite3.connect(data / DATABASES[0])) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("UPDATE retained SET title=title || ' wal'")
        db.commit()
        assert "sidecar present" in run(launcher, root, "restore-db", ok=False)
    assert not (data / ".fuul_restore_txn").exists()


def scenario(launcher, root, operation):
    install, data, names = seed(root)
    old = rows(data)
    # A fully closed WAL-mode database is not a DELETE-mode database.
    # A read-only backup handle may leave new empty WAL/SHM behind even
    # without any user mutation. Offline checkpoint must not do that.
    with closing(sqlite3.connect(data / DATABASES[0])) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    paths = [data / rel for rel in DATABASES]
    before = {path: record(path) for path in paths}
    assert not any(Path(str(path) + suffix).exists() for path in paths
                   for suffix in ("-wal", "-shm", "-journal"))
    saved_files = metadata_hashes(data, names)
    retained_install = record(install / "current/fuul.bin")
    receipt = run(launcher, root, "checkpoint")
    assert before == {path: record(path) for path in paths}
    assert not any(Path(str(path) + suffix).exists() for path in paths
                   for suffix in ("-wal", "-shm", "-journal"))
    assert receipt["outcome"] == "verified_closed_profile_checkpoint"
    assert receipt["metadata"]["metadata_files"] == len(names)
    assert receipt["metadata"]["checkpoint_complete"] is True
    assert receipt["production_authority"] is False
    mutate(data, names)
    if operation == "restore-db":
        sidecar_refusal(launcher, root, data)
    live = rows(data)
    changed_files = metadata_hashes(data, names)
    assert old != live and changed_files != saved_files
    before_db = {rel: record(data / rel) for rel in DATABASES}
    if operation == "restore-db":
        result = run(launcher, root, operation)
        assert result["restore"]["status"] == "COMMITTED"
        assert rows(data) == old
    elif operation == "restore-db-fail":
        assert "rolled back" in run(launcher, root, operation, ok=False)
        assert rows(data) == live
    else:
        result = subprocess.run([str(launcher), "--disposable-profile-twin", str(root), operation],
                                capture_output=True, timeout=90)
        assert result.returncode == 73, (result.stdout, result.stderr)
        assert (data / ".fuul_restore_txn/applying").is_file()
        assert not (data / ".fuul_restore_txn/committed").exists()
        run(launcher, root, "backup", ok=False)
        assert run(launcher, root, "recover-db")["restore"]["status"] == "ROLLED_BACK"
        assert rows(data) == live
    journal = data / ".fuul_restore_txn"
    assert journal.is_dir()
    if operation == "restore-db":
        assert run(launcher, root, "recover-db")["restore"]["status"] == "COMMITTED"
        for rel in DATABASES:
            assert record(journal / "old" / rel) == before_db[rel]
    else:
        assert run(launcher, root, "recover-db")["restore"]["status"] == "ROLLED_BACK"
        assert {rel: record(data / rel) for rel in DATABASES} == before_db
    assert metadata_hashes(data, names) == changed_files
    preview = Path(run(launcher, root, "restore-files-preview")["destination"])
    assert metadata_hashes(preview, names) == saved_files
    with closing(sqlite3.connect(preview / names[-1])) as db:
        assert db.execute("SELECT task_id,status FROM tasks ORDER BY task_id").fetchall() == [
            ("t1", "completed"), ("t2", "pending")]
    assert metadata_hashes(data, names) == changed_files
    assert record(install / "current/fuul.bin") == retained_install
    run(launcher, root, "restore-files-preview", ok=False)
    print("PASS", operation, "retained data, journal and independent metadata preview")


def tamper(launcher, root):
    _, data, names = seed(root)
    run(launcher, root, "checkpoint")
    before = rows(data)
    payload = data / "db_backups/m10-profile-files/files" / names[0]
    payload.write_bytes(b"modified checkpoint")
    assert "digest differs" in run(launcher, root, "restore-db", ok=False)
    assert rows(data) == before and not (data / ".fuul_restore_txn").exists()
    run(launcher, root, "restore-files-preview", ok=False)


def main():
    suffix = ".exe" if os.name == "nt" else ""
    launcher = ROOT / f"rust/target/debug/fuul_update_profile_lab{suffix}"
    for op in ("restore-db", "restore-db-fail", "restore-db-interrupt", "tamper"):
        with tempfile.TemporaryDirectory(prefix="fuul-recovery-twin-") as temp:
            root = Path(temp).resolve()
            if op == "tamper":
                tamper(launcher, root)
            else:
                scenario(launcher, root, op)
    print("PASS closed profile checkpoint, multi-DB restore, error/crash rollback, metadata preview and tamper")


if __name__ == "__main__":
    main()
