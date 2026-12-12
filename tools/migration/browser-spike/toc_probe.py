"""Offline catalogue parity on curated fixtures, plus explicit stricter refusals."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SITES = ("69shuba", "101kanshu", "101kks")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    from full_cycle_app.sources.parsers.site_runtime import get_site_runtime

    cases = []
    for site in SITES:
        runtime = get_site_runtime(site + ".com")
        origin = "https://www.69shuba.com" if site == "69shuba" else f"https://{site}.com"
        base = runtime.profile.format_toc_url("123")
        for label, ids in (("ordered", (9, 2, 9)), ("repeat-title", (1, 3, 5))):
            html = "<ul>" + "".join(
                f'<li data-num="{i}"><a href="/txt/123/{i}.html">同名章節</a></li>'
                for i in ids
            ) + "</ul>"
            oracle = runtime.extract_toc_entries(html, base_url=base, book_id="123")
            expected = [{"title": "同名章節", "url": f"{origin}/txt/123/{i}.html"}
                        for i in dict.fromkeys(ids)]
            assert oracle == expected, (site, label, oracle)
            cases.append({"layout": site, "name": label, "html": html,
                          "expected": {"entries": oracle}})
        for label, html, error in (
            ("other-book", '<li data-num="1"><a href="/txt/124/1.html">Other</a></li>', "ForeignChapter"),
            ("conflict", '<li data-num="1"><a href="/txt/123/1.html">A</a><a href="/txt/123/1.html">B</a></li>', "ConflictingTitle"),
            ("denied", '<title>Access verification required</title>', "Verification"),
            ("empty", "<p>No chapters</p>", "Empty"),
        ):
            cases.append({"layout": site, "name": label, "html": html,
                          "expected": {"error": error}})
    process = subprocess.run(
        [str(args.binary.resolve())],
        input="".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        text=True, encoding="utf-8", check=True, timeout=30,
    )
    print(f"PASS {len(cases)} catalogue observations: 6 original-profile, 12 stricter refusal")


if __name__ == "__main__":
    main()
