"""Mock remote state and local asset transport; never execute GitHub commands."""
import json
import shutil
from unittest.mock import patch

from promotion_gate import review_remote, review_digest


class MockRemote:
    def __init__(self, report, directory):
        self.report = report
        self.directory = directory
        self.enabled = True
        self.published = False
        self.immutable = True
        self.wrong_latest = False
        self.moved_tag = False
        self.changed_asset = False
        self.change_during_download = False
        self.bad_download = False
        self.downloads = 0

    def release(self):
        return {"id": 17, "tag_name": self.report["tag"], "draft": not self.published,
                "prerelease": False, "immutable": self.published and self.immutable}

    def previous(self):
        return {"id": 16, "tag_name": "v" + self.report["previous"],
                "draft": False, "prerelease": False, "immutable": True}

    def assets(self):
        return [{"id": i + 100, "name": name, "size": spec["size"], "state": "uploaded",
                 "digest": "sha256:" + ("0" * 64 if self.changed_asset and i == 0 else spec["sha256"])}
                for i, (name, spec) in enumerate(sorted(self.report["assets"].items()))]

    def command(self, args, timeout=120, settings_read=False):
        if args[:2] == ["git", "ls-remote"]:
            commit = self.report["commit"]
            ref = "refs/tags/" + self.report["tag"]
            tag_sha = "0" * 40 if self.moved_tag else commit
            return f"{commit}\trefs/heads/main\n{tag_sha}\t{ref}\n".encode()
        if args[:2] == ["gh", "api"]:
            assert "--method" in args and args[args.index("--method") + 1] == "GET"
            path = args[-1]
            assert settings_read == path.endswith("/immutable-releases")
            if path.endswith("/immutable-releases"):
                value = {"enabled": self.enabled}
            elif path.endswith("/releases?per_page=100"):
                value = [[self.release(), self.previous()]]
            elif path.endswith("/releases/17/assets?per_page=100"):
                value = [self.assets()]
            elif path.endswith("/releases/latest"):
                value = self.release() if self.published and not self.wrong_latest else self.previous()
            else:
                raise AssertionError("unexpected remote endpoint " + path)
            return json.dumps(value).encode()
        if args[:3] == ["gh", "release", "download"]:
            from pathlib import Path
            out = Path(args[args.index("--dir") + 1])
            for name in self.report["assets"]:
                shutil.copyfile(self.directory / name, out / name)
            self.downloads += 1
            if self.bad_download:
                (out / "latest.json.sig").write_bytes(b"bad")
            if self.change_during_download:
                self.changed_asset = True
            return b""
        raise AssertionError("unexpected or mutating remote command")


def rejected(action):
    try:
        action()
    except ValueError:
        return
    raise AssertionError("unsafe promotion state unexpectedly accepted")


def exercise(root, output, report):
    # Only tests substitute fixture authority, and all remote operations are
    # patched for the entire call. Real CLI only constructs pinned reviews.
    candidate = {**report, "pinned_publisher_checked": True}
    remote = MockRemote(candidate, output)
    with patch("promotion_gate.command", remote.command):
        rejected(lambda: review_remote(report, root / "promotion-fixture-refused"))
        before = review_remote(candidate, root / "promotion-draft")
        assert before["remote_bytes_verified"] and not before["published"]
        assert before["publication_performed"] is False
        assert before["production_authority"] is False
        approval = before["review_sha256"]
        assert review_digest(candidate, {"release_id": before["release_id"],
                                         "asset_ids": before["asset_ids"]}) == approval
        for attribute in ("moved_tag", "changed_asset"):
            setattr(remote, attribute, True)
            rejected(lambda: review_remote(candidate, root / ("promotion-" + attribute)))
            setattr(remote, attribute, False)
        remote.enabled = False
        rejected(lambda: review_remote(candidate, root / "promotion-mutable-repo"))
        remote.enabled = True
        rejected(lambda: review_remote(candidate, root / "promotion-wrong-approval",
                                       expected="0" * 64))
        remote.bad_download = True
        rejected(lambda: review_remote(candidate, root / "promotion-bad-download"))
        remote.bad_download = False
        remote.change_during_download = True
        rejected(lambda: review_remote(candidate, root / "promotion-race"))
        remote.changed_asset = remote.change_during_download = False
        remote.published = True
        rejected(lambda: review_remote(candidate, root / "promotion-missing-approval", True))
        remote.immutable = False
        rejected(lambda: review_remote(candidate, root / "promotion-mutable-release", True, approval))
        remote.immutable = True
        remote.wrong_latest = True
        rejected(lambda: review_remote(candidate, root / "promotion-wrong-latest", True, approval))
        remote.wrong_latest = False
        after = review_remote(candidate, root / "promotion-public", True, approval)
        assert after["review_sha256"] == approval
        assert after["immutable_release"] and after["latest_verified"]
        assert after["publication_performed"] is False
    print("PASS read-only promotion review, immutable settings, identity, tamper, race and latest")
