"""Offline process-level check of startup gating and one scoped mutation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile

probe, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert root.name.startswith("fuul-native-")
db = root / "projects.sqlite3"
marker = root / ".fuul-test-profile"
command = [str(probe), str(root), "2026-12-11T00:00:00+00:00"]


def rows():
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT id,account_id,COALESCE(is_pinned,0),title_ru FROM projects ORDER BY id"
        ).fetchall()


def refuses():
    result = subprocess.run(command, input="", text=True, capture_output=True, timeout=30)
    assert result.returncode != 0 and not result.stdout, result


original = rows()
refuses()
marker.write_bytes(b"disposable\n")
backup_dir = root / "db_backups"
if backup_dir.exists():
    backup_dir.rmdir()  # only an empty directory in this newly seeded fixture
backup_dir.write_text("not a directory", encoding="utf-8")
refuses()
assert rows() == original
backup_dir.unlink()
backup_dir.mkdir(exist_ok=True)
pending = backup_dir / "restore_pending.json"
pending.write_text("{}", encoding="utf-8")
refuses()
assert pending.exists()
pending.unlink()
journal = root / ".fuul_restore_txn"
journal.mkdir()
refuses()
assert journal.is_dir()
journal.rmdir()
assert rows() == original and not list(backup_dir.glob("db_m08_*.zip"))
proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True, encoding="utf-8")
try:
    assert json.loads(proc.stdout.readline()) == {"ready": True}
    backups = list(backup_dir.glob("db_m08_*.zip"))
    assert len(backups) == 1
    with zipfile.ZipFile(backups[0]) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert any(entry["path"] == "projects.sqlite3" for entry in manifest["databases"])
    refuses()  # another native writer is already alive
    assert list(backup_dir.glob("db_m08_*.zip")) == backups
    book, account, _, _ = original[0]
    foreign = next(row[1] for row in original if row[1] != account)

    def pin(owner, project, value):
        proc.stdin.write(json.dumps({"op": "pin", "account": owner, "id": project, "pinned": value}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())["ok"]

    assert not pin(foreign, book, True)
    assert not pin(account, -1, True)
    assert rows() == original
    assert pin(account, book, True)
    expected = [(i, a, 1 if i == book else p, t) for i, a, p, t in original]
    assert rows() == expected
    assert pin(account, book, False)
    assert rows() == original
finally:
    proc.stdin.close()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
assert proc.returncode == 0
# Lock must be released by process shutdown; a new session takes its own backup.
reopened = subprocess.run(command, input="", text=True, capture_output=True, timeout=30)
assert reopened.returncode == 0 and json.loads(reopened.stdout) == {"ready": True}, reopened
assert rows() == original
assert len(list(backup_dir.glob("db_m08_*.zip"))) == 2
print("FUUL_FIXTURE_WRITE missing_marker pending_restore journal backup exclusive_lock scoped_pin reopen PASS")
