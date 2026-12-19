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


def worker_startup(worker, origin, env, output):
    """Distinguish process exit from inherited stdout/stderr pipe lifetime.

    Both EOF and an explicit close must succeed using the actual selected
    worker. Do not retry, fall back to another executable, or relax the gate.
    Use files for output so a descendant retaining a pipe cannot make Python's
    communicate() wait after the worker itself has exited.
    """
    deadline = time.monotonic() + 90
    ready = {"protocol": 1, "ready": True}
    close = {"protocol": 1, "id": 1, "op": "close"}
    cases = (
        ("eof", b"", [ready], "stdin_eof"),
        ("close", (json.dumps(close) + "\n").encode(),
         [ready, {"id": 1, "result": {"closed": True}}], "close_requested"),
    )
    for mode, payload, expected, boundary in cases:
        out = output / f"worker-{mode}-stdout.jsonl"
        err = output / f"worker-{mode}-stderr.txt"
        # Keep the actual stdin pipe for both cases; only output is redirected.
        with out.open("wb") as stdout, err.open("wb") as stderr:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("standalone worker startup budget exhausted")
            try:
                result = subprocess.run([str(worker), "worker", origin], input=payload,
                                        env=env, stdout=stdout, stderr=stderr,
                                        timeout=remaining)
            except subprocess.TimeoutExpired:
                print(f"FAIL worker {mode}: owned worker exit not confirmed", flush=True)
                stdout.flush()
                stderr.flush()
                print(out.read_text(encoding="utf-8", errors="replace")[-4000:], flush=True)
                print(err.read_text(encoding="utf-8", errors="replace")[-8000:], flush=True)
                raise
        diagnostics = err.read_text(encoding="utf-8", errors="replace")
        print(f"Worker {mode} exit={result.returncode}:\n{diagnostics[-8000:]}", flush=True)
        assert result.returncode == 0, (mode, result.returncode, diagnostics[-8000:])
        assert [json.loads(line) for line in out.read_bytes().splitlines()] == expected
        for phase in ("driver_ready", "context_ready", "page_ready", boundary,
                      "context_closed", "protocol_finished"):
            assert f"FUUL_WORKER_PHASE {phase}" in diagnostics, (mode, phase)
    print("PASS signed standalone browser startup and EOF shutdown", flush=True)
    print("PASS standalone worker explicit close and owned process exit", flush=True)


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
        worker_startup(args.worker, origin, env, args.output)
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
