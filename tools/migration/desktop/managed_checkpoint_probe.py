"""Cooperative desktop/offline-checkpoint exclusion on a disposable Python-schema profile."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SUFFIX = ".exe" if os.name == "nt" else ""
BIN = ROOT / "rust/target/debug"
BRIDGE = BIN / ("desktop_read_bridge" + SUFFIX)
CHECKPOINT = BIN / ("fuul_update_profile_lab" + SUFFIX)


@contextmanager
def process(args):
    child = subprocess.Popen([str(arg) for arg in args], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8")
    try:
        yield child
    finally:
        try:
            stdout, stderr = child.communicate(input="", timeout=60)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
        assert child.returncode == 0, (stdout, stderr)


def exchange(child, op, **fields):
    child.stdin.write(json.dumps({"op": op, "epoch": 1, "today": "2027-01-01", **fields}) + "\n")
    child.stdin.flush()
    reply = json.loads(child.stdout.readline())
    assert reply["op"] == op, reply
    return reply


def run(args, ok=True):
    result = subprocess.run([str(arg) for arg in args], input="", text=True,
                            encoding="utf-8", capture_output=True, timeout=90)
    assert (result.returncode == 0) == ok, (args, result.stdout, result.stderr)
    return json.loads(result.stdout) if ok else result.stderr


def seed(root):
    install = root / "install"
    data = root / "fuul-native-profile"
    install.mkdir()
    data.mkdir()
    (install / ".fuul-writable-install").write_bytes(b"FUUL writable twin install v1\n")
    database = data / "projects.sqlite3"
    env = {**os.environ, "FULL_CYCLE_DATA_DIR": str(data),
           "HOME": str(root), "USERPROFILE": str(root)}
    subprocess.run([sys.executable, Path(__file__).with_name("seed_gui_fixture.py"), database],
                   env=env, check=True, timeout=60)
    for name, value in ((".fuul-writable-data", b"FUUL writable twin data v1\n"),
                        (".fuul-managed-profile", b"managed-disposable\n"),
                        (".fuul-test-profile", b"disposable\n")):
        (data / name).write_bytes(value)
    (data / "db_backups").mkdir(exist_ok=True)
    (data / "ui_preferences.json").write_bytes(b'{"theme":"dark"}')
    return data, database


def main():
    with tempfile.TemporaryDirectory(prefix="fuul-managed-checkpoint-") as directory:
        root = Path(directory).resolve()
        data, database = seed(root)
        target = data / "db_backups/db_m10_writable_twin.zip"
        command = [CHECKPOINT, "--managed-profile-twin", root]
        managed = [BRIDGE, database, "--managed-disposable-profile"]
        writer = [BRIDGE, database, "--fixture-write"]
        with closing(sqlite3.connect(database)) as conn:
            owner, project = conn.execute(
                "SELECT account_id,id FROM projects WHERE lifecycle_status='active' ORDER BY id LIMIT 1"
            ).fetchone()
        with process(managed) as child:
            assert exchange(child, "accounts")["value"]["fixture_writable"]
            # The marker is readable during an owned GUI session, including on
            # Windows. A second GUI and an exclusive updater must still fail.
            assert (data / ".fuul-managed-profile").read_bytes() == b"managed-disposable\n"
            before = set((data / "db_backups").iterdir())
            run(managed, ok=False)
            assert set((data / "db_backups").iterdir()) == before
            assert "lease unavailable" in run(command + ["checkpoint"], ok=False)
            assert not target.exists()
            reply = exchange(child, "choose", account=owner)
            for _ in range(300):
                if not reply["busy"]:
                    break
                time.sleep(0.02)
                reply = exchange(child, "poll")
            assert reply["ok"] and not reply["busy"]
            reply = exchange(child, "project_lifecycle", account=owner, id=project,
                             source=0, expected="active", state="completed")
            assert reply["ok"] and reply["value"]["saved"]
        with process(writer) as child:
            assert exchange(child, "accounts")["value"]["fixture_writable"]
            assert "lease unavailable" in run(command + ["checkpoint"], ok=False)
            assert not target.exists()
        with process(command + ["hold"]) as child:
            assert child.stdout.readline().strip() == "FUUL writable twin leases held"
            before = set((data / "db_backups").iterdir())
            run(managed, ok=False)
            run(writer, ok=False)
            assert set((data / "db_backups").iterdir()) == before
        # A partial durable fence must survive loss of all OS leases.
        fence = data / ".fuul-managed-update-pending"
        fence.mkdir()
        backups = set((data / "db_backups").iterdir())
        assert "write startup blocked" in run(managed, ok=False)
        assert "write startup blocked" in run(writer, ok=False)
        assert "pending profile recovery" in run(command + ["checkpoint"], ok=False)
        run(command + ["checkpoint-release", "0.1.0"], ok=False)
        assert fence.is_dir() and set((data / "db_backups").iterdir()) == backups
        fence.rmdir()
        journal = data / ".fuul_glossary_txn.json"
        journal.write_bytes(b"{}")
        assert "pending profile recovery" in run(command + ["checkpoint"], ok=False)
        journal.unlink()
        assert not target.exists()
        with closing(sqlite3.connect(database)) as conn:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        assert not any(Path(str(database) + suffix).exists()
                       for suffix in ("-wal", "-shm", "-journal"))
        result = run(command + ["checkpoint"])
        assert hashlib.sha256(database.read_bytes()).hexdigest() == before
        assert not any(Path(str(database) + suffix).exists()
                       for suffix in ("-wal", "-shm", "-journal"))
        assert result["outcome"] == "verified_closed_profile_checkpoint"
        assert result["production_authority"] is False
        assert result["metadata"]["checkpoint_complete"] is True
        with zipfile.ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            spec = next(row for row in manifest["databases"] if row["path"] == "projects.sqlite3")
            payload = archive.read("files/projects.sqlite3")
            assert hashlib.sha256(payload).hexdigest() == spec["sha256"]
            restored = root / "checked.sqlite3"
            restored.write_bytes(payload)
        for db in (database, restored):
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                assert conn.execute("SELECT lifecycle_status FROM projects WHERE id=?",
                                    (project,)).fetchone() == ("completed",)
        copied = data / "db_backups/m10-profile-files/files/ui_preferences.json"
        assert copied.read_bytes() == (data / "ui_preferences.json").read_bytes()
        run(command + ["restore-db"], ok=False)
        assert not (data / ".fuul_restore_txn").exists()
        with process(managed) as child:
            assert exchange(child, "accounts")["value"]["fixture_writable"]
    print("PASS managed profile checkpoint: mutual exclusion and committed SQLite readback")


if __name__ == "__main__":
    main()
