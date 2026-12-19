"""Two-way local session compatibility using the original Python profile lock/marker."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

from playwright.sync_api import sync_playwright
from comparison import Fixture

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from full_cycle_app.browser.profiles import ProfileLock, write_profile_marker


def open_state(profile, origin, value=None):
    with ProfileLock(profile), sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=True, chromium_sandbox=True
        )
        try:
            page = context.new_page()
            page.goto(origin + "/ready", wait_until="domcontentloaded")
            if value is not None:
                page.evaluate(
                    "(value) => { localStorage.setItem('fuul-profile-test', value); "
                    "document.cookie = 'fuul-profile-test=' + value + '; Max-Age=3600; Path=/'; }",
                    value,
                )
            return page.evaluate(
                "() => ({local: localStorage.getItem('fuul-profile-test'), "
                "cookie: document.cookie.split('; ').find(s => "
                "s.startsWith('fuul-profile-test='))?.split('=')[1] ?? null})"
            )
        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="fuul-profile-oracle-") as directory:
        root = Path(directory).resolve()
        (root / ".fuul-browser-fixture").write_bytes(b"disposable\n")
        a, b = [root / f"acc_{account}_fixture" for account in (1001, 1002)]
        for profile, account in ((a, 1001), (b, 1002)):
            profile.mkdir()
            write_profile_marker(profile, account)
            (profile / "preserve.txt").write_bytes(b"fixture data")
        markers = [(p / ".my_project_profile.json").read_bytes() for p in (a, b)]
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            command = [str(args.binary.resolve()), str(args.worker.resolve()), origin, str(root)]
            try:
                for profile, value in ((a, "python-a"), (b, "python-b")):
                    assert open_state(profile, origin, value) == {"local": value, "cookie": value}
                with ProfileLock(a):
                    original_lock = (a / ".lock").read_bytes()
                    subprocess.run(command + ["busy"], check=True, timeout=30)
                    assert (a / ".lock").read_bytes() == original_lock
                subprocess.run(command + ["roundtrip"], check=True, timeout=180)
                for profile, value in ((a, "rust-a"), (b, "rust-b")):
                    assert open_state(profile, origin) == {"local": value, "cookie": value}
                    assert not (profile / ".lock").exists()
                    assert (profile / "preserve.txt").read_bytes() == b"fixture data"
                assert [(p / ".my_project_profile.json").read_bytes() for p in (a, b)] == markers
                subprocess.run(command + ["uncertain"], check=True, timeout=90)
                assert (a / ".lock").is_file()
                print("PASS two-account Python/Rust/Python profile roundtrip and marker preservation")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
