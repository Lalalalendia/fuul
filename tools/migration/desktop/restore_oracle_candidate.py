"""A/B diagnostic for the frozen SQLite restore test. Never changes the baseline."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[3]
TEST = "tests/test_backup_optimized.py"
CASE = "test_streamed_hashes_zip_and_restore_preserve_wal_commits"
ARCHIVE_HASH = "5fe66f6431d9c321590cecf4203f0009caed8f50a57f8cb4cf1d7ce7517df5fa"
OLD = b"    with sqlite3.connect(path) as conn:"


def run_case(root, out, label, content):
    root.mkdir()
    shutil.copytree(ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (root / "tests").mkdir()
    (root / TEST).write_bytes(content)
    home = root / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "TMP", "TEMP", "LANG", "LC_ALL"}}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "local"),
               APPDATA=str(home / "roaming"), FULL_CYCLE_DATA_DIR=str(root / "data"),
               PYTHONPATH=os.pathsep.join(str(root / p) for p in ("src", "tests")),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    xml = out / (label + ".xml")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools/migration/offline_pytest.py"), "-q", "-p", "no:cacheprovider",
         "--basetemp", str(root / "pytest"), "--junitxml", str(xml), TEST + "::" + CASE],
        cwd=root, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    log = proc.stdout + proc.stderr
    (out / (label + ".txt")).write_text(log, encoding="utf-8")
    cases = list(ET.parse(xml).iter("testcase"))
    assert len(cases) == 1 and cases[0].attrib["name"] == CASE, log
    failed = cases[0].find("failure") is not None
    assert cases[0].find("skipped") is None and cases[0].find("error") is None, log
    return {"exit_code": proc.returncode, "failed": failed,
            "winerror5": "[WinError 5]" in log, "replace_failed": "os.replace(temp_target, target)" in log,
            "test_sha256": hashlib.sha256(content).hexdigest()}


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    archive = ROOT / "full_cycle_app99.zip"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == ARCHIVE_HASH
    with zipfile.ZipFile(archive) as source:
        original = source.read(TEST)
    assert (ROOT / TEST).read_bytes() == original
    # Change only the two connection contexts in the targeted test, preserving
    # the transaction context (commit/rollback) as well as deterministic close.
    start = original.index(("def " + CASE + "(").encode())
    prefix, case = original[:start], original[start:]
    assert case.count(OLD) == 2 and b"\ndef test_" not in case
    candidate = prefix + case.replace(OLD, b"    with closing(sqlite3.connect(path)) as conn, conn:")
    candidate = candidate.replace(b"import hashlib", b"from contextlib import closing\nimport hashlib", 1)
    assert candidate != original
    with tempfile.TemporaryDirectory(prefix="fuul-restore-oracle-") as directory:
        root = Path(directory).resolve()
        before = run_case(root / "original", out, "original", original)
        after = run_case(root / "candidate", out, "candidate", candidate)
    result = {"platform": platform.system(), "original": before, "candidate": after,
              "baseline_unchanged": (ROOT / TEST).read_bytes() == original}
    (out / "comparison.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    assert result["baseline_unchanged"]
    assert after["exit_code"] == 0 and not after["failed"], result
    if platform.system() == "Windows":
        assert before["exit_code"] == 1 and before["failed"] and before["winerror5"] and before["replace_failed"], result
    else:
        assert before["exit_code"] == 0 and not before["failed"], result


if __name__ == "__main__":
    main()
