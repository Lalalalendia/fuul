"""Differential probe on identical local fixtures and installed Chrome."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

CASES = (
    "/ready", "/delayed", "/empty", "/denied", "/verification",
    "/rate-limit", "/unavailable", "/redirect", "/denied-redirect",
)
READY = '<title>Local fixture</title><p id="chapter">Synthetic chapter.</p><iframe id="editor" src="/frame"></iframe>'
DELAYED = """<title>Local fixture</title><script>
setTimeout(() => {const p = document.createElement('p'); p.id = 'chapter';
p.textContent = 'Delayed synthetic text.'; document.body.appendChild(p);}, 150);
</script>"""
DENIED = '<title>Access verification required</title><p id="chapter">Not a chapter.</p>'
EXPECTED = {
    "/ready": "200|/ready|ready:Synthetic chapter.",
    "/delayed": "200|/delayed|ready:Delayed synthetic text.",
    "/empty": "200|/empty|empty",
    "/denied": "403|/denied|denied",
    "/verification": "200|/verification|verification",
    "/rate-limit": "429|/rate-limit|denied",
    "/unavailable": "503|/unavailable|denied",
    "/redirect": "200|/ready|ready:Synthetic chapter.",
    "/denied-redirect": "403|/denied|denied",
    "frame": "Editor fixture.",
    "evaluate": "Unicode \u4e66\U0001f642",
    "timeout": "timeout",
    "closed": "yes",
}

class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path in ("/redirect", "/denied-redirect"):
            self.send_response(302)
            self.send_header("Location", "/ready" if self.path == "/redirect" else "/denied")
            self.end_headers()
            return
        routes = {
            "/ready": (200, READY), "/delayed": (200, DELAYED),
            "/empty": (200, "<title>Local fixture</title>"),
            "/frame": (200, '<p id="text">Editor fixture.</p>'),
            "/denied": (403, DENIED), "/verification": (200, DENIED),
            "/rate-limit": (429, DENIED), "/unavailable": (503, DENIED),
            "/slow": (200, READY),
        }
        if self.path == "/slow":
            time.sleep(2)
        status, body = routes.get(self.path, (404, "Not found"))
        data = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

def inspect(page, origin, path):
    response = page.goto(origin + path, wait_until="domcontentloaded")
    assert response is not None and page.url.startswith(origin + "/")
    final_path = page.url[len(origin):]
    if response.status != 200:
        outcome = "denied"
    elif page.title() == "Access verification required":
        outcome = "verification"
    elif final_path == "/empty":
        assert page.locator("#chapter").count() == 0
        outcome = "empty"
    else:
        outcome = "ready:" + page.locator("#chapter").inner_text()
    return f"{response.status}|{final_path}|{outcome}"

def python_probe(origin):
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, channel="chrome", headless=True, chromium_sandbox=True
        )
        try:
            page = context.new_page()
            result = {"user_agent": page.evaluate("() => navigator.userAgent")}
            result.update({case: inspect(page, origin, case) for case in CASES})
            inspect(page, origin, "/ready")
            result["frame"] = page.frame_locator("#editor").locator("#text").inner_text()
            result["evaluate"] = page.evaluate("(value) => value", EXPECTED["evaluate"])
            slow = context.new_page()
            try:
                slow.goto(origin + "/slow", timeout=250)
            except PlaywrightTimeoutError:
                result["timeout"] = "timeout"
            else:
                raise AssertionError("slow fixture did not time out")
            slow.close()
            result["closed"] = "yes" if slow.is_closed() else "no"
            return result
        finally:
            context.close()

def rust_probe(binary, origin):
    process = subprocess.run(
        [str(binary.resolve()), "compare", origin], capture_output=True,
        encoding="utf-8", timeout=120, env={**os.environ, "PYTHONUTF8": "1"},
    )
    if process.returncode:
        raise RuntimeError(f"Rust probe failed: {process.returncode}\n{process.stdout}\n{process.stderr}")
    result = {}
    for line in process.stdout.splitlines():
        if line.startswith("OBS\t"):
            _, key, value = line.split("\t", 2)
            assert key not in result, key
            result[key] = value
    return result

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    version = importlib.metadata.version("playwright")
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            python = python_probe(origin)
            rust = rust_probe(args.binary, origin)
        finally:
            server.shutdown()
            thread.join()
    mismatches = {
        key: {"expected": expected, "python": python.get(key), "rust": rust.get(key)}
        for key, expected in EXPECTED.items()
        if python.get(key) != expected or rust.get(key) != expected
    }
    if python.get("user_agent") != rust.get("user_agent"):
        mismatches["user_agent"] = {"python": python.get("user_agent"), "rust": rust.get("user_agent")}
    if set(python) != set(rust) or set(rust) != set(EXPECTED) | {"user_agent"}:
        mismatches["keys"] = {"python": sorted(python), "rust": sorted(rust)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({
        "python_playwright": version, "rust_playwright": "0.22.0",
        "expected": EXPECTED, "python": python, "rust": rust, "mismatches": mismatches,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Python {version}: {len(EXPECTED) + 1 - len(mismatches)}/{len(EXPECTED) + 1} observations")
    if mismatches:
        raise SystemExit("Differential capability mismatch; see JSON evidence")

if __name__ == "__main__":
    main()
