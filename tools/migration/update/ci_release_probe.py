"""Offline regression checks for protected release CI. Never access GitHub."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ci_release as ci
import draft_release as draft
from prepare_release import public_der

SHA = "a" * 40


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
        jobs = {"total_count": 1, "jobs": [{"id": 8, "name": "reviewed-baseline (windows-2022, initial)",
                                           "conclusion": "failure"}]}
        log = (f"FAILED {ci.KNOWN_TEST}\nPermissionError: [WinError 5]\n"
               "projects.sqlite3.restoretmp\n1 failed, 67 passed\n").encode()
        with patch.object(ci, "api", return_value=jobs), patch.object(ci, "command", return_value=log):
            ci.legacy_failure(bad)
        with patch.object(ci, "api", return_value=jobs), patch.object(ci, "command", return_value=log + b"FAILED tests/test_other.py::test_error\n"):
            with self.assertRaises(ValueError):
                ci.legacy_failure(bad)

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
