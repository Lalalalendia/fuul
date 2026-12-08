"""Validate registry links against the immutable AST inventory; list every unmapped test."""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "docs" / "registry"
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def index(name):
    obj = load(REGISTRY / (name + ".json"))
    require(obj["schema_version"] == 1, name + " schema")
    entries = obj["entries"]
    indexed = {entry["id"]: entry for entry in entries}
    require(len(indexed) == len(entries), name + " duplicate ID")
    return obj, indexed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--inventory", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    inventory = load(args.inventory)
    require(inventory["baseline"] == BASELINE, "wrong baseline")
    source_paths = {x["path"] for x in inventory["files"]}
    declarations = {x["path"] + "::" + x["symbol"]: x for x in inventory["test_declarations"]}
    require(len(declarations) == len(inventory["test_declarations"]) == 1421,
            "ambiguous or missing AST declarations")
    obj, features = index("features")
    require(obj["baseline_sha"] == BASELINE, "wrong feature baseline")
    _, contracts = index("contracts")
    _, decisions = index("decisions")
    _, regressions = index("regressions")
    _, evidence = index("acceptance")
    _, benchmarks = index("benchmarks")
    mapping = collections.defaultdict(set)
    pairs = set()
    for entry in load(REGISTRY / "parity.json")["entries"]:
        feature, test = entry["feature_id"], entry["python_test"]
        require(feature in features and test in declarations, "unknown parity reference: " + feature + " " + test)
        pair = (feature, test)
        require(pair not in pairs, "duplicate parity mapping: " + str(pair))
        pairs.add(pair)
        mapping[test].add(feature)
        require(entry["python_evidence_id"] in evidence, "missing Python evidence: " + test)
        for result in entry.get("platform_results", {}).values():
            if result["status"] in {"PASS", "FAIL"}:
                require(result.get("evidence_id") in evidence, "missing platform evidence: " + test)
        if entry.get("parity_status") == "PASS":
            require(entry.get("rust_test") and entry.get("rust_status") == "PASS",
                    "parity without Rust proof: " + test)
    for feature, entry in features.items():
        require(entry["stage"] in {f"S{i}" for i in range(8)}, "invalid stage: " + feature)
        require(entry["python_refs"], "missing source references: " + feature)
        for ref in entry["python_refs"]:
            require(ref["sha"] == BASELINE and ref["path"] in source_paths, "bad source reference: " + str(ref))
        for cid in entry["contract_ids"]:
            require(cid in contracts and contracts[cid]["feature_id"] == feature, "bad contract: " + cid)
        for did in entry["decision_ids"]:
            require(did in decisions, "bad decision: " + did)
        for eid in entry["evidence_ids"]:
            require(eid in evidence, "bad evidence: " + eid)
        require(set(entry["test_refs"]) == {t for f, t in pairs if f == feature},
                "feature/test mapping differs: " + feature)
    for contract in contracts.values():
        require(contract["feature_id"] in features, "orphan contract: " + contract["id"])
    for regression in regressions.values():
        if "feature_id" in regression:
            require(regression["feature_id"] in features, "orphan regression: " + regression["id"])
        require(regression.get("evidence_id") in evidence, "missing regression evidence: " + regression["id"])
    # Classification is deliberately conservative: mapping is not equivalence,
    # and unreviewed declarations are not safe-to-run.
    ledger = [{"test": key, "line": declarations[key]["line"],
               "feature_ids": sorted(mapping.get(key, set())),
               "inventory_state": "MAPPED" if key in mapping else "UNMAPPED_REVIEW_REQUIRED"}
              for key in sorted(declarations)]
    report = {"baseline": BASELINE, "inventory_status": obj["inventory_status"],
              "feature_denominator": obj["denominator"], "feature_count": len(features),
              "feature_stages": dict(collections.Counter(e["stage"] for e in features.values())),
              "test_declarations": len(declarations), "mapped_declarations": len(mapping),
              "unmapped_declarations": len(declarations) - len(mapping),
              "parity_pass_declarations": len({e["python_test"] for e in load(REGISTRY / "parity.json")["entries"] if e["parity_status"] == "PASS"}),
              "notes": "Declaration counts are not collected cases or feature coverage; UNMAPPED must not be auto-executed."}
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (("registry-summary.json", report), ("test-ledger.json", ledger)):
        (args.out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
