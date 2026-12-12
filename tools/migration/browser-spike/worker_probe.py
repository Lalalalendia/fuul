"""Start only a loopback fixture and run the actual Rust-to-Rust worker probe."""
import argparse
from pathlib import Path
import subprocess
import threading
from http.server import ThreadingHTTPServer

from comparison import Fixture


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(
                [str(args.binary.resolve()), str(args.worker.resolve()),
                 f"http://127.0.0.1:{server.server_port}",
                 str(Path(__file__).with_name("bridge-cases.json").resolve())],
                check=True, timeout=100,
            )
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
