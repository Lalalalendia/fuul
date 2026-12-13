"""Acceptance of all-asset offline review and draft policy; no GitHub writes."""
import hashlib
import json
import sys

from draft_release import release_check, tag_check, check_download, create_draft
from prepare_release import ROOT
from promotion_probe import exercise as exercise_promotion


def refused(action):
    try:
        action()
    except ValueError:
        return
    raise AssertionError("invalid release state unexpectedly accepted")


def policy_checks(report, output):
    tag, commit = report["tag"], report["commit"]
    ref = "refs/tags/" + tag
    tag_check(f"{commit}\trefs/heads/main\n{commit}\t{ref}\n", tag, commit)
    tag_check(f"{commit}\trefs/heads/main\n{'0' * 40}\t{ref}\n{commit}\t{ref}^{{}}\n",
              tag, commit)
    refused(lambda: tag_check(f"{commit}\trefs/heads/main\n", tag, commit))
    refused(lambda: tag_check(f"{commit}\trefs/heads/main\n{'0' * 40}\t{ref}\n", tag, commit))
    release_check([], tag, "0.0.0")
    release_check([{"tag_name": "v0.1.0", "draft": False, "prerelease": False}], tag, "0.1.0")
    refused(lambda: release_check([], tag, "0.1.0"))
    refused(lambda: release_check([{"tag_name": tag, "draft": True, "prerelease": False}],
                                  tag, "0.0.0"))
    refused(lambda: release_check([{"tag_name": "v0.3.0", "draft": False, "prerelease": False}],
                                  tag, "0.1.0"))
    check_download(output, report["assets"])
    # Fixture report must fail before any GitHub command or write.
    refused(lambda: create_draft(report, output, output.parent / "unused-download"))


def exercise(root, output, raw, commit, run):
    command = [sys.executable, ROOT / "tools/migration/update/review_release.py",
               "--release", output, "--version", "0.2.0", "--previous", "0.1.0",
               "--commit", commit, "--fixture-public-key", raw]
    report = json.loads(run(command))
    assert len(report["assets"]) == 6 and report["published"] is False
    assert report["pinned_publisher_checked"] is False
    policy_checks(report, output)
    exercise_promotion(root, output, report)
    for name in sorted(report["assets"]):
        path = output / name
        data = path.read_bytes()
        changed = bytearray(data)
        changed[len(changed) // 2] ^= 1
        path.write_bytes(changed)
        try:
            run(command, ok=False)
        finally:
            path.write_bytes(data)
    extra = output / "unexpected.txt"
    extra.write_text("not a release asset", encoding="utf-8")
    try:
        run(command, ok=False)
    finally:
        extra.unlink()
    pinned = command.copy()
    i = pinned.index("--fixture-public-key")
    pinned[i:] = ["--publisher-fingerprint", hashlib.sha256(raw.read_bytes()).hexdigest()]
    run(pinned, ok=False)
    print("PASS six-asset signature review, foreign package tamper and draft refusal policy")
