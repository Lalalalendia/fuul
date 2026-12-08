"""M04 pilot: strict, deterministic comparisons against the exact Python baseline."""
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
SEED = 20261208


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture():
    # The explicit sequence covers the boundary, aliases, reset, and independent domains.
    rows = [("new", 5)]
    rows += [("failure", " www.Example.TEST ")] * 4
    rows += [("query", "example.test"), ("failure", "EXAMPLE.TEST"),
             ("query", "other.test"), ("success", "www.example.test"),
             ("query", "example.test"), ("new", 5), ("query", "example.test")]
    rng = random.Random(SEED)
    for threshold in (0, -2, 1, 2, 5, 9):
        for _ in range(24):
            rows.append(("new", threshold))
            for _ in range(60):
                rows.append((rng.choice(("failure", "failure", "failure", "success", "query")),
                             rng.choice(("example.test", "www.EXAMPLE.TEST", " example.test ",
                                         "other.test", "www.other.test", "", "www.", "www.www.example.test"))))
    return rows


def oracle(rows):
    # Load only the original, isolated algorithm; do not start the full application.
    spec = importlib.util.spec_from_file_location("fuul_domain_health_oracle", SOURCE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    result = []
    health = None
    for op, arg in rows:
        if op == "new":
            health = module.DomainOpenHealth(arg)
            continue
        if op == "failure":
            state = health.record_open_failure(arg)
        elif op == "success":
            state = health.record_success(arg)
        else:
            assert op == "query"
            state = health.state(arg)
        result.append(f"{state.consecutive_failures}\t{state.successes}\t{int(state.blocked)}")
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
    rows = fixture()
    wire = "".join(f"{op}\t{arg}\n" for op, arg in rows)
    # This lab protocol deliberately uses ASCII-only domain strings.
    wire.encode("ascii")
    expected = oracle(rows)
    assert expected == oracle(rows), "Python oracle non-repeatable"
    altered = expected.copy()
    altered[4] = "999\t0\t1"
    assert compare(expected, altered) is not None, "negative-control mismatch undetected"
    assert compare(expected, expected[:-1]) is not None, "negative-control truncation undetected"
    assert compare(expected, expected + ["0\t0\t0"]) is not None, "negative-control extra row undetected"
    candidate = args.candidate.resolve()
    run = subprocess.run([str(candidate)], input=wire, text=True, encoding="utf-8",
                         capture_output=True, timeout=30, check=False)
    repeat = subprocess.run([str(candidate)], input=wire, text=True, encoding="utf-8",
                            capture_output=True, timeout=30, check=False)
    actual = run.stdout.splitlines()
    mismatch = compare(expected, actual)
    passed = run.returncode == repeat.returncode == 0 and not run.stderr and not repeat.stderr and run.stdout == repeat.stdout and mismatch is None
    report = {"python_sha": BASELINE, "source_sha256": digest(SOURCE),
              "candidate_sha256": digest(candidate), "seed": SEED,
              "fixture_sha256": hashlib.sha256(wire.encode("ascii")).hexdigest(),
              "states": len(expected), "operations": len(rows),
              "negative_controls": "PASS", "candidate_repeatable": run.stdout == repeat.stdout,
              "candidate_exit_codes": [run.returncode, repeat.returncode],
              "first_mismatch": mismatch, "status": "PASS" if passed else "FAIL",
              "scope": "DomainOpenHealth integer threshold + ASCII domain strings; not watchdog, browser markers or production parity"}
    for name, value in (("fixture.tsv", wire), ("python.tsv", "\n".join(expected)+"\n"),
                        ("rust.tsv", run.stdout), ("rust.stderr.txt", run.stderr),
                        ("report.json", json.dumps(report, indent=2)+"\n")):
        (args.out / name).write_bytes(value.encode("utf-8"))
    print(json.dumps(report))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
