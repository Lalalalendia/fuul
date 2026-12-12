"""Direct frozen Python source-parser oracle on the same local HTML snapshots."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

from comparison import Fixture, source_fixture

ROOT = Path(__file__).resolve().parents[3]
SITES = ("69shuba", "101kanshu", "101kks")


def reference_cases():
    sys.path.insert(0, str(ROOT / "src"))
    from full_cycle_app.sources.parsers.http_transport import parse_chapter_html

    expected_text = {
        10: "第一段正文。\n第二段正文。",
        11: "甲 乙\n丙\n丁。\n戊。",
        12: "第一段。\n第二段。",
        13: "他看见广告，继续走。",
        9: "\u957f\u7bc7\u6b63\u6587\u3002" * 2048 + "\u672b\u5c3e\u6545\u4e8b\u3002" * 2048,
        15: "\u957f\u7bc7\u6b63\u6587\u3002" * 2048,
    }
    cases = []
    for site in SITES:
        for chapter in range(9, 16):
            status, html = source_fixture(f"/source/{site}/{chapter}")
            assert status == 200
            request = {"op":"source_parse", "site":site, "chapter":chapter}
            try:
                parsed = parse_chapter_html(
                    html, title="", url=f"https://{site}.com/txt/123/{chapter}.html",
                    selectors={},
                )
            except ValueError:
                assert chapter == 14, (site, chapter)
                wanted = {"status":200, "outcome":"empty", "text":None,
                          "title":None, "warning":None}
            else:
                assert chapter != 14
                assert parsed["text"] == expected_text[chapter], (site, chapter, parsed)
                wanted = {"status":200, "outcome":"ready",
                          **{k:parsed[k] for k in ("text", "title", "warning")}}
            cases.append([request, wanted])
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    cases = reference_cases()
    with tempfile.TemporaryDirectory(prefix="fuul-reader-oracle-") as directory:
        path = Path(directory) / "cases.json"
        path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                subprocess.run(
                    [str(args.binary.resolve()), str(args.worker.resolve()),
                     f"http://127.0.0.1:{server.server_port}", str(path)],
                    check=True, timeout=100,
                )
            finally:
                server.shutdown()
                thread.join()
    print(f"PASS {len(cases)} frozen source-parser observations")


if __name__ == "__main__":
    main()
