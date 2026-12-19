"""Protected FUUL CI signing and promotion. No production key in PR jobs.

The signed archive bytes must be the exact artifacts already verified by both
native jobs. The owner key is used only in the environment-protected signing
step; public verification and promotion never receive the private key.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from draft_release import REPO, REMOTE, command, create_draft, release_check, tag_check
from owner_signing import FINGERPRINT, fixture_review, read_json, sign, verify_delivery
from prepare_release import MAX_MANIFEST, provenance, version
from promotion_gate import api, review_remote
from review_release import PLATFORMS, committed_key, inspect_release, read_small


REQUIRED = (
    "repository-rules.yml", "rust-core.yml", "m10-updater.yml",
    "backup-policy.yml", "parity-lab.yml",
)
LEGACY = "python-baseline.yml"
KNOWN_TEST = "tests/test_backup_optimized.py::test_streamed_hashes_zip_and_restore_preserve_wal_commits"


def main_context(commit, release_version, previous):
    if (os.environ.get("GITHUB_REPOSITORY") != REPO
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_SHA") != commit):
        raise ValueError("production release requires explicit main workflow dispatch")
    provenance(commit)
    committed_key(FINGERPRINT)
    if version(release_version) <= version(previous):
        raise ValueError("stable version must increase")


def get_runs(workflow, commit, required=True):
    data = api(f"/actions/workflows/{workflow}/runs?head_sha={commit}&branch=main&per_page=100")
    runs = [r for r in data["workflow_runs"]
            if r["head_sha"] == commit and r["head_branch"] == "main"
            and r["event"] in ("push", "workflow_dispatch")
            and r.get("head_repository", {}).get("full_name") == REPO]
    if not runs:
        if not required:
            return None
        raise ValueError(f"HOLD: no main acceptance for {workflow} at {commit}")
    return max(runs, key=lambda r: (r["created_at"], r["id"], r["run_attempt"]))


def baseline_artifact(run):
    result = api(f"/actions/runs/{run['id']}/artifacts?per_page=100")
    artifacts = result["artifacts"]
    if len(artifacts) != result["total_count"]:
        raise ValueError("HOLD: incomplete legacy artifact inventory")
    name = "python-baseline-windows-2022-initial"
    names = {name + f"-attempt-{run['run_attempt']}"}
    # Compatibility with the original first-attempt baseline artifact.
    if run["run_attempt"] == 1:
        names.add(name)
    matching = [a for a in artifacts if a["name"] in names]
    if len(matching) != 1:
        raise ValueError("HOLD: missing or ambiguous legacy evidence artifact")
    item = matching[0]
    origin = item.get("workflow_run") or {}
    if (item.get("expired") is not False
            or type(item.get("size_in_bytes")) is not int
            or not 0 < item["size_in_bytes"] <= 16 * 1024 * 1024
            or origin.get("id") != run["id"]
            or origin.get("head_sha") != run["head_sha"]
            or origin.get("head_branch") != "main"):
        raise ValueError("HOLD: legacy evidence origin, retention or size differs")
    return item


def verify_legacy_evidence(directory):
    cap = 4 * 1024 * 1024
    log = read_small(directory / "reviewed.txt", cap)
    markers = (KNOWN_TEST, "PermissionError: [WinError 5]",
               "projects.sqlite3.restoretmp", "1 failed, 67 passed")
    if any(marker.encode("utf-8") not in log for marker in markers):
        raise ValueError("HOLD: legacy error differs from the documented failure")
    if any(KNOWN_TEST.encode() not in line for line in log.splitlines()
           if re.search(rb"FAILED tests/", line)):
        raise ValueError("HOLD: additional legacy test failure")
    raw = read_small(directory / "reviewed.xml", cap)
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError("HOLD: unexpected legacy JUnit declaration")
    cases = list(ET.fromstring(raw).iter("testcase"))
    failures = [case for case in cases if case.find("failure") is not None]
    if (len(cases) != 68 or len(failures) != 1
            or any(case.find("error") is not None or case.find("skipped") is not None
                   for case in cases)):
        raise ValueError("HOLD: unexpected JUnit counts or additional failures")
    case = failures[0]
    if (case.get("classname", "").split(".")[-1] != "test_backup_optimized"
            or case.get("name") != KNOWN_TEST.split("::")[-1]
            or "WinError 5" not in ET.tostring(case, encoding="unicode")
            or "projects.sqlite3.restoretmp" not in ET.tostring(case, encoding="unicode")):
        raise ValueError("HOLD: JUnit does not identify the exact accepted failure")
    summary = read_json(directory / "reviewed-summary.json")
    if any(summary.get(k) != v for k, v in
           {"count": 68, "passed": 67, "skipped": [], "exit_code": 1,
            "architecture_findings": 19, "architecture_exit_code": 1}.items()):
        raise ValueError("HOLD: legacy summary differs")
    probe = read_json(directory / "restore-probe.json")
    if (probe.get("platform") != "Windows"
            or probe.get("closed_connection") != {"status": "PASS", "restored": ["projects.sqlite3"]}
            or probe.get("open_connection") != {"status": "REPRODUCED", "winerror": 5,
                                                "marker_preserved": True, "retry_after_close": "PASS"}
            or probe.get("multi_database_failure", {}).get("retry") != "PASS"):
        raise ValueError("HOLD: independent restore diagnostic differs")


def legacy_failure(run):
    result = api(f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    jobs = result["jobs"]
    if len(jobs) != result["total_count"]:
        raise ValueError("incomplete legacy job inventory")
    failed = [j for j in jobs if j["conclusion"] != "success"]
    if (len(failed) != 1
            or failed[0]["name"] != "reviewed-baseline (windows-2022, initial)"
            or failed[0]["conclusion"] != "failure"):
        raise ValueError("HOLD: legacy baseline has unexpected unsuccessful jobs")
    steps = failed[0]["steps"]
    bad_steps = [step["name"] for step in steps
                 if step["conclusion"] not in ("success", "skipped")]
    if bad_steps != ["Run python tools/migration/audit_baseline.py --out baseline-evidence --run-reviewed --batch initial"]:
        raise ValueError("HOLD: unexpected failed baseline step")
    if not any(step["name"].startswith("Run actions/upload-artifact@")
               and step["conclusion"] == "success" for step in steps):
        raise ValueError("HOLD: no successful legacy evidence upload")
    item = baseline_artifact(run)
    # Use GitHub's artifact transport, not the job-log endpoint which can
    # fail on the temporary download redirect. Artifacts are scoped to the
    # exact main run/attempt, and nothing downloaded is executed.
    with tempfile.TemporaryDirectory(prefix="fuul-baseline-evidence-") as temp:
        directory = Path(temp)
        command(["gh", "run", "download", str(run["id"]), "--repo", REPO,
                 "--name", item["name"], "--dir", directory], timeout=120)
        if baseline_artifact(run)["id"] != item["id"]:
            raise ValueError("HOLD: legacy evidence changed during download")
        verify_legacy_evidence(directory)
    print("OWNER ACCEPTANCE: documented Python baseline remains FAILURE; not a passed test")


def current_acceptance(commit):
    for workflow in REQUIRED:
        run = get_runs(workflow, commit)
        if run["status"] != "completed" or run["conclusion"] != "success":
            raise ValueError(f"HOLD: {workflow} not successful at {commit}")
        print(f"PASS {workflow} run {run['id']}")


def acceptance(commit, accept_legacy):
    current_acceptance(commit)
    run = get_runs(LEGACY, commit)
    if run["status"] != "completed":
        raise ValueError("HOLD: frozen Python baseline not complete")
    if run["conclusion"] != "success":
        if not accept_legacy or run["conclusion"] != "failure":
            raise ValueError("HOLD: frozen Python baseline not accepted by owner")
        legacy_failure(run)


def remote_preflight(commit, release_version, previous, check_policy=True):
    if check_policy:
        if not os.environ.get("FUUL_RELEASE_SETTINGS_TOKEN"):
            raise ValueError("HOLD: protected read-only release settings token is required")
        if api("/immutable-releases").get("enabled") is not True:
            raise ValueError("HOLD: enable GitHub immutable releases before production signing")
    tag = "v" + release_version
    name = "refs/tags/" + tag
    lines = command(["git", "ls-remote", REMOTE, "refs/heads/main", name, name + "^{}"])
    refs = dict(line.split()[::-1] for line in lines.decode("ascii").splitlines())
    if refs.get("refs/heads/main") != commit:
        raise ValueError("HOLD: main changed since this build")
    if name in refs:
        tag_check(lines.decode("ascii"), tag, commit)
    release_check(api("/releases?per_page=100", paginate=True), tag, previous)
    return name in refs


@contextmanager
def local_signer():
    # The personal workflow uses a single GitHub-encrypted environment secret.
    # Retain the encrypted PEM + password form for existing offline tooling.
    # Neither key nor password reaches a command argument or artifact.
    pem = os.environ.pop("FUUL_PUBLISHER_PRIVATE_KEY", "").strip()
    password = os.environ.pop("FUUL_PUBLISHER_KEY_PASSWORD", "")
    encrypted = (pem.startswith("-----BEGIN ENCRYPTED PRIVATE KEY-----")
                 and pem.endswith("-----END ENCRYPTED PRIVATE KEY-----"))
    plain = (pem.startswith("-----BEGIN PRIVATE KEY-----")
             and pem.endswith("-----END PRIVATE KEY-----"))
    if not (plain or (encrypted and password)):
        raise ValueError("publisher PKCS#8 PEM is required; encrypted PEM also requires its password")
    with tempfile.TemporaryDirectory(prefix="fuul-ci-key-", dir=os.environ["RUNNER_TEMP"]) as temp:
        root = Path(temp)
        source, key, public = (root / name for name in ("source.pem", "private.pem", "public.pem"))
        with os.fdopen(os.open(source, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(pem.encode("ascii") + b"\n")
        env = dict(os.environ)
        command_args = ["openssl", "pkey", "-in", str(source), "-out", str(key)]
        if encrypted:
            env["FUUL_OPENSSL_PASSWORD"] = password
            command_args += ["-passin", "env:FUUL_OPENSSL_PASSWORD"]
        pem = password = ""
        try:
            subprocess.run(command_args, env=env, stdin=subprocess.DEVNULL, check=True, timeout=30)
        finally:
            env.pop("FUUL_OPENSSL_PASSWORD", None)
        key.chmod(0o600)
        subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public)],
                       stdin=subprocess.DEVNULL, check=True, timeout=30)
        yield key, public


def verify_signed(candidate, release, commit, release_version, previous):
    original = fixture_review(candidate, release_version, previous, commit)
    evidence = read_json(candidate / "owner-input.json", MAX_MANIFEST)
    manifest = read_json(candidate / "release/latest.json", MAX_MANIFEST)
    if (evidence.get("assets") != original["assets"]
            or evidence.get("commit") != commit or evidence.get("version") != release_version
            or evidence.get("previous") != previous
            or evidence.get("publisher_fingerprint") != FINGERPRINT
            or evidence.get("stable_updater") is not True):
        raise ValueError("owner input differs from verified release")
    for platform in PLATFORMS:
        verify_delivery(evidence["deliveries"][platform], manifest, platform)
    report = inspect_release(release, release_version, previous, commit,
                             committed_key(FINGERPRINT), pinned=True)
    for name in report["assets"]:
        if (name.endswith(".zip") or name == "latest.json") and report["assets"][name] != original["assets"][name]:
            raise ValueError("signed manifest or ZIP differs from accepted build")
    return report


def publish(args):
    report = verify_signed(args.candidate, args.release, args.commit, args.version, args.previous)
    personal = getattr(args, "personal_release", False)
    if personal:
        current_acceptance(args.commit)
        existing = remote_preflight(args.commit, args.version, args.previous, check_policy=False)
    else:
        acceptance(args.commit, args.accept_known_legacy_failure)
        existing = remote_preflight(args.commit, args.version, args.previous)
    tag = report["tag"]
    if not existing:
        command(["gh", "api", "--method", "POST", f"repos/{REPO}/git/refs",
                 "-f", f"ref=refs/tags/{tag}", "-f", f"sha={args.commit}"])
    with tempfile.TemporaryDirectory(prefix="fuul-ci-publish-") as temp:
        root = Path(temp)
        create_draft(report, args.release.resolve(), root / "draft-download")
        policy = {"check_policy": False} if personal else {}
        review = review_remote(report, root / "draft-review", **policy)
        print("PASS exact immutable-release draft asset review", flush=True)
        command(["gh", "release", "edit", tag, "--repo", REPO,
                 "--draft=false", "--latest"], timeout=120)
        # Publication has occurred at this point; a subsequent error is a
        # verification failure, never an instruction to overwrite or retry.
        print("Published " + tag + "; checking immutable public bytes", flush=True)
        final = review_remote(report, root / "public-review", published=True,
                              expected=review["review_sha256"], **policy)
    print(json.dumps({**report, **final, "publication_performed": True}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op", choices=("preflight", "sign", "verify", "publish"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--accept-known-legacy-failure", action="store_true")
    parser.add_argument("--personal-release", action="store_true",
                        help="Use current Rust acceptance and the existing immutable release setting without an administrative token")
    args = parser.parse_args()
    main_context(args.commit, args.version, args.previous)
    if args.op == "preflight":
        if args.personal_release:
            current_acceptance(args.commit)
            remote_preflight(args.commit, args.version, args.previous, check_policy=False)
        else:
            acceptance(args.commit, args.accept_known_legacy_failure)
            remote_preflight(args.commit, args.version, args.previous)
    elif args.op == "sign":
        with local_signer() as (key, public):
            sign(SimpleNamespace(candidate=args.candidate, out=args.release,
                                 private_key=key, public_key=public))
        verify_signed(args.candidate, args.release, args.commit, args.version, args.previous)
    elif args.op == "verify":
        print(json.dumps(verify_signed(args.candidate, args.release,
                                      args.commit, args.version, args.previous)))
    else:
        publish(args)


if __name__ == "__main__":
    main()
