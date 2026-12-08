"""Static triage of every test declaration. Never grants permission to run tests."""
from __future__ import annotations

import argparse
import ast
import collections
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    ledger = json.loads(args.ledger.read_text(encoding="utf-8"))
    by_file = collections.defaultdict(list)
    for row in ledger:
        by_file[row["test"].split("::", 1)[0]].append(row)
    declared_files = {x["path"] for x in inventory["test_declarations"]}
    assert set(by_file) == declared_files and sum(map(len, by_file.values())) == 1421
    modules = []
    for path, declarations in sorted(by_file.items()):
        tree = ast.parse((ROOT / path).read_bytes())
        imports = set()
        indicators = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(x.name for x in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imports.add(node.module)
            elif isinstance(node, ast.Call):
                call = ast.unparse(node.func)
                if "importorskip" in call:
                    indicators.add("OPTIONAL_IMPORT")
                if any(k in call for k in ("requests.", "httpx.", "urlopen", "socket.", "subprocess.", "os.system", ".launch", ".goto", ".publish", ".upload")):
                    indicators.add("REVIEW_SIDE_EFFECT_CALL")
                if "read_feature_source" in call:
                    indicators.add("SOURCE_CONTRACT")
        candidates = sorted({x.split(".")[1] for x in imports if x.startswith("full_cycle_app.") and len(x.split(".")) >= 2})
        if "PyQt6" in {x.split(".")[0] for x in imports}:
            indicators.add("QT_IMPORT")
        unmapped = sum(x["inventory_state"] != "MAPPED" for x in declarations)
        modules.append({"path": path, "declarations": len(declarations), "unmapped": unmapped,
                        "candidate_subsystems": candidates, "import_refs": sorted(imports),
                        "indicators": sorted(indicators), "execution_permission": "REQUIRES_EXPLICIT_REVIEW",
                        "test_refs": [x["test"] for x in declarations]})
    modules.sort(key=lambda x: (-x["unmapped"], x["path"]))
    out = {"baseline": inventory["baseline"], "module_count": len(modules),
           "declarations": sum(x["declarations"] for x in modules),
           "unmapped": sum(x["unmapped"] for x in modules), "modules": modules,
           "limits": "Import and call indicators are static hints, not semantic feature mapping, actual effects or safe-to-run certification."}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("FUUL_TRIAGE modules=%d declarations=%d unmapped=%d" % (out["module_count"], out["declarations"], out["unmapped"]))


if __name__ == "__main__":
    main()
