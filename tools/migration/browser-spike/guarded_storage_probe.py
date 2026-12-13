"""Actual local source executor: scoped browser capture, verified backup, append.

Uses the existing three-layout loopback server and frozen Python schema.
No account login, external site access, or real user profile.
"""
import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import zipfile
from http.server import ThreadingHTTPServer

from comparison import Fixture
from storage_probe import make_database, old_rows, SITES


def scope(db, source):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT p.account_id,p.id FROM project_sources s JOIN projects p "
            "ON p.id=s.project_id WHERE s.id=?", (source,)
        ).fetchone()


def full_rows(db):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT * FROM source_chapters ORDER BY project_source_id,chapter_index"
        ).fetchall()


def run(command, ok=True):
    result = subprocess.run(list(map(str, command)), capture_output=True,
                            encoding="utf-8", timeout=150)
    assert (result.returncode == 0) is ok, (result.stdout, result.stderr)
    return json.loads(result.stdout) if ok else result.stderr


def reject_locked(args, root, command):
    proc = subprocess.Popen([str(args.desktop_bridge), str(root / "projects.sqlite3"),
                             "--fixture-write"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        # Receipt proves the existing desktop writer holds the same lease.
        proc.stdin.write(json.dumps({"op":"accounts", "epoch":1,
                                    "today":date.today().isoformat()})+"\n")
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["value"]["fixture_writable"] is True
        run(command, ok=False)
    finally:
        if proc.poll() is None:
            proc.communicate(timeout=30)
        else:
            proc.communicate()
    assert proc.returncode == 0


def command(args, root, origin, source, layout, chapters):
    account, project = scope(root / "projects.sqlite3", source)
    return [args.collector, "--disposable-collection", root, args.worker, origin,
            account, project, source, layout, *chapters]


def drive_events(command, cancel_stage, boundary):
    proc = subprocess.Popen(list(map(str, command)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    # Use a reader thread and bounded queue so a broken protocol cannot
    # leave the CI runner blocked on readline indefinitely.
    from queue import Queue
    received = Queue(maxsize=32)

    def read():
        for line in proc.stdout:
            received.put(line)
        received.put(None)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    cancelled = False
    try:
        for _ in range(12):
            line = received.get(timeout=60)
            assert line is not None, "collector exited without terminal receipt"
            event = json.loads(line)
            if event["event"] == "finished":
                assert event == {"event":"finished","cancelled":True,"inserted":[],
                                 "worker_closed":True,"production_authority":False}
                assert cancelled
                break
            assert not cancelled
            cancelled = event["event"] == cancel_stage and event["done"] == boundary
            proc.stdin.write("cancel\n" if cancelled else "continue\n")
            proc.stdin.flush()
        else:
            raise AssertionError("collector did not produce bounded terminal receipt")
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.stdin.close()  # EOF requests cooperative cancellation.
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        proc.stdout.close()
        proc.stderr.close()
        if not proc.stdin.closed:
            proc.stdin.close()
        thread.join(timeout=3)


def exercise(args, root, origin):
    db = root / "projects.sqlite3"
    ids = make_database(root, db, origin)
    marker = root / ".fuul-test-profile"
    marker.write_bytes(b"disposable\n")
    before = full_rows(db)
    protected = old_rows(db)
    first = command(args, root, origin, ids[0], SITES[0], range(1, 10))
    marker.unlink()
    run(first, ok=False)
    marker.write_bytes(b"disposable\n")
    reject_locked(args, root, first)
    for position, replacement in ((4, "https://example.test"), (5, 99999),
                                  (6, scope(db, ids[1])[1]), (8, SITES[1])):
        wrong = first.copy()
        wrong[position] = replacement
        run(wrong, ok=False)
    run(first[:-1] + [1], ok=False)
    assert full_rows(db) == before
    for stage, boundary in (("capture", 1), ("commit", 9)):
        controlled = first.copy()
        controlled[1] = "--disposable-collection-events"
        drive_events(controlled, stage, boundary)
        assert full_rows(db) == before
    for name, source in zip(SITES, ids):
        cmd = command(args, root, origin, source, name, range(1, 10))
        result = run(cmd)
        assert result == {"ready":[1,7,9], "inserted":[7,9], "preserved":[1],
                          "unavailable":[2,3,4,5,6,8], "worker_closed":True,
                          "production_authority":False}
    after = full_rows(db)
    repeated = run(first)
    assert repeated["inserted"] == [] and repeated["preserved"] == [1,7,9]
    assert full_rows(db) == after and old_rows(db) == protected
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT COUNT(*) FROM source_chapters").fetchone() == (18,)
    # The first verified backup contains the untouched schema and rows.
    backups = sorted((root / "db_backups").glob("db_m08_*.zip"), key=lambda p:p.stat().st_mtime_ns)
    assert backups
    copy = root / "backup-readback.sqlite3"
    with zipfile.ZipFile(backups[0]) as archive:
        copy.write_bytes(archive.read("files/projects.sqlite3"))
    assert full_rows(copy) == before
    print("PASS guarded source executor: three layouts, verified backup, scope, lock, close, idempotency")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--collector", type=Path, required=True)
    parser.add_argument("--desktop-bridge", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    args.collector = args.collector.resolve()
    args.desktop_bridge = args.desktop_bridge.resolve()
    args.worker = args.worker.resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-collection-") as directory:
        root = Path(directory).resolve()
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(args, root, f"http://127.0.0.1:{server.server_port}")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
