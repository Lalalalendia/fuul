"""Actual Rust backup preflight with synthetic records in three SQLite DBs.

An idle test connection keeps committed uncheckpointed WAL present to test
snapshot semantics. This is not proof of production writer quiescence.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
DATABASES = ("projects.sqlite3", "diagnostics.sqlite3", "gemini/rpd_ledger.sqlite3")


def run(launcher, root, op, ok=True):
    result = subprocess.run([str(launcher), "--disposable-profile-twin", str(root), op],
                            capture_output=True, timeout=90)
    assert (result.returncode == 0) == ok, (result.stdout, result.stderr)
    return json.loads(result.stdout) if ok else result.stderr.decode("utf-8", "replace")


def create_layout(root):
    install = root / "install"
    data = root / "data"
    install.mkdir()
    data.mkdir()
    (install / ".fuul-writable-install").write_bytes(b"FUUL writable twin install v1\n")
    (data / ".fuul-writable-data").write_bytes(b"FUUL writable twin data v1\n")
    (data / "db_backups").mkdir()
    (install / "current").mkdir()
    (install / "current/fuul.bin").write_bytes(b"retained generation")
    (data / "gemini").mkdir()
    (data / "gemini/settings.json").write_text('{"fixture_only":true}', encoding="utf-8")
    (data / "ui_preferences.json").write_text('{"theme":"dark"}', encoding="utf-8")
    # Opaque queue fixture, deliberately outside M06's database allowlist.
    (data / "gemini/queue_snapshot.sqlite3").write_bytes(b"opaque queue fixture")
    return install, data


def write_wal(path, label):
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("create table retained(id integer primary key, title text)")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("insert into retained values(1, ?)", (label,))
        conn.commit()
        assert Path(str(path) + "-wal").stat().st_size > 32
        return conn
    except Exception:
        conn.close()
        raise


def protected_bytes(install, data):
    paths = [install / "current/fuul.bin", data / "gemini/settings.json",
             data / "ui_preferences.json", data / "gemini/queue_snapshot.sqlite3"]
    return {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def lock_refusal(launcher, root, target):
    proc = subprocess.Popen([str(launcher), "--disposable-profile-twin", str(root), "hold"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert proc.stdout.readline().strip() == b"FUUL writable twin leases held"
        assert "lease unavailable" in run(launcher, root, "backup", ok=False)
        assert not target.exists()
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            proc.communicate(input=b"", timeout=20)
        else:
            proc.communicate()
    assert proc.returncode == 0


def verify_backup(target, expected, scratch):
    with zipfile.ZipFile(target) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["database_count"] == len(expected)
        assert {item["path"] for item in manifest["databases"]} == set(expected)
        for i, item in enumerate(manifest["databases"]):
            rel = item["path"]
            payload = archive.read("files/" + rel)
            assert hashlib.sha256(payload).hexdigest() == item["sha256"]
            path = scratch / f"snapshot-{i}.sqlite3"
            path.write_bytes(payload)
            with closing(sqlite3.connect(path)) as conn:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert conn.execute("select title from retained").fetchone()[0] == expected[rel]


def main():
    suffix = ".exe" if os.name == "nt" else ""
    launcher = ROOT / f"rust/target/debug/fuul_update_profile_lab{suffix}"
    with tempfile.TemporaryDirectory(prefix="fuul-writable-twin-") as temp:
        root = Path(temp).resolve()
        install, data = create_layout(root)
        before = protected_bytes(install, data)
        target = data / "db_backups/db_m10_writable_twin.zip"
        marker = data / ".fuul-writable-data"
        marker.unlink()
        run(launcher, root, "backup", ok=False)
        assert not target.exists()
        marker.write_bytes(b"FUUL writable twin data v1\n")
        expected = {rel: "committed WAL record " + rel for rel in DATABASES}
        connections = []
        try:
            for rel, label in expected.items():
                connections.append(write_wal(data / rel, label))
            lock_refusal(launcher, root, target)
            pending = data / ".fuul_restore_txn"
            pending.mkdir()
            assert "pending profile recovery" in run(launcher, root, "backup", ok=False)
            pending.rmdir()
            assert not target.exists()
            result = run(launcher, root, "backup")
            assert result["outcome"] == "verified_database_backup"
            assert result["database_count"] == len(expected)
            assert result["production_authority"] is False and result["install_supported"] is False
            verify_backup(target, expected, root)
            assert before == protected_bytes(install, data)
            old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
            run(launcher, root, "backup", ok=False)
            assert hashlib.sha256(target.read_bytes()).hexdigest() == old_hash
            assert not (install / ".fuul-profile-backup-stage").exists()
            for conn, label in zip(connections, expected.values()):
                assert conn.execute("select title from retained").fetchone()[0] == label
        finally:
            for conn in connections:
                conn.close()
    print("PASS writable twin sibling roots, leases, three WAL database snapshots and non-DB preservation")


if __name__ == "__main__":
    main()
