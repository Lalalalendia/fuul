"""Real native Qt -> controlled Rust collector -> browser -> SQLite acceptance."""
import argparse
import json
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

from comparison import Fixture
from storage_probe import make_database, old_rows


class SlowFixture(Fixture):
    def do_GET(self):
        # Make the cancellation boundary observable by real QTest clicks;
        # use exactly the existing fixture routes and responses.
        if self.path.startswith("/source/"):
            time.sleep(0.25)
        super().do_GET()


def exercise(args, root, origin):
    db = root / "projects.sqlite3"
    ids = make_database(root, db, origin)
    (root / ".fuul-test-profile").write_bytes(b"disposable\n")
    before = old_rows(db)
    # The application reads only the explicit disposable database and the
    # browser worker owns a fresh tempdir profile. Preserve the runner's
    # installed browser/Playwright cache environment, especially on Windows.
    env = {**os.environ, "FULL_CYCLE_DATA_DIR": str(root)}
    if os.name != "nt":
        env["QT_QPA_PLATFORM"] = "offscreen"
    if args.verify_worker_startup:
        # Distinguish a signed driver launch failure from Qt/collector IPC.
        # This is only a disposable loopback browser with no user credentials.
        startup = subprocess.run([str(args.worker), "worker", origin], input=b"",
                                 env=env, capture_output=True, timeout=90)
        assert startup.returncode == 0, (startup.returncode, startup.stdout[-4000:],
                                         startup.stderr[-8000:])
        assert [json.loads(line) for line in startup.stdout.splitlines()] == [
            {"protocol": 1, "ready": True}]
        print("PASS signed standalone browser startup and EOF shutdown", flush=True)
    command = [str(args.gui), "--backend", str(args.desktop_bridge), "--database", str(db),
               "--collection-executor", str(args.collector), "--collection-worker", str(args.worker),
               "--collection-origin", origin, "--collection-test", str(args.output)]
    result = subprocess.run(command, env=env, capture_output=True, timeout=300)
    diagnostic = args.output / "collection-failure.txt"
    assert result.returncode == 0, (result.returncode, result.stdout[-8000:], result.stderr[-8000:],
                                    diagnostic.read_text(encoding="utf-8", errors="replace")
                                    if diagnostic.is_file() else "no GUI diagnostic")
    assert "PASS real Qt collection start, cooperative cancel, confirmed commit and refreshed TOC" in (
        args.output / "result.txt").read_text(encoding="utf-8")
    assert old_rows(db) == before
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT COUNT(*) FROM source_chapters").fetchone() == (14,)
        assert conn.execute("SELECT chapter_index FROM source_chapters WHERE project_source_id=? "
                            "ORDER BY chapter_index",(ids[0],)).fetchall() == [
                                (1,), (2,), (3,), (4,), (7,), (9,)]
    assert len(list((root / "db_backups").glob("db_m08_*.zip"))) == 2
    print("PASS real Qt collection and SQLite readback: cancelled first job, saved second, old rows intact")


def main():
    parser = argparse.ArgumentParser()
    paths = ("gui", "collector", "desktop-bridge", "worker", "output")
    for arg in paths:
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument("--verify-worker-startup", action="store_true")
    args = parser.parse_args()
    for name in paths:
        attr = name.replace("-", "_")
        setattr(args, attr, getattr(args, attr).resolve())
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fuul-native-collection-gui-") as directory:
        root = Path(directory).resolve()
        with ThreadingHTTPServer(("127.0.0.1", 0), SlowFixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(args, root, f"http://127.0.0.1:{server.server_port}")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
