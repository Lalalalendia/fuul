"""Owner-operated GitHub draft release gate, never public promotion.

Default: offline plan using the committed publisher pin. Only an explicit
--create-draft and matching --confirm-tag can write to the fixed repository.
Use an owner-controlled clean checkout and a private, quiescent release input.
No private key, credential or token is accepted by this tool.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from prepare_release import MAX_MANIFEST, MAX_PACKAGE, digest, ordinary, version
from review_release import committed_key, expected_names, inspect_release

REPO = "Lalalalendia/fuul"
REMOTE = "https://github.com/" + REPO + ".git"


def command(args, timeout=120, settings_read=False):
    env = {**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1",
           "GH_NO_UPDATE_NOTIFIER": "1", "GIT_TERMINAL_PROMPT": "0"}
    settings_token = env.pop("FUUL_RELEASE_SETTINGS_TOKEN", None)
    if settings_read:
        if (args[:2] != ["gh", "api"] or args[-1] != "repos/" + REPO + "/immutable-releases"
                or "--method" not in args or args[args.index("--method") + 1] != "GET"):
            raise ValueError("settings token may only read FUUL immutable-release policy")
        if settings_token:
            env["GH_TOKEN"] = settings_token
    result = subprocess.run([str(x) for x in args], env=env, check=True,
                            capture_output=True, timeout=timeout)
    return result.stdout


def tag_check(lines, tag, commit):
    refs = {}
    for line in lines.splitlines():
        sha, name = line.split()
        if name in refs:
            raise ValueError("duplicate remote ref")
        refs[name] = sha
    name = "refs/tags/" + tag
    if refs.get("refs/heads/main") != commit or name not in refs:
        raise ValueError("HOLD: remote main or pre-existing tag differs")
    if refs.get(name + "^{}", refs[name]) != commit:
        raise ValueError("HOLD: remote tag does not identify reviewed commit")


def release_check(releases, tag, previous):
    if any(item["tag_name"] == tag for item in releases):
        raise ValueError("HOLD: release or draft already exists; no overwrite")
    published = [item["tag_name"] for item in releases
                 if not item["draft"] and not item["prerelease"]]
    if not published:
        if previous != "0.0.0":
            raise ValueError("HOLD: first stable release must use previous 0.0.0")
        return
    versions = []
    for existing in published:
        if not existing.startswith("v"):
            raise ValueError("HOLD: noncanonical existing stable tag")
        versions.append((version(existing[1:]), existing[1:]))
    if max(versions)[1] != previous or version(tag[1:]) <= max(versions)[0]:
        raise ValueError("HOLD: release is not newer than the existing stable history")


def remote_check(report):
    tag, commit = report["tag"], report["commit"]
    name = "refs/tags/" + tag
    lines = command(["git", "ls-remote", REMOTE, "refs/heads/main", name, name + "^{}"])
    tag_check(lines.decode("ascii"), tag, commit)
    pages = json.loads(command(["gh", "api", "--hostname", "github.com", "--paginate", "--slurp",
                                "repos/" + REPO + "/releases?per_page=100"]))
    release_check([item for page in pages for item in page], tag, report["previous"])


def snapshot(source, destination, release_version):
    names = expected_names(release_version)
    if not stat.S_ISDIR(ordinary(source).st_mode) or {p.name for p in source.iterdir()} != names:
        raise ValueError("expected exactly six ordinary release assets")
    destination.mkdir()
    for name in sorted(names):
        path = source / name
        meta = ordinary(path)
        cap = MAX_PACKAGE if name.endswith(".zip") else MAX_MANIFEST if name == "latest.json" else 64
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= cap:
            raise ValueError("release file outside snapshot budget")
        with path.open("rb") as src, (destination / name).open("xb") as dst:
            remaining = cap
            while block := src.read(min(65536, remaining + 1)):
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError("release file grew beyond snapshot budget")
                dst.write(block)


def check_download(downloaded, assets):
    if {p.name for p in downloaded.iterdir()} != set(assets):
        raise ValueError("draft contains missing or unexpected release assets")
    for name, spec in assets.items():
        path = downloaded / name
        meta = ordinary(path)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_size != spec["size"]
                or digest(path) != spec["sha256"]):
            raise ValueError("draft download differs from reviewed release")


def create_draft(report, snapshot_dir, download_dir):
    if report["pinned_publisher_checked"] is not True:
        raise ValueError("fixture review cannot authorize a draft")
    remote_check(report)
    tag = report["tag"]
    files = [snapshot_dir / name for name in sorted(report["assets"])]
    # No force, no clobber, no implicit tag creation and no public promotion.
    # An upload error leaves a draft for manual inspection, never auto-retry.
    command(["gh", "release", "create", tag, *files, "--repo", REPO,
             "--draft", "--verify-tag", "--title", "FUUL " + report["version"],
             "--notes", "Signed draft; source " + report["commit"]], timeout=1200)
    state = json.loads(command(["gh", "release", "view", tag, "--repo", REPO,
                                "--json", "tagName,isDraft,isPrerelease,url"]))
    if state["tagName"] != tag or state["isDraft"] is not True or state["isPrerelease"]:
        raise ValueError("HOLD: release is not the expected draft")
    download_dir.mkdir()
    command(["gh", "release", "download", tag, "--repo", REPO, "--pattern", "*",
             "--dir", download_dir], timeout=1200)
    check_download(download_dir, report["assets"])
    report.update({"draft_created": True, "download_verified": True,
                   "draft_url": state["url"], "published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--publisher-fingerprint", required=True)
    parser.add_argument("--create-draft", action="store_true")
    parser.add_argument("--confirm-tag")
    args = parser.parse_args()
    if args.create_draft != (args.confirm_tag is not None):
        parser.error("draft creation requires both --create-draft and --confirm-tag")
    if args.create_draft and args.confirm_tag != "v" + args.version:
        parser.error("explicit tag confirmation differs")
    raw = committed_key(args.publisher_fingerprint)
    with tempfile.TemporaryDirectory(prefix="fuul-reviewed-release-") as temp:
        temp = Path(temp)
        copied = temp / "release"
        snapshot(args.release, copied, args.version)
        report = inspect_release(copied, args.version, args.previous, args.commit, raw, pinned=True)
        report["draft_created"] = False
        report["download_verified"] = False
        if args.create_draft:
            create_draft(report, copied, temp / "download")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
