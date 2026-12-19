"""Owner-local signing of exact, already verified FUUL Windows/Linux archives.

CI assembles only public evidence and disposable signatures. The owner signs
the unchanged ZIP bytes locally. This script never pushes a tag or publishes,
never accepts a passphrase as an argument, and never needs a CI private key.
"""
import argparse
import json
from pathlib import Path
import stat
import tempfile

from draft_release import snapshot
from prepare_release import (
    ROOT, MAX_MANIFEST, ordinary, overlaps, provenance, public_der,
    require_pinned_publisher, sign_artifact, signature,
)
from review_release import PLATFORMS, committed_key, inspect_release, read_small

FINGERPRINT = "9d148c67b874639a245e3effe5b264727c9e7b2020c0aca57af893f2f7ce8b2d"


def read_json(path, cap=65536):
    return json.loads(read_small(path, cap))


def verify_delivery(receipt, manifest, platform):
    artifact = manifest["artifacts"][platform]
    if (receipt.get("commit") != manifest["source_commit"]
            or receipt.get("version") != manifest["version"]
            or receipt.get("platform") != platform
            or receipt.get("archive") != artifact["filename"]
            or receipt.get("archive_sha256") != artifact["sha256"]
            or receipt.get("files") != len(artifact["files"])
            or receipt.get("runtime_probe") != "PASS"
            or receipt.get("stable_updater") is not True
            or receipt.get("production_authority") is not False
            or receipt.get("signature") != "CI fixture only"):
        raise ValueError("missing exact verified stable-channel delivery: " + platform)


def fixture_review(candidate, version, previous, commit):
    raw = read_small(candidate / "publisher.raw", 32, 32)
    return inspect_release(candidate / "release", version, previous, commit, raw)


def assemble(args):
    candidate = args.candidate.resolve(strict=True)
    committed_key(FINGERPRINT)
    report = fixture_review(candidate, args.version, args.previous, args.commit)
    manifest = read_json(candidate / "release/latest.json", MAX_MANIFEST)
    receipts = {}
    for platform in PLATFORMS:
        receipt = read_json(args.attestations / ("fuul-owner-check-" + platform) / "delivery.json")
        verify_delivery(receipt, manifest, platform)
        receipts[platform] = receipt
    # Public evidence, not owner signing authority. The workflow only runs
    # this step after both native verification jobs completed successfully.
    evidence = {"schema": 1, "commit": args.commit, "version": args.version,
                "previous": args.previous, "publisher_fingerprint": FINGERPRINT,
                "stable_updater": True, "production_authority": False,
                "assets": report["assets"], "deliveries": receipts}
    with (candidate / "owner-input.json").open("x", encoding="utf-8") as stream:
        json.dump(evidence, stream, sort_keys=True)
    print("PASS both exact native stable-channel packages ready for owner signing")


def sign(args):
    candidate = args.candidate.resolve(strict=True)
    evidence = read_json(candidate / "owner-input.json", MAX_MANIFEST)
    if (evidence.get("schema") != 1 or evidence.get("publisher_fingerprint") != FINGERPRINT
            or evidence.get("stable_updater") is not True
            or evidence.get("production_authority") is not False
            or set(evidence.get("deliveries", {})) != set(PLATFORMS)):
        raise ValueError("unrecognized owner signing input")
    commit, version, previous = (evidence[name] for name in ("commit", "version", "previous"))
    provenance(commit)
    key, public = (p.expanduser().resolve(strict=True)
                   for p in (args.private_key, args.public_key))
    out = args.out.expanduser().resolve()
    if (out.exists() or overlaps(candidate, out) or key.is_relative_to(ROOT)
            or any(p.is_relative_to(candidate) or p.is_relative_to(out)
                   for p in (key, public))):
        raise ValueError("signing keys, source archives and new output must be separate")
    for path in (key, public):
        if not stat.S_ISREG(ordinary(path).st_mode):
            raise ValueError("expected an ordinary local key file")
    raw_public = public_der(public)
    require_pinned_publisher(raw_public, FINGERPRINT)
    if public_der(key, private=True) != raw_public:
        raise ValueError("private key differs from the committed publisher")
    fixture = read_small(candidate / "publisher.raw", 32, 32)
    if fixture == raw_public:
        raise ValueError("fixture signer cannot be the owner")
    # Sign a private snapshot, not mutable input. No partial signed release
    # appears at the destination if verification or signing fails.
    with tempfile.TemporaryDirectory(prefix="fuul-owner-sign-", dir=out.parent) as temp:
        stage = Path(temp) / "release"
        snapshot(candidate / "release", stage, version)
        report = inspect_release(stage, version, previous, commit, fixture)
        if report["assets"] != evidence["assets"]:
            raise ValueError("fixture assets differ from verified build evidence")
        raw = read_small(stage / "latest.json", MAX_MANIFEST)
        manifest = json.loads(raw)
        for platform in PLATFORMS:
            verify_delivery(evidence["deliveries"][platform], manifest, platform)
            artifact = manifest["artifacts"][platform]
            (stage / (artifact["filename"] + ".sig")).unlink()
            sign_artifact(artifact, version, key, public, stage)
        (stage / "latest.json.sig").unlink()
        signature(b"FUUL-MANIFEST-V1\0" + raw, key, public, stage / "latest.json.sig")
        final = inspect_release(stage, version, previous, commit, raw_public, pinned=True)
        for asset in final["assets"]:
            if asset.endswith(".zip") and final["assets"][asset] != report["assets"][asset]:
                raise ValueError("signed archive bytes changed")
        if out.exists():
            raise ValueError("output appeared during signing")
        stage.rename(out)
    print(json.dumps(final, ensure_ascii=False))
    print("PASS owner-signed Windows and Linux packages; no release published")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    build = sub.add_parser("assemble")
    build.add_argument("--candidate", type=Path, required=True)
    build.add_argument("--attestations", type=Path, required=True)
    for name in ("version", "previous", "commit"):
        build.add_argument("--" + name, required=True)
    local = sub.add_parser("sign")
    local.add_argument("--candidate", type=Path, required=True)
    local.add_argument("--out", type=Path, required=True)
    local.add_argument("--private-key", type=Path, default=Path.home() / ".fuul-signing/fuul-publisher.pem")
    local.add_argument("--public-key", type=Path, default=Path.home() / ".fuul-signing/fuul-public.pem")
    args = parser.parse_args()
    {"assemble": assemble, "sign": sign}[args.op](args)


if __name__ == "__main__":
    main()
