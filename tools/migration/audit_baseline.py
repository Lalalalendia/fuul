"""Read-only inventory of immutable FUUL Python baseline; optional reviewed local tests."""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_SHA256 = "5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa"
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
REVIEWED = (
    "test_startup_backup_guard.py", "test_adaptive_key_spend.py",
    "test_backup_optimized.py", "test_db_backup_retention.py",
    "test_backup_idle_policy.py", "test_ui_backup_nonblocking_contract.py",
    "test_boosty_worker_safety_v3.py",
    "test_boosty_publication_sequence_v4.py",
    "test_boosty_title_limit_v5.py",
    "test_account_switch_nonblocking.py",
    "test_alignment_term_qc_priority.py",
    "test_project_translation_prompt.py",
    "test_source_chapter_order_guard.py",
    "test_source_domain_circuit_breaker.py",
)

BATCH3 = (
    "test_runtime_data_location.py",
    "test_activity_registry.py",
    "test_automation_run_persistence.py",
    "test_api_key_bulk_parser.py",
    "test_api_key_storage_validation.py",
    "test_legacy_gemini_key_import.py",
    "test_source_identity_dedup.py",
    "test_source_chapter_title_dedup.py",
    "test_source_chapter_storage.py",
    "test_publish_continuity_warning.py",
    "test_rulate_rate_control.py",
    "test_source_missing_page_detection.py",
)

BATCH4 = (
    "test_account_catalog_auto_archive.py",
    "test_account_full_sync_persistence.py",
    "test_incremental_qc_fingerprint.py",
    "test_qc_persistence_batching.py",
    "test_publisher_boundary.py",
    "test_reimport_qc_unified.py",
    "test_source_http_transport.py",
    "test_source_http_first_chunking.py",
    "test_rulate_editor_layout_recovery.py",
    "test_rulate_statistics.py",
    "test_translation_editor_replace.py",
    "test_translation_editor_russian_titles.py",
    "test_translation_editor_chapter_reorder.py",
    "test_translation_failed_retry.py",
    "test_statistics_chart_utils.py",
    "test_statistics_charts_and_ads.py",
    "test_boosty_queue_repository.py",
    "test_runtime_worker_lifecycle_regressions.py",
)

BATCH5 = (
    "test_translation_response_identity_normalization.py",
    "test_translation_text_salvage.py",
    "test_translation_storage.py",
    "test_glossary_matcher_hot_path.py",
    "test_source_toc_duplicate_titles.py",
    "test_source_request.py",
    "test_rulate_project_resolver.py",
    "test_translation_cost_authority.py",
)

BATCH6 = (
    "test_101kanshu_source_parser.py",
    "test_101kks_source_cleanup.py",
    "test_ffxs8_source_profile.py",
    "test_fictionzone_source_profile.py",
    "test_greatlyname_source_profile.py",
    "test_ixdzs8_source_parser.py",
    "test_ixdzs_tw_source_parser.py",
    "test_nana00_source_parser.py",
    "test_qidiy_source_parser.py",
    "test_ttks_site_profile.py",
    "test_twbook_site_profile.py",
    "test_twkan_source_parser.py",
    "test_xqishuta_source_parser.py",
    "test_timotxt_source_normalization.py",
    "test_source_common_reader_cleanup.py",
)

BATCH7 = (
    "test_boosty_chapter_counts.py",
    "test_boosty_file_books.py",
    "test_boosty_manager.py",
    "test_boosty_optional_tag.py",
    "test_boosty_planning.py",
    "test_boosty_repository.py",
    "test_boosty_run_journal_v3.py",
    "test_boosty_shared_rulate_accounts.py",
    "test_boosty_single_post_controller_v3.py",
    "test_boosty_txt_export.py",
    "test_source_catalog_invariants.py",
    "test_source_chunk_soft_errors.py",
    "test_source_http_first_catalog.py",
    "test_source_parser_structure.py",
)

BATCH8 = (
    "test_special_chapter_titles.py",
    "test_publish_picker_russian_title_status.py",
    "test_chapter_exchange.py",
    "test_translation_compact_atom_protocol.py",
    "test_translation_contamination_guards.py",
    "test_translation_debt_scope_isolation.py",
    "test_translation_pack_scope_isolation.py",
    "test_translation_recovery_false_positive_regression.py",
    "test_translation_r1516_cleanup.py",
    "test_translation_r1517_source_reflow.py",
    "test_translation_r1519_publication_boundary.py",
    "test_glossary_multi_evidence.py",
    "test_glossary_runtime_quality_contracts.py",
    "test_glossary_generation_contract.py",
    "test_translation_epub_bridge.py",
    "test_translation_packing_telemetry.py",
)

def included(p):
    return "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")

def test_declarations(tree):
    result = []
    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.parents = []
        def visit_ClassDef(self, node):
            self.parents.append(node.name)
            self.generic_visit(node)
            self.parents.pop()
        def visit_FunctionDef(self, node):
            if node.name.startswith("test_"):
                result.append({"symbol": "::".join([*self.parents, node.name]), "line": node.lineno})
            self.parents.append(node.name)
            self.generic_visit(node)
            self.parents.pop()
        visit_AsyncFunctionDef = visit_FunctionDef
    Visitor().visit(tree)
    return result

def inventory():
    archive = ROOT / "full_cycle_app99.zip"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == ARCHIVE_SHA256, "archive digest mismatch"
    files, tests, imports = [], [], collections.defaultdict(set)
    groups = collections.Counter()
    errors = []
    expected = set()
    with zipfile.ZipFile(archive) as source:
        for entry in sorted(source.infolist(), key=lambda x: x.filename):
            p = PurePosixPath(entry.filename)
            if entry.is_dir() or not included(p):
                continue
            assert not p.is_absolute() and ".." not in p.parts and chr(92) not in entry.filename
            assert p.parts[0] in ("src", "tests", "scripts") and str(p) not in expected
            expected.add(str(p))
            data = source.read(entry)
            disk = ROOT.joinpath(*p.parts)
            assert not disk.is_symlink() and disk.read_bytes() == data, f"source mismatch: {p}"
            record = {"path": str(p), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            files.append(record)
            if p.suffix != ".py":
                continue
            group = p.parts[2] if p.parts[0] == "src" and len(p.parts) > 3 else p.parts[0]
            groups[group] += 1
            try:
                tree = ast.parse(data, filename=str(p))
            except SyntaxError as exc:
                errors.append({"file": str(p), "error": str(exc)})
                continue
            record["lines"] = len(data.splitlines())
            if p.parts[0] == "tests":
                tests.extend({"path": str(p), **x} for x in test_declarations(tree))
            if group == "_vendor":
                continue
            for node in ast.walk(tree):
                roots = []
                if isinstance(node, ast.Import):
                    roots = [x.name.split(".")[0] for x in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    roots = [node.module.split(".")[0]]
                for name in roots:
                    if name not in sys.stdlib_module_names and name not in {"full_cycle_app", "source_contracts", "tests", "src"}:
                        imports[name].add(str(p))
    actual = {p.relative_to(ROOT).as_posix() for prefix in ("src", "tests", "scripts")
              for p in (ROOT / prefix).rglob("*") if p.is_file() and included(p.relative_to(ROOT))}
    assert actual == expected, {"added": sorted(actual - expected), "missing": sorted(expected - actual)}
    assert len(files) == 828 and sum(x["bytes"] for x in files) == 8985394
    assert sum(groups.values()) == 814 and len(tests) == 1421
    assert not errors, errors
    return {"baseline": BASELINE, "archive_sha256": ARCHIVE_SHA256, "files": files,
            "python_modules_by_group": dict(sorted(groups.items())), "test_declarations": tests,
            "nonstdlib_import_candidates": {k: sorted(v) for k, v in sorted(imports.items())},
            "syntax_errors": errors, "notes": "AST declarations are not pytest collected cases. Import candidates are not a dependency lock."}

def run_reviewed(out, batch):
    selected, expected = {'initial': (REVIEWED, 68), 'batch3': (BATCH3, 67), 'batch4': (BATCH4, 73), 'batch5': (BATCH5, 42), 'batch6': (BATCH6, 105), 'batch7': (BATCH7, 67), 'batch8': (BATCH8, 121)}[batch]
    # Disposable copy, no inherited API tokens or repository credentials; only reviewed tests.
    with tempfile.TemporaryDirectory(prefix="fuul-baseline-") as directory:
        root = Path(directory)
        for folder in ("src", "tests", "scripts"):
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        home = root / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "TMP", "TEMP", "LANG", "LC_ALL"}}
        env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "local"),
                   APPDATA=str(home / "roaming"), FULL_CYCLE_DATA_DIR=str(root / "data"),
                   PYTHONPATH=os.pathsep.join(str(root / p) for p in ("src", "tests")),
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        arch = subprocess.run([sys.executable, "scripts/check_architecture.py"], cwd=root, env=env,
                              capture_output=True, encoding="utf-8", timeout=120)
        (out / "architecture.txt").write_text(arch.stdout + arch.stderr, encoding="utf-8")
        findings = [line for line in arch.stdout.splitlines() if line.startswith(" - ")]
        assert arch.returncode == 1 and len(findings) == 19, "architecture baseline changed; investigate"
        cmd = [sys.executable, str(ROOT / "tools/migration/offline_pytest.py"), "-q", "-p", "no:cacheprovider",
               "--basetemp", str(root / "pytest"), "--junitxml", str(out / "reviewed.xml"),
               *["tests/" + name for name in selected]]
        result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=180)
        (out / "reviewed.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
        print(result.stdout, result.stderr)
        import xml.etree.ElementTree as ET
        xml = ET.parse(out / "reviewed.xml")
        cases = list(xml.iter("testcase"))
        passed = sum(not any(c.find(tag) is not None for tag in ("failure", "error", "skipped")) for c in cases)
        skipped_cases = [c.attrib["classname"] + "::" + c.attrib["name"] for c in cases if c.find("skipped") is not None]
        # No blanket xfail: only the precisely documented absent-Qt case may skip in batch8.
        allowed_skip = "tests.test_glossary_runtime_quality_contracts::test_effective_glossary_preserves_scope_authority_and_available_provenance"
        valid_skips = not skipped_cases or (batch == "batch8" and skipped_cases == [allowed_skip]
            and any(c.find("skipped") is not None and "No module named 'PyQt6'" in c.find("skipped").attrib.get("message", "") for c in cases))
        summary = {"selected": list(selected), "count": len(cases), "passed": passed, "skipped": skipped_cases,
                   "exit_code": result.returncode, "architecture_findings": len(findings),
                   "architecture_exit_code": arch.returncode}
        (out / "reviewed-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        # Run an independent restore diagnostic even when an original test fails.
        probe = subprocess.run([sys.executable, str(ROOT / "tools/migration/probe_restore.py")],
                               cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=180)
        (out / "restore-probe.json").write_text(probe.stdout, encoding="utf-8")
        (out / "restore-probe-stderr.txt").write_text(probe.stderr, encoding="utf-8")
        print(probe.stdout, probe.stderr)
        return 0 if result.returncode == 0 and len(cases) == expected and passed + len(skipped_cases) == expected and valid_skips and probe.returncode == 0 else 1

def main():
    # The outer runner must preserve Unicode even when Windows CI redirects stdout to cp1252.
    # Raw UTF-8 test logs/JUnit are saved before printing; never suppress test failures.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--run-reviewed", action="store_true")
    parser.add_argument("--batch", choices=("initial", "batch3", "batch4", "batch5", "batch6", "batch7", "batch8"), default="initial")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    data = inventory()
    env = {"python": sys.version, "platform": platform.platform(), "sqlite": sqlite3.sqlite_version,
           "packages": sorted({(x.metadata["Name"], x.version) for x in importlib.metadata.distributions()})}
    (out / "inventory.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "environment.json").write_text(json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FUUL_BASELINE files=828 python=814 test_declarations=1421 syntax_errors=0")
    return run_reviewed(out, args.batch) if args.run_reviewed else 0

if __name__ == "__main__":
    raise SystemExit(main())
