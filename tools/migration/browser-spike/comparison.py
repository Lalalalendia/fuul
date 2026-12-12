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
FORM = """<title>Local form</title>
<input id="title">
<label><input type="checkbox" id="paid">Paid</label>
<select id="level"><option value="free">Free</option><option value="member">Member</option></select>
<div id="editable" contenteditable="true"></div>
<iframe id="editor" src="/form-frame"></iframe>
<button id="prepare" type="button">Prepare local draft</button>
<p id="receipt" hidden>Local draft prepared.</p>
<script>
window.localPrepareCount = 0;
document.getElementById('prepare').addEventListener('click', () => {
    window.localPrepareCount += 1;
    document.getElementById('receipt').hidden = false;
    setTimeout(() => {
        const node = document.createElement('span');
        node.id = 'late-value'; node.textContent = 'Ready after wait';
        document.body.appendChild(node);
    }, 200);
});
</script>"""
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
    "form_title": "Local \u4e66\U0001f642",
    "form_checked": "yes",
    "form_unchecked": "yes",
    "form_select": "member",
    "form_editor": "Text \u4e66\U0001f642",
    "frame_fill": "Frame draft",
    "form_receipt": "Local draft prepared.",
    "locator_evaluate_after_wait": "Ready after wait",
    "missing_control": "timeout",
    "form_action_count": "1",
}

def source_fixture(path):
    """Fixed local synthetic content, not copied from real source sites."""
    parts = path.split("/")
    if len(parts) != 4 or parts[1] != "source":
        return None
    site, chapter = parts[2:]
    if site not in ("69shuba", "101kanshu", "101kks"):
        return None
    attr = 'class="txtnav"' if site == "69shuba" else 'id="txtcontent"'
    text = f"Local {site} chapter"
    content = f"<div {attr}>{text}</div>"
    title = "<title>Local source fixture</title>"
    if chapter == "1":
        return 200, title + content
    if chapter == "2":
        return 403, "<title>Access verification required</title>" + content
    if chapter == "3":
        return 200, "<title>Access verification required</title>" + content
    if chapter == "4":
        return 200, title + f"<div {attr}> </div>"
    if chapter == "5":
        return 200, title + content + content
    if chapter == "6":
        return 429, "<title>Access verification required</title>" + content
    if chapter == "7":
        script = (
            "<script>setTimeout(() => {"
            f"document.body.insertAdjacentHTML('beforeend', '{content}');"
            "}, 200);</script>"
        )
        return 200, title + "<body>" + script + "</body>"
    if chapter == "8":
        return 200, title + "<p>Other page content</p>"
    if chapter == "9":
        # Equal length, deliberately different halves: independent of the
        # reference's whole-body duplicate detection.
        long_text = "\u957f\u7bc7\u6b63\u6587\u3002" * 2048 + "\u672b\u5c3e\u6545\u4e8b\u3002" * 2048
        return 200, title + f"<div {attr}>{long_text}</div>"
    if chapter == "10":
        heading = "第十章 静夜"
        metadata = (
            '<div class="hide720 txtinfo">2026-08-22 00:41:46 作者：佚名</div>'
            '<div class="chase-book-btn">标签</div>'
            if site != "69shuba" else '<div id="ad_extra">广告</div>'
        )
        return 200, title + f'<h1>{heading}</h1><div {attr}><h1>{heading}</h1>' + metadata + (
            '<p>第一段正文。</p><div class="ad">广告</div>'
            '<p>第二段正文。</p><p>下一章</p><p>https://example.test</p></div>'
        )
    if chapter == "11":
        # BR, inline nodes, entities and whitespace are extracted by the
        # reference's get_text("\\n", strip=True), not browser innerText.
        attr = 'id="txtcontent"' if site == "69shuba" else attr
        return 200, title + f'<h1>第十一章</h1><div {attr}>' + (
            '甲&nbsp;乙<br>丙<em>丁。</em><br><span>戊。</span></div>'
        )
    if chapter == "12":
        return 200, title + f'<h1>第十二章</h1><div {attr}>' + (
            '<p>第一段。</p><p>第一段。</p><p>第二段。</p><p>第二段。</p></div>'
        )
    if chapter == "13":
        return 200, title + f'<h1>第十三章</h1><div {attr}><p>他看见广告，继续走。</p></div>'
    if chapter == "14":
        return 200, title + f'<h1>第十四章</h1><div {attr}><p class="ad">仅广告。</p><p>下一章</p></div>'
    if chapter == "15":
        duplicated = "\u957f\u7bc7\u6b63\u6587\u3002" * 4096
        return 200, title + f"<div {attr}>{duplicated}</div>"
    return None


RULATE_FIXTURE = """<title>Local Rulate contract fixture</title>
<div class="user-menu"><a href="/users/111">Owner</a><a href="/logout">Logout</a></div>
<input id="Chapter_title" value="Existing chapter">
<select id="Chapter_status"><option value="1">Draft</option><option value="3" selected>Ready</option></select>
<label><input id="subscription_fixture" type="checkbox" checked>Paid</label>
<label><input id="post_open_fixture" type="checkbox">Delayed</label>"""

BOOSTY_FIXTURE = """<title>Local Boosty contract fixture</title>
<span id="fixture-owner">owner</span>
<input id="boosty-title" maxlength="30">
<select id="boosty-access"><option value="public">Public</option><option value="subscribers">Subscribers</option></select>
<select id="boosty-level"><option>Basic</option><option>Premium</option></select>
<input id="boosty-tag"><input id="boosty-schedule" type="datetime-local">
<div id="blocks"><div class="ce-paragraph" contenteditable="true" style="min-height:24px"></div></div>
<button id="fixture-prepare" type="button">Local preparation only</button>
<script>
document.getElementById('blocks').addEventListener('keydown', e => {
    if (e.key !== 'Enter' || !e.target.matches('.ce-paragraph')) return;
    e.preventDefault();
    const node = document.createElement('div');
    node.className = 'ce-paragraph';
    node.contentEditable = 'true';
    node.style.minHeight = '24px';
    document.getElementById('blocks').appendChild(node);
    node.focus();
});
</script>"""


def reader_pilot_fixture(path):
    parts = path.split("/")
    if len(parts) != 6 or parts[1] != "pilot" or parts[3:5] != ["txt", "123"]:
        return None
    site, file = parts[2], parts[5]
    if site not in ("69shuba", "101kanshu", "101kks"):
        return None
    attr = 'class="txtnav"' if site == "69shuba" else 'id="txtcontent"'
    if file in ("9_2.html", "12_2.html"):
        if file == "12_2.html":
            return 403, DENIED
        return 200, f'<title>Local reader</title><div {attr}>Second part.</div>'
    if file == "10.html":
        return 403, f'<title>Denied</title><div {attr}>Not chapter text.</div>'
    if file == "11.html":
        return 200, f'<title>Verify you are human</title><div {attr}>Not chapter text.</div>'
    if file == "9.html" or file == "12.html":
        link = ""
        if site == "69shuba":
            stem = file.split(".")[0]
            link = f'<a id="next" href="/txt/123/{stem}_2.html">下一页</a>'
        return 200, f'<title>Local reader</title><h1>Local chapter</h1><div {attr}>First part.</div>' + link
    return 404, "<title>Missing</title>"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/pilot/101kks/txt/123/13.html":
            self.send_response(302)
            self.send_header("Location", "/pilot/101kks/txt/123/9.html")
            self.end_headers()
            return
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
            "/form": (200, FORM), "/form-frame": (200, '<input id="frame-input">'),
            "/rulate-fixture": (200, RULATE_FIXTURE),
            "/boosty-fixture": (200, BOOSTY_FIXTURE),
        }
        if self.path == "/slow":
            time.sleep(2)
        status, body = (reader_pilot_fixture(self.path) or source_fixture(self.path)
                        or routes.get(self.path, (404, "Not found")))
        data = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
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

def form_observations(page, origin):
    page.goto(origin + "/form", wait_until="domcontentloaded")
    title = page.locator("#title")
    title.fill(EXPECTED["form_title"])
    result = {"form_title": title.input_value()}
    checked = page.locator("#paid")
    checked.check()
    result["form_checked"] = "yes" if checked.is_checked() else "no"
    checked.uncheck()
    result["form_unchecked"] = "no" if checked.is_checked() else "yes"
    selection = page.locator("#level")
    assert selection.select_option("member") == ["member"]
    result["form_select"] = selection.input_value()
    editor = page.locator("#editable")
    editor.click()
    page.keyboard.insert_text(EXPECTED["form_editor"])
    result["form_editor"] = editor.inner_text()
    frame_input = page.frame_locator("#editor").locator("#frame-input")
    frame_input.fill(EXPECTED["frame_fill"])
    result["frame_fill"] = frame_input.input_value()
    page.locator("#prepare").click()
    receipt = page.locator("#receipt")
    receipt.wait_for(state="visible", timeout=5000)
    result["form_receipt"] = receipt.inner_text()
    late = page.locator("#late-value")
    late.wait_for(state="attached", timeout=5000)
    result["locator_evaluate_after_wait"] = late.evaluate("(element) => element.textContent")
    try:
        page.locator("#absent").wait_for(state="visible", timeout=250)
    except PlaywrightTimeoutError:
        result["missing_control"] = "timeout"
    else:
        raise AssertionError("missing control was accepted")
    result["form_action_count"] = str(page.evaluate("() => window.localPrepareCount"))
    return result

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
            result.update(form_observations(page, origin))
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
