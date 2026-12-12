"""Run actual application-core Rulate/Boosty fixture tests against loopback only."""
import argparse
import os
from pathlib import Path
import subprocess
import threading
from http.server import ThreadingHTTPServer

from comparison import Fixture

ROOT = Path(__file__).resolve().parents[3]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = {
            **os.environ,
            "FUUL_FIXTURE_ORIGIN": f"http://127.0.0.1:{server.server_port}",
            "FUUL_FIXTURE_WORKER": str(args.worker.resolve()),
        }
        try:
            for pattern in ("playwright_publication_", "playwright_reader_pilot_contract"):
                subprocess.run(
                    ["cargo", "+1.100.1", "test", "--manifest-path", str(ROOT / "rust/Cargo.toml"),
                     "--locked", "-p", "fuul-application-core", "--lib",
                     pattern, "--", "--ignored", "--nocapture", "--test-threads=1"],
                    env=env, check=True, timeout=240,
                )
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
