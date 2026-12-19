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

from draft_release import REPO, REMOTE, command, create_draft, release_check, tag_check
from owner_signing import FINGERPRINT, fixture_review, read_json, sign, verify_delivery
from prepare_release import MAX_MANIFEST, provenance, version
from promotion_gate import api, review_remote
from review_release import PLATFORMS, committed_key, inspect_release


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


def get_runs(workflow, commit):
    data = api(f"/actions/workflows/{workflow}/runs?head_sha={commit}&branch=main&per_page=100")
    runs = [r for r in data["workflow_runs"]
            if r["head_sha"] == commit and r["head_branch"] == "main"
            and r["event"] in ("push", "workflow_dispatch")
            and r.get("head_repository", {}).get("full_name") == REPO]
    if not runs:
        raise ValueError(f"HOLD: no main acceptance for {workflow} at {commit}")
    return max(runs, key=lambda r: (r["created_at"], r["id"], r["run_attempt"]))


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
    log = command(["gh", "api", f"repos/{REPO}/actions/jobs/{failed[0]['id']}/logs"])
    if len(log) > 16 * 1024 * 1024:
        raise ValueError("legacy job log outside review budget")
    markers = (KNOWN_TEST, "PermissionError: [WinError 5]",
               "projects.sqlite3.restoretmp", "1 failed, 67 passed")
    if any(marker.encode("utf-8") not in log for marker in markers):
        raise ValueError("HOLD: legacy error differs from the documented failure")
    if any(KNOWN_TEST.encode() not in line for line in log.splitlines()
           if re.search(rb"FAILED tests/", line)):
        raise ValueError("HOLD: additional legacy test failure")
    print("OWNER ACCEPTANCE: documented Python baseline remains FAILURE; not a passed test")


def acceptance(commit, accept_legacy):
    for workflow in REQUIRED:
        run = get_runs(workflow, commit)
        if run["status"] != "completed" or run["conclusion"] != "success":
            raise ValueError(f"HOLD: {workflow} not successful at {commit}")
        print(f"PASS {workflow} run {run['id']}")
    run = get_runs(LEGACY, commit)
    if run["status"] != "completed":
        raise ValueError("HOLD: frozen Python baseline not complete")
    if run["conclusion"] != "success":
        if not accept_legacy or run["conclusion"] != "failure":
            raise ValueError("HOLD: frozen Python baseline not accepted by owner")
        legacy_failure(run)


def remote_preflight(commit, release_version, previous):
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
    # Environment-protected secrets are consumed once; neither value reaches
    # a command argument, the checkout, a log, or an uploaded artifact.
    encrypted = os.environ.pop("FUUL_PUBLISHER_PRIVATE_KEY", "")
    password = os.environ.pop("FUUL_PUBLISHER_KEY_PASSWORD", "")
    if (not encrypted.startswith("-----BEGIN ENCRYPTED PRIVATE KEY-----")
            or not encrypted.rstrip().endswith("-----END ENCRYPTED PRIVATE KEY-----")
            or not password):
        raise ValueError("encrypted publisher PEM and password secrets are required")
    with tempfile.TemporaryDirectory(prefix="fuul-ci-key-", dir=os.environ["RUNNER_TEMP"]) as temp:
        root = Path(temp)
        source, key, public = (root / name for name in ("encrypted.pem", "private.pem", "public.pem"))
        with os.fdopen(os.open(source, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(encrypted.encode("ascii") + b"\n")
        env = {**os.environ, "FUUL_OPENSSL_PASSWORD": password}
        encrypted = password = ""
        try:
            subprocess.run(["openssl", "pkey", "-in", str(source),
                            "-passin", "env:FUUL_OPENSSL_PASSWORD", "-out", str(key)],
                           env=env, stdin=subprocess.DEVNULL, check=True, timeout=30)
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
    acceptance(args.commit, args.accept_known_legacy_failure)
    existing = remote_preflight(args.commit, args.version, args.previous)
    tag = report["tag"]
    if not existing:
        command(["gh", "api", "--method", "POST", f"repos/{REPO}/git/refs",
                 "-f", f"ref=refs/tags/{tag}", "-f", f"sha={args.commit}"])
    with tempfile.TemporaryDirectory(prefix="fuul-ci-publish-") as temp:
        root = Path(temp)
        create_draft(report, args.release.resolve(), root / "draft-download")
        review = review_remote(report, root / "draft-review")
        print("PASS exact immutable-release draft asset review", flush=True)
        command(["gh", "release", "edit", tag, "--repo", REPO,
                 "--draft=false", "--latest"], timeout=120)
        # Publication has occurred at this point; a subsequent error is a
        # verification failure, never an instruction to overwrite or retry.
        print("Published " + tag + "; checking immutable public bytes", flush=True)
        final = review_remote(report, root / "public-review", published=True,
                              expected=review["review_sha256"])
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
    args = parser.parse_args()
    main_context(args.commit, args.version, args.previous)
    if args.op == "preflight":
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
