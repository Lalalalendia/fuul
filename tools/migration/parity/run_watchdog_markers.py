"""Compare remaining isolated SOURCE-002 algorithms against immutable Python."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "src/full_cycle_app/sources/parsers/domain_health.py"
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
SOURCE_HASH = "3554911040e321bf858f7391ad47ca6a47a7e96f1bbe92c4e7e61bca41f1242f"
SEED = 20261209
MARKERS = (
    "chrome-error://chromewebdata",
    "err_name_not_resolved",
    "dns_probe_finished_nxdomain",
    "err_connection_timed_out",
    "err_connection_refused",
    "err_connection_reset",
    "err_address_unreachable",
    "err_internet_disconnected",
    "err_proxy_connection_failed",
    "err_network_changed",
    "err_tunnel_connection_failed",
)


def fixture():
    rng = random.Random(SEED)
    rows = []
    signatures = [
        ("https://example.test/1", 100, "head", "tail"),
        ("https://example.test/1", 101, "head", "tail"),
        ("https://example.test/2", 100, "глава", "原文"),
        ("https://example.test/2", 100, "", "\t\n"),
        ("", 0, "", ""),
        None,
    ]
    for timeout in (0.0, -5.0, 0.5, 1.0, 3.25, 10.0, 37.5):
        threshold = max(1.0, float(timeout or 10.0))
        rows.append(("new", timeout))
        rows.extend(("observe", signatures[0], t)
                    for t in (0.0, threshold - 0.001, threshold, threshold + 0.001))
        rows.extend(("observe", signatures[1], t)
                    for t in (threshold + 0.001, 2 * threshold + 0.001))
        rows.append(("observe", signatures[0], 2 * threshold + 0.001))
        for _ in range(20):
            rows.append(("new", timeout))
            now = rng.choice((-100.0, 0.0, 1000.0))
            sig = rng.choice(signatures)
            for _ in range(100):
                if rng.randrange(4) == 0:
                    sig = rng.choice(signatures)
                now += rng.choice((-0.125, 0.0, 0.125, 0.5, threshold, threshold + 0.25))
                rows.append(("observe", sig, now))
    rows.extend(("marker", url, html) for url, html in (
        ("", ""), ("https://example.test/", "Обычная страница 原文"),
        ("https://example.test/", "Не удается получить доступ к сайту"),
        ("err_name_not_", "resolved"), ("err_name_not_resolved", ""),
        ("", "ERR_NAME_NOT_RESOLVED"),
    ))
    for marker in MARKERS:
        rows.extend([
            ("marker", marker.upper(), ""),
            ("marker", "", "Ошибка сети\n" + marker.upper() + " 原文"),
            ("marker", "", "prefix" + marker + "suffix"),
            ("marker", "", marker[:-1]),
        ])
    # Precedence is marker-list order, not order in the page or URL.
    for left in MARKERS:
        for right in MARKERS:
            rows.append(("marker", left.upper(), right))
            rows.append(("marker", right, left.upper()))
    for _ in range(400):
        url = rng.choice(("", "https://example.test/", *MARKERS))
        html = rng.choice(("", "Обычная страница", *MARKERS))
        rows.append(("marker", url, html.upper() if rng.randrange(2) else html))
    return rows


def encode(value):
    return value.encode("utf-8").hex()


def wire_rows(rows):
    for op, *args in rows:
        if op == "new":
            yield f"new\t{args[0]}"
        elif op == "observe":
            signature, now = args
            # For this fixture domain, canonical tuple encoding preserves equality.
            yield f"observe\t{encode(json.dumps(signature, ensure_ascii=False, separators=(',', ':')))}\t{now}"
        else:
            yield f"marker\t{encode(args[0])}\t{encode(args[1])}"


def oracle(rows):
    spec = importlib.util.spec_from_file_location("fuul_watchdog_oracle", SOURCE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    result = []
    watchdog = None
    for op, *args in rows:
        if op == "new":
            watchdog = module.PageActivityWatchdog(args[0])
        elif op == "observe":
            result.append(f"watchdog:{int(watchdog.observe(args[0], now=args[1]))}")
        else:
            result.append("marker:" + module.detect_browser_network_error(page_url=args[0], html_text=args[1]))
    return result


def compare(expected, actual):
    if len(expected) != len(actual):
        return {"kind": "length", "expected": len(expected), "actual": len(actual)}
    for index, (left, right) in enumerate(zip(expected, actual)):
        if left != right:
            return {"kind": "value", "index": index, "expected": left, "actual": right}
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    source_hash = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert source_hash == SOURCE_HASH, "immutable oracle differs from baseline"
    rows = fixture()
    wire = "\n".join(wire_rows(rows)) + "\n"
    expected = oracle(rows)
    assert expected == oracle(rows), "Python oracle non-repeatable"
    altered = expected.copy()
    altered[0] = "watchdog:invalid"
    assert compare(expected, altered) is not None
    assert compare(expected, expected[:-1]) is not None
    assert compare(expected, expected + ["marker:"]) is not None
    candidate = args.candidate.resolve()
    runs = [subprocess.run([str(candidate)], input=wire, text=True, encoding="utf-8",
                           capture_output=True, timeout=30, check=False) for _ in range(2)]
    actual = runs[0].stdout.splitlines()
    mismatch = compare(expected, actual)
    passed = all(run.returncode == 0 and not run.stderr for run in runs) and runs[0].stdout == runs[1].stdout and mismatch is None
    report = {"python_sha": BASELINE, "source_sha256": source_hash,
              "candidate_sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(),
              "seed": SEED, "fixture_sha256": hashlib.sha256(wire.encode("ascii")).hexdigest(),
              "operations": len(rows), "watchdog_states": sum(x.startswith("watchdog:") for x in expected),
              "marker_results": sum(x.startswith("marker:") for x in expected),
              "negative_controls": "PASS", "candidate_repeatable": runs[0].stdout == runs[1].stdout,
              "candidate_exit_codes": [run.returncode for run in runs], "first_mismatch": mismatch,
              "status": "PASS" if passed else "FAIL",
              "scope": "finite numeric timeout/time, tuple or None fingerprints, selected UTF-8 marker strings; no browser integration or arbitrary Python objects"}
    for name, value in (("fixture.tsv", wire), ("python.txt", "\n".join(expected)+"\n"),
                        ("rust.txt", runs[0].stdout), ("rust.stderr.txt", runs[0].stderr),
                        ("report.json", json.dumps(report, indent=2)+"\n")):
        (args.out / name).write_bytes(value.encode("utf-8"))
    print(json.dumps(report))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
