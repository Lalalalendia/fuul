"""Read-only final draft/public release review. Never promotes a release.

Run from the owner-controlled reviewed checkout. Only a pinned publisher may
review a real release. A review digest binds the exact remote release and asset
identities to the locally verified six-asset set, not to an approval authority.
"""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from draft_release import REPO, REMOTE, command, tag_check, release_check, snapshot, check_download
from review_release import committed_key, inspect_release, is_hex

API_ROOT = "repos/" + REPO


def api(path, paginate=False):
    args = ["gh", "api", "--hostname", "github.com", "--method", "GET",
            "-H", "Accept: application/vnd.github+json",
            "-H", "X-GitHub-Api-Version: 2026-03-10"]
    if paginate:
        args += ["--paginate", "--slurp"]
    value = json.loads(command(args + [API_ROOT + path], settings_read=path == "/immutable-releases"))
    if paginate:
        if not isinstance(value, list) or any(not isinstance(page, list) for page in value):
            raise ValueError("invalid GitHub paginated response")
        return [item for page in value for item in page]
    if not isinstance(value, dict):
        raise ValueError("invalid GitHub response")
    return value


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("invalid remote release or asset id")
    return value


def checked_release(releases, report, published):
    tag = report["tag"]
    matches = [item for item in releases if item["tag_name"] == tag]
    if len(matches) != 1:
        raise ValueError("HOLD: expected exactly one matching remote release")
    selected = matches[0]
    identity = positive_id(selected["id"])
    if (selected["draft"] is not (not published)
            or selected["prerelease"] is not False
            or selected.get("immutable") is not published):
        raise ValueError("HOLD: unexpected draft/stable/immutable state")
    others = [item for item in releases if item["tag_name"] != tag]
    if any(item["id"] == identity for item in others):
        raise ValueError("HOLD: duplicate remote release identity")
    release_check(others, tag, report["previous"])
    return identity


def checked_assets(assets, expected):
    by_name = {}
    seen_ids = set()
    for asset in assets:
        name = asset["name"]
        identity = positive_id(asset["id"])
        if name not in expected or name in by_name or identity in seen_ids:
            raise ValueError("HOLD: unexpected or duplicate remote asset")
        spec = expected[name]
        if (asset["state"] != "uploaded" or type(asset["size"]) is not int
                or asset["size"] != spec["size"]
                or asset.get("digest") != "sha256:" + spec["sha256"]):
            raise ValueError("HOLD: remote asset metadata or digest differs")
        seen_ids.add(identity)
        by_name[name] = identity
    if set(by_name) != set(expected):
        raise ValueError("HOLD: missing remote assets")
    return by_name


def checked_latest(report, release_id, published):
    if not published and report["previous"] == "0.0.0":
        return
    latest = api("/releases/latest")
    expected = report["tag"] if published else "v" + report["previous"]
    if (latest["tag_name"] != expected or latest["draft"] is not False
            or latest["prerelease"] is not False
            or (published and latest["id"] != release_id)):
        raise ValueError("HOLD: latest channel does not match expected stable release")


def remote_state(report, published, check_policy=True):
    # Personal releases rely on the existing repository setting; they still
    # verify the actual immutable flag of the published release. Never change settings.
    if check_policy and api("/immutable-releases").get("enabled") is not True:
        raise ValueError("HOLD: repository release immutability is not enabled")
    tag = report["tag"]
    ref = "refs/tags/" + tag
    lines = command(["git", "ls-remote", REMOTE, "refs/heads/main", ref, ref + "^{}"])
    tag_check(lines.decode("ascii"), tag, report["commit"])
    releases = api("/releases?per_page=100", paginate=True)
    identity = checked_release(releases, report, published)
    assets = api(f"/releases/{identity}/assets?per_page=100", paginate=True)
    identities = checked_assets(assets, report["assets"])
    checked_latest(report, identity, published)
    return {"release_id": identity, "asset_ids": identities}


def review_digest(report, state):
    # Deliberately excludes mutable title/body, transient timestamps, and
    # draft/public state, so the exact same assets can be rechecked after
    # manual promotion. This is a digest, not a signature or release approval.
    bound = {"schema": 1, "repository": REPO, "tag": report["tag"],
             "commit": report["commit"], "previous": report["previous"],
             "publisher": report["public_key_sha256"], "assets": report["assets"],
             **state}
    raw = json.dumps(bound, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(b"FUUL-PROMOTION-REVIEW-V1\0" + raw).hexdigest()


def review_remote(report, download_dir, published=False, expected=None, check_policy=True):
    if report["pinned_publisher_checked"] is not True:
        raise ValueError("HOLD: fixture report cannot review real promotion")
    if published and expected is None:
        raise ValueError("post-publication review requires the approved draft review digest")
    if expected is not None and not is_hex(expected, 64):
        raise ValueError("invalid review digest")
    policy = {} if check_policy else {"check_policy": False}
    before = remote_state(report, published, **policy)
    review = review_digest(report, before)
    if expected is not None and review != expected:
        raise ValueError("HOLD: remote release differs from previously reviewed identity")
    download_dir.mkdir()
    command(["gh", "release", "download", report["tag"], "--repo", REPO,
             "--pattern", "*", "--dir", download_dir], timeout=1200)
    check_download(download_dir, report["assets"])
    if remote_state(report, published, **policy) != before:
        raise ValueError("HOLD: remote state changed during review")
    return {**before, "review_sha256": review, "remote_bytes_verified": True,
            "immutable_release": published, "latest_verified": published,
            "published": published, "publication_performed": False,
            "owner_publication_required": not published,
            "production_authority": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--publisher-fingerprint", required=True)
    parser.add_argument("--published", action="store_true")
    parser.add_argument("--expected-review-sha256")
    args = parser.parse_args()
    if args.published and args.expected_review_sha256 is None:
        parser.error("--published requires --expected-review-sha256")
    raw = committed_key(args.publisher_fingerprint)
    with tempfile.TemporaryDirectory(prefix="fuul-promotion-review-") as temp:
        temp = Path(temp)
        copied = temp / "release"
        snapshot(args.release, copied, args.version)
        report = inspect_release(copied, args.version, args.previous, args.commit, raw, pinned=True)
        result = review_remote(report, temp / "download", args.published, args.expected_review_sha256)
        print(json.dumps({**report, **result}))


if __name__ == "__main__":
    main()
