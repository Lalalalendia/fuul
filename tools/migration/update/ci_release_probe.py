"""Offline regression checks for protected release CI. Never access GitHub."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import ci_release as ci
import draft_release as draft
from prepare_release import public_der

SHA = "a" * 40


def write_baseline_fixture(root):
    (root / "reviewed.txt").write_text(
        f"FAILED {ci.KNOWN_TEST}\nPermissionError: [WinError 5]\n"
        "projects.sqlite3.restoretmp\n1 failed, 67 passed\n", encoding="utf-8")
    suite = ET.Element("testsuite")
    for number in range(67):
        ET.SubElement(suite, "testcase", name=f"test_ok_{number}")
    case = ET.SubElement(suite, "testcase", classname="tests.test_backup_optimized",
                         name=ci.KNOWN_TEST.split("::")[-1])
    ET.SubElement(case, "failure").text = "WinError 5: projects.sqlite3.restoretmp"
    ET.ElementTree(suite).write(root / "reviewed.xml", encoding="utf-8")
    (root / "reviewed-summary.json").write_text(json.dumps(
        {"count": 68, "passed": 67, "skipped": [], "exit_code": 1,
         "architecture_findings": 19, "architecture_exit_code": 1}), encoding="utf-8")
    (root / "restore-probe.json").write_text(json.dumps(
        {"platform": "Windows",
         "closed_connection": {"status": "PASS", "restored": ["projects.sqlite3"]},
         "open_connection": {"status": "REPRODUCED", "winerror": 5,
                             "marker_preserved": True, "retry_after_close": "PASS"},
         "multi_database_failure": {"retry": "PASS"}}), encoding="utf-8")


class ReleaseGateTests(unittest.TestCase):
    def test_only_exact_main_manual_dispatch_is_admitted(self):
        env = {"GITHUB_REPOSITORY": ci.REPO, "GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA}
        with patch.dict(os.environ, env), patch.object(ci, "provenance"), patch.object(ci, "committed_key"):
            ci.main_context(SHA, "0.2.0", "0.0.0")
            for name, value in (("GITHUB_REF", "refs/heads/feature"),
                                ("GITHUB_EVENT_NAME", "pull_request"),
                                ("GITHUB_REPOSITORY", "other/fuul"),
                                ("GITHUB_SHA", "b" * 40)):
                with patch.dict(os.environ, {name: value}), self.assertRaises(ValueError):
                    ci.main_context(SHA, "0.2.0", "0.0.0")
            with self.assertRaises(ValueError):
                ci.main_context(SHA, "0.2.0", "0.2.0")

    def test_exact_main_ci_not_pr_or_old_commit(self):
        good = {"head_sha": SHA, "head_branch": "main", "event": "push",
                "head_repository": {"full_name": ci.REPO}, "id": 1,
                "run_attempt": 1, "created_at": "2026-12-19T00:00:00Z",
                "status": "completed", "conclusion": "success"}
        bad = {**good, "id": 2, "event": "pull_request"}
        old = {**good, "id": 3, "head_sha": "b" * 40}
        with patch.object(ci, "api", return_value={"workflow_runs": [bad, old, good]}):
            self.assertEqual(ci.get_runs(ci.REQUIRED[0], SHA)["id"], 1)
        with patch.object(ci, "api", return_value={"workflow_runs": [bad, old]}):
            with self.assertRaises(ValueError):
                ci.get_runs(ci.REQUIRED[0], SHA)
        failed = {**good, "id": 4, "conclusion": "failure"}
        with patch.object(ci, "api", return_value={"workflow_runs": [good, failed]}):
            with self.assertRaises(ValueError):
                ci.acceptance(SHA, True)

    def test_legacy_waiver_is_explicit_and_exact(self):
        good = {"status": "completed", "conclusion": "success", "id": 1}
        bad = {"status": "completed", "conclusion": "failure", "id": 2, "run_attempt": 1}
        with patch.object(ci, "get_runs", side_effect=lambda workflow, _: bad if workflow == ci.LEGACY else good):
            with self.assertRaises(ValueError):
                ci.acceptance(SHA, False)
            with patch.object(ci, "legacy_failure") as gate:
                ci.acceptance(SHA, True)
                gate.assert_called_once_with(bad)

    def test_legacy_evidence_requires_exact_failure_and_closed_connection_proof(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_baseline_fixture(root)
            ci.verify_legacy_evidence(root)
            log = root / "reviewed.txt"
            original = log.read_text()
            log.write_text(original + "FAILED tests/test_other.py::test_error\n")
            with self.assertRaises(ValueError):
                ci.verify_legacy_evidence(root)
            log.write_text(original)
            xml = root / "reviewed.xml"
            suite = ET.parse(xml)
            ET.SubElement(suite.getroot().find("testcase"), "failure").text = "another failure"
            suite.write(xml)
            with self.assertRaises(ValueError):
                ci.verify_legacy_evidence(root)
            write_baseline_fixture(root)
            probe = root / "restore-probe.json"
            result = json.loads(probe.read_text())
            result["open_connection"]["retry_after_close"] = "FAIL"
            probe.write_text(json.dumps(result))
            with self.assertRaises(ValueError):
                ci.verify_legacy_evidence(root)

    def test_legacy_artifact_must_match_exact_run_and_attempt(self):
        run = {"id": 2, "run_attempt": 1, "head_sha": SHA}
        name = "python-baseline-windows-2022-initial"
        item = {"id": 15, "name": name, "expired": False, "size_in_bytes": 1000,
                "workflow_run": {"id": 2, "head_sha": SHA, "head_branch": "main"}}
        def artifacts(*items):
            return {"total_count": len(items), "artifacts": list(items)}
        with patch.object(ci, "api", return_value=artifacts(item)):
            self.assertEqual(ci.baseline_artifact(run)["id"], 15)
            with self.assertRaises(ValueError):
                ci.baseline_artifact({**run, "run_attempt": 2})
        for bad in ({**item, "expired": True},
                    {**item, "workflow_run": {**item["workflow_run"], "head_sha": "b" * 40}}):
            with patch.object(ci, "api", return_value=artifacts(bad)):
                with self.assertRaises(ValueError):
                    ci.baseline_artifact(run)
        with patch.object(ci, "api", return_value=artifacts(item, item)):
            with self.assertRaises(ValueError):
                ci.baseline_artifact(run)

    def test_exact_baseline_artifact_transport_and_job_step(self):
        run = {"id": 2, "run_attempt": 1, "head_sha": SHA}
        step = {"name": "Run python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch initial",
                "conclusion": "failure"}
        upload = {"name": "Run actions/upload-artifact@fixture", "conclusion": "success"}
        job = {"id": 8, "name": "reviewed-baseline (windows-2022, initial)",
               "conclusion": "failure", "steps": [step, upload]}
        item = {"id": 15, "name": "python-baseline-windows-2022-initial",
                "expired": False, "size_in_bytes": 1000,
                "workflow_run": {"id": 2, "head_sha": SHA, "head_branch": "main"}}
        def api(path):
            if "/jobs?" in path:
                return {"total_count": 1, "jobs": [job]}
            return {"total_count": 1, "artifacts": [item]}
        def download(args, timeout):
            self.assertEqual(args[:4], ["gh", "run", "download", "2"])
            self.assertEqual(args[args.index("--repo") + 1], ci.REPO)
            self.assertEqual(args[args.index("--name") + 1], item["name"])
            write_baseline_fixture(Path(args[args.index("--dir") + 1]))
            return b""
        with patch.object(ci, "api", side_effect=api), patch.object(ci, "command", side_effect=download) as command:
            ci.legacy_failure(run)
            command.assert_called_once()
            job["steps"].append({"name": "other failing step", "conclusion": "failure"})
            with self.assertRaises(ValueError):
                ci.legacy_failure(run)
            command.assert_called_once()

    def test_preflight_refuses_mutable_repository(self):
        with patch.dict(os.environ, {"FUUL_RELEASE_SETTINGS_TOKEN": "fixture"}), patch.object(ci, "api", return_value={"enabled": False}), patch.object(ci, "command") as command:
            with self.assertRaises(ValueError):
                ci.remote_preflight(SHA, "0.2.0", "0.0.0")
            command.assert_not_called()

    def test_settings_token_never_used_for_publication(self):
        with patch.dict(os.environ, {"FUUL_RELEASE_SETTINGS_TOKEN": "read-only-fixture", "GH_TOKEN": "job-fixture"}):
            with patch.object(draft.subprocess, "run") as run:
                run.return_value.stdout = b"{}"
                draft.command(["gh", "release", "edit", "v0.2.0"])
                self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"], "job-fixture")
                self.assertNotIn("FUUL_RELEASE_SETTINGS_TOKEN", run.call_args.kwargs["env"])
                draft.command(["gh", "api", "--method", "GET", "repos/" + ci.REPO + "/immutable-releases"], settings_read=True)
                self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"], "read-only-fixture")
                with self.assertRaises(ValueError):
                    draft.command(["gh", "api", "--method", "POST", "repos/" + ci.REPO + "/git/refs"], settings_read=True)

    def test_personal_acceptance_only_checks_current_workflows(self):
        with patch.object(ci, "get_runs", return_value={"status": "completed", "conclusion": "success", "id": 1}) as runs:
            ci.current_acceptance(SHA)
            self.assertEqual([call.args[0] for call in runs.call_args_list], list(ci.REQUIRED))
        with patch.object(ci, "get_runs", return_value={"status": "completed", "conclusion": "failure", "id": 1}):
            with self.assertRaises(ValueError):
                ci.current_acceptance(SHA)

    def test_personal_preflight_without_settings_token(self):
        refs = (SHA + "\trefs/heads/main\n").encode("ascii")
        with patch.dict(os.environ, {"FUUL_RELEASE_SETTINGS_TOKEN": ""}), patch.object(ci, "api", return_value=[]) as api, patch.object(ci, "command", return_value=refs):
            self.assertFalse(ci.remote_preflight(SHA, "0.2.0", "0.0.0", check_policy=False))
            api.assert_called_once_with("/releases?per_page=100", paginate=True)

    def test_plain_disposable_key_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "fixture.pem"
            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(source)],
                           check=True, timeout=30)
            secrets = {"RUNNER_TEMP": temp, "FUUL_PUBLISHER_PRIVATE_KEY": source.read_text(encoding="ascii"),
                       "FUUL_PUBLISHER_KEY_PASSWORD": ""}
            with patch.dict(os.environ, secrets):
                with ci.local_signer() as (key, exported):
                    directory = key.parent
                    self.assertEqual(public_der(source, private=True), public_der(exported))
                    self.assertNotIn("FUUL_PUBLISHER_PRIVATE_KEY", os.environ)
                self.assertFalse(directory.exists())
            self.assertEqual({p.name for p in root.iterdir()}, {"fixture.pem"})

    def test_encrypted_disposable_key_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "fixture.pem"
            public = root / "fixture.pub"
            env = {**os.environ, "FUUL_TEST_PASSPHRASE": "fixture-only-passphrase"}
            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-aes-256-cbc",
                            "-pass", "env:FUUL_TEST_PASSPHRASE", "-out", str(source)],
                           env=env, check=True, timeout=30)
            subprocess.run(["openssl", "pkey", "-in", str(source), "-passin",
                            "env:FUUL_TEST_PASSPHRASE", "-pubout", "-out", str(public)],
                           env=env, check=True, timeout=30)
            secrets = {"RUNNER_TEMP": temp, "FUUL_PUBLISHER_PRIVATE_KEY": source.read_text(encoding="ascii"),
                       "FUUL_PUBLISHER_KEY_PASSWORD": "fixture-only-passphrase"}
            with patch.dict(os.environ, secrets):
                with ci.local_signer() as (key, exported):
                    directory = key.parent
                    self.assertEqual(public_der(exported), public_der(public))
                    self.assertEqual(public_der(key, private=True), public_der(public))
                    self.assertNotIn("FUUL_PUBLISHER_PRIVATE_KEY", os.environ)
                    self.assertNotIn("FUUL_PUBLISHER_KEY_PASSWORD", os.environ)
                self.assertFalse(directory.exists())
            with patch.dict(os.environ, {**secrets, "FUUL_PUBLISHER_KEY_PASSWORD": "wrong-passphrase"}):
                with self.assertRaises(subprocess.CalledProcessError):
                    with ci.local_signer():
                        self.fail("wrong password accepted")
            self.assertEqual({p.name for p in root.iterdir()}, {"fixture.pem", "fixture.pub"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
