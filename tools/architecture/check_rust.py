#!/usr/bin/env python3
"""Measure formatted Rust; gate new/worsened debt against two real Git trees."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import io
import difflib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "architecture/rust-policy.toml"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def git(*args):
    return run("git", "-C", str(ROOT), *args, stdout=subprocess.PIPE).stdout


def export_rust(ref, dest):
    archive = git("archive", ref, "rust")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    return dest / "rust"


def source_files(root):
    return sorted(p for p in root.rglob("*.rs") if "target" not in p.relative_to(root).parts)


def format_tree(root, toolchain):
    run("cargo", f"+{toolchain}", "fmt", "--manifest-path", str(root / "Cargo.toml"), "--all")


def crate_inventory(root, policy):
    result = {}
    manifest = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    workspace_deps = manifest.get("workspace", {}).get("dependencies", {})
    for pattern in manifest["workspace"]["members"]:
        for folder in sorted(root.glob(pattern)):
            file = folder / "Cargo.toml"
            if not file.is_file():
                raise RuntimeError(f"workspace member missing Cargo.toml: {folder}")
            data = tomllib.loads(file.read_text(encoding="utf-8"))
            name = data["package"]["name"]
            deps = {}
            sections = [data, *data.get("target", {}).values()]
            for section in sections:
                for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
                    for alias, spec in section.get(kind, {}).items():
                        if isinstance(spec, dict) and spec.get("workspace"):
                            spec = workspace_deps[alias]
                        spec = spec if isinstance(spec, dict) else {}
                        dep = spec.get("package", alias)
                        deps[(dep, kind)] = alias.replace("-", "_")
            result[name] = {
                "folder": folder, "layer": policy["crate_layers"].get(name, "UNREGISTERED"),
                "dependencies": deps,
            }
    return result


def inventory(root, crates):
    """File-level modules. Declarations are containment, not dependency edges."""
    modules = {}
    for name, info in crates.items():
        folder = info["folder"]
        for p in source_files(folder):
            rel = p.relative_to(folder)
            parts = rel.with_suffix("").parts
            if not parts:
                continue
            test = info["layer"] in ("test", "tool") or parts[0] in ("tests", "benches", "examples")
            test |= len(parts) >= 2 and parts[:2] == ("src", "bin") and p.stem.endswith(("_probe", "_runner"))
            if parts[0] == "src":
                parts = parts[1:]
                if parts == ("lib",):
                    module = ()
                elif parts == ("main",):
                    module = ("@main",)
                elif parts and parts[0] == "bin":
                    module = ("@bin", *parts[1:])
                else:
                    module = parts[:-1] if parts[-1:] == ("mod",) else parts
            else:
                module = ("@" + parts[0], *parts[1:])
            key = p.relative_to(root.parent).as_posix()
            if (name, module) in modules:
                raise RuntimeError(f"duplicate module identity: {key}")
            modules[(name, module)] = {"path": p, "key": key, "test": test}
    return modules


def resolve(path, scope, crate, module, modules, aliases):
    """Resolve longest file module prefix; no type/trait inference."""
    if not path:
        return None
    root = module + tuple(scope)
    head, tail = path[0], tuple(path[1:])
    candidates = []
    if head == "crate":
        # Binary crate:: is the binary root, not the package's lib.
        target = module[:2] if module[:1] == ("@bin",) else module[:1] if module and module[0].startswith("@") else ()
        candidates = [(crate, target + tail)]
    elif head == "self":
        candidates = [(crate, root + tail)]
    elif head == "super":
        target = root[:-1]
        while tail[:1] == ("super",):
            target, tail = target[:-1], tail[1:]
        candidates = [(crate, target + tail)]
    elif head in aliases:
        candidates = [(aliases[head], tail)]
    else:
        # Unqualified sibling/child modules and local module paths.
        candidates = [(crate, root + tuple(path)), (crate, module[:-1] + tuple(path))]
    for target, parts in candidates:
        for i in range(len(parts), -1, -1):
            # Unqualified types must not resolve spuriously to crate root.
            if i == 0 and head not in ("crate", "self", "super") and head not in aliases:
                continue
            if i <= len(root) and target == crate and head not in ("crate", "self", "super") and parts[:i] == root[:i]:
                continue
            if (target, parts[:i]) in modules:
                return target, parts[:i]
    return None


def cyclic_edges(graph):
    """Each edge that participates in a cycle; additions cannot hide in an SCC."""
    def reaches(start, goal):
        pending, seen = [start], set()
        while pending:
            node = pending.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(graph.get(node, ()))
        return False

    return {(a, b) for a, targets in graph.items() for b in targets if reaches(b, a)}


def owner(crate, module, policy):
    if crate != "fuul-source-core" or not module or module[0].startswith("@"):
        return None
    return policy["source_owners"].get(module[0], "UNREGISTERED")


def measure(root, binary, policy):
    crates = crate_inventory(root, policy)
    modules = inventory(root, crates)
    ordered = sorted(modules.items(), key=lambda item: item[1]["key"])
    payload = "".join(json.dumps(info["path"].read_text(encoding="utf-8")) + "\n" for _, info in ordered)
    proc = run(str(binary), input=payload, encoding="utf-8", stdout=subprocess.PIPE)
    parsed = [json.loads(line) for line in proc.stdout.splitlines()]
    if len(parsed) != len(ordered):
        raise RuntimeError("AST scanner lost files")
    limits = policy["limits"]
    violations, warnings = {}, {}
    files, graph = {}, defaultdict(set)

    def limit(kind, key, value, warning, hard=None):
        if value > warning:
            warnings[f"{kind}:{key}"] = value
        if hard is not None and value > hard:
            violations[f"{kind}:{key}"] = value

    for name, info in crates.items():
        layer = info["layer"]
        if layer == "UNREGISTERED":
            violations[f"unregistered-crate:{name}"] = 1
        deps = info["dependencies"]
        external = {dep for dep, _ in deps if dep not in crates}
        limit("external-dependencies", name, len(external), limits["external_dependencies_warn"], limits["external_dependencies_max"])
        for dep, kind in deps:
            if dep in crates and kind != "dev-dependencies" and crates[dep]["layer"] not in policy["allowed_crate_layers"].get(layer, []):
                violations[f"crate-boundary:{name}->{dep}"] = 1

    for ((crate, module), info), result in zip(ordered, parsed):
        key = info["key"]
        if not result["ok"]:
            raise RuntimeError(f"cannot parse {key}: {result['error']}")
        facts = result["facts"]
        count = len(info["path"].read_text(encoding="utf-8").splitlines())
        test = info["test"]
        size = "test" if test else "production"
        limit("file-lines", key, count, limits[f"{size}_warn"], limits[f"{size}_max"])
        files[key] = {"lines": count, "kind": size, "public_api": facts["public_api"]}
        if test:
            continue
        this_owner = owner(crate, module, policy)
        if this_owner == "UNREGISTERED":
            violations[f"unregistered-module:{key}"] = 1
        aliases = {name.replace("-", "_"): name for name in crates}
        aliases.update({alias: dep for (dep, _), alias in crates[crate]["dependencies"].items() if dep in crates})
        for item in facts["paths"]:
            other = resolve(item["path"], item["scope"], crate, module, modules, aliases)
            if other is None or other == (crate, module) or modules[other]["test"]:
                continue
            target = modules[other]["key"]
            graph[key].add(target)
            other_owner = owner(*other, policy)
            if crate == other[0] and this_owner and other_owner and other_owner not in policy["allowed_source_owners"].get(this_owner, []):
                violations[f"module-boundary:{key}->{target}"] = 1
        for glob in facts["wildcards"]:
            label = "::".join(glob["scope"] + glob["path"])
            token = f"wildcard:{key}:{label}"
            violations[token] = violations.get(token, 0) + 1
        limit("public-api", key, facts["public_api"], limits["public_api_warn"])
        names = Counter()
        for f in facts["functions"]:
            name = f["name"]
            names[name] += 1
            label = f"{key}:{name}#{names[name]}"
            limit("function-lines", label, f["lines"], limits["function_warn"], limits["function_max"])
            limit("complexity", label, f["complexity"], limits["complexity_warn"], limits["complexity_max"])

    incoming = Counter(target for targets in graph.values() for target in targets)
    for key, info in files.items():
        if info["kind"] == "test":
            continue
        out, inc = len(graph[key]), incoming[key]
        info.update(fanout=out, fanin=inc, dependencies=sorted(graph[key]))
        limit("fanout", key, out, limits["fanout_warn"], limits["fanout_max"])
        limit("fanin", key, inc, limits["fanin_warn"])
    for a, b in cyclic_edges(graph):
        violations[f"cycle:{a}->{b}"] = 1
    return {"files": files, "warnings": warnings, "violations": violations}


def regressions(current, baseline):
    return {k: {"current": n, "baseline": baseline.get(k, 0)} for k, n in current.items() if n > baseline.get(k, 0)}


def rust_bytes(root):
    return {p.relative_to(root.parent).as_posix(): p.read_bytes() for p in source_files(root)}


def frozen_check(policy, base):
    errors = []
    ref = policy["python_reference"]
    changed = git("diff", "--name-only", ref, "HEAD", "--", "src", "tests", "scripts", "full_cycle_app99.zip")
    if changed:
        errors.append("immutable Python reference changed: " + changed.decode("utf-8", "replace"))
    migrations = git("diff", "--no-renames", "--name-only", "--diff-filter=MD", base, "HEAD", "--", "rust").decode().splitlines()
    errors.extend(f"existing migration modified/deleted: {p}" for p in migrations if "/migrations/" in p and p.endswith(".sql"))
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scanner", required=True, type=Path)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    policy = tomllib.loads(POLICY.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    binary = args.scanner.resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-rust-policy-") as tmp:
        tmp = Path(tmp)
        reports = {}
        snapshots = {}
        for label, ref in [("initial", policy["baseline"]), ("base", args.base), ("current", "HEAD")]:
            if ref in snapshots:
                reports[label], _ = snapshots[ref]
                continue
            root = export_rust(ref, tmp / label)
            raw = rust_bytes(root)
            format_tree(root, policy["toolchain"])
            formatted = rust_bytes(root)
            report = measure(root, binary, policy)
            snapshots[ref] = (report, raw)
            reports[label] = report
            if label == "current":
                original = raw
                formatted_current = formatted
        # All existing Rust files have been formatted in the mechanical commit.
        # Do not let either untouched or newly changed files drift afterwards.
        drift = sorted(k for k, value in original.items() if value != formatted_current[k])
        format_errors = drift
        # Diagnostic only: display the exact pinned formatter's required changes.
        for path in drift:
            print(''.join(difflib.unified_diff(
                original[path].decode('utf-8').splitlines(keepends=True),
                formatted_current[path].decode('utf-8').splitlines(keepends=True),
                fromfile=path, tofile=path + ' (rustfmt)',
            )))
        current = reports["current"]["violations"]
        blocking = {
            label: regressions(current, reports[label]["violations"])
            for label in ("initial", "base")
        }
        # Tool/test additions are also size-limited; they are excluded only
        # from production function and dependency rules.
        errors = frozen_check(policy, args.base)
        report = {"baseline": policy["baseline"], "base": args.base, "reports": reports, "regressions": blocking, "format_errors": format_errors, "format_debt": drift, "errors": errors}
        (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        summary = {
            "files": len(reports["current"]["files"]),
            "warnings": len(reports["current"]["warnings"]),
            "debt": len(current),
            "regressions": blocking,
            "format_errors": format_errors,
            "format_debt": len(drift),
            "errors": errors,
            "top_files": sorted(reports["current"]["files"].items(), key=lambda p: -p[1]["lines"])[:10],
            "debt_by_rule": dict(Counter(k.split(":", 1)[0] for k in current)),
            "violation_details": current,
            "cycle_edges": sorted(k.removeprefix("cycle:") for k in current if k.startswith("cycle:")),
            "fanout_violations": {k.removeprefix("fanout:"): v for k, v in current.items() if k.startswith("fanout:")},
        }
        print("ARCHSUMMARY " + json.dumps(summary, ensure_ascii=True))
        return int(bool(format_errors or errors or any(blocking.values())))


if __name__ == "__main__":
    raise SystemExit(main())
