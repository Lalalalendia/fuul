"""Offline review of every signed FUUL release asset, before any publication.

Only the committed publisher pin authorizes a draft. Explicit fixture mode is
for CI, uses a disposable raw public key and grants no publishing authority.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from prepare_release import (
    ROOT, DER_PREFIX, MAX_FILES, MAX_INSTALLED, MAX_MANIFEST, MAX_PACKAGE,
    digest, ordinary, pinned_publisher, provenance, run, safe_name, version,
)

PLATFORMS = ("windows-x64", "linux-x64")


def bounded_file(path, maximum, exact=None):
    meta = ordinary(path)
    if (not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= maximum
            or (exact is not None and meta.st_size != exact)):
        raise ValueError(f"release asset outside size budget: {path.name}")
    return meta.st_size


def read_small(path, maximum, exact=None):
    size = bounded_file(path, maximum, exact)
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) != size:
        raise ValueError("release metadata changed while reading")
    return data


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate signed JSON field")
        obj[key] = value
    return obj


def exact_fields(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise ValueError("unexpected signed metadata fields")


def is_hex(value, length):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{%d}" % length, value)


def verify_signature(public_der, message, signature):
    with tempfile.TemporaryDirectory(prefix="fuul-release-review-") as temp:
        temp = Path(temp)
        key = temp / "public.der"
        data = temp / "message.bin"
        proof = temp / "signature.bin"
        key.write_bytes(public_der)
        data.write_bytes(message)
        proof.write_bytes(signature)
        run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
             "-inkey", key, "-in", data, "-sigfile", proof])


def signed_manifest(release, key, release_version, commit, lock_sha):
    raw = read_small(release / "latest.json", MAX_MANIFEST)
    proof = read_small(release / "latest.json.sig", 64, 64)
    verify_signature(key, b"FUUL-MANIFEST-V1\0" + raw, proof)
    manifest = json.loads(raw, object_pairs_hook=unique_object)
    exact_fields(manifest, ("schema", "product", "channel", "version", "source_commit",
                            "cargo_lock_sha256", "artifacts"))
    if (type(manifest["schema"]) is not int or manifest["schema"] != 1
            or manifest["product"] != "FUUL" or manifest["channel"] != "stable"
            or manifest["version"] != release_version or manifest["source_commit"] != commit
            or manifest["cargo_lock_sha256"] != lock_sha):
        raise ValueError("signed release identity differs from reviewed checkout")
    exact_fields(manifest["artifacts"], PLATFORMS)
    return manifest


def file_specs(artifact, platform):
    files = artifact["files"]
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        raise ValueError("signed file count outside limits")
    specs, folded = {}, set()
    total = 0
    for spec in files:
        exact_fields(spec, ("path", "size", "sha256", "executable"))
        name = spec["path"]
        size = spec["size"]
        if (not isinstance(name, str) or not safe_name(name) or name.lower() in folded
                or type(size) is not int or size < 0 or not is_hex(spec["sha256"], 64)
                or type(spec["executable"]) is not bool):
            raise ValueError("invalid or duplicate signed file")
        specs[name] = spec
        folded.add(name.lower())
        total += size
        if total > MAX_INSTALLED:
            raise ValueError("expanded signed package exceeds limit")
    for name in folded:
        parts = name.split("/")
        if any("/".join(parts[:i]) in folded for i in range(1, len(parts))):
            raise ValueError("signed file and directory collide")
    executable = specs.get("fuul.exe" if platform == "windows-x64" else "fuul")
    if not executable or not executable["executable"] or executable["size"] == 0:
        raise ValueError("missing signed platform entrypoint")
    return specs


def verify_entry(archive, entry, spec):
    mode = entry.external_attr >> 16
    if (entry.is_dir() or stat.S_IFMT(mode) != stat.S_IFREG
            or bool(mode & 0o111) != spec["executable"]
            or entry.file_size != spec["size"] or entry.flag_bits & 1):
        raise ValueError("ZIP entry differs from signed file metadata")
    sha = hashlib.sha256()
    total = 0
    with archive.open(entry) as stream:
        while block := stream.read(65536):
            total += len(block)
            if total > spec["size"]:
                raise ValueError("ZIP entry exceeds signed expanded size")
            sha.update(block)
    if total != spec["size"] or sha.hexdigest() != spec["sha256"]:
        raise ValueError("ZIP entry differs from signed file digest")


def verify_archive(path, specs):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) != len(specs) or {e.filename for e in entries} != set(specs):
            raise ValueError("ZIP inventory differs from signed file list")
        for entry in entries:
            verify_entry(archive, entry, specs[entry.filename])


def verify_artifact(release, key, release_version, platform, artifact):
    exact_fields(artifact, ("filename", "size", "sha256", "files"))
    filename = f"FUUL-{release_version}-{platform}.zip"
    size = artifact["size"]
    if (artifact["filename"] != filename or type(size) is not int
            or not 0 < size <= MAX_PACKAGE or not is_hex(artifact["sha256"], 64)):
        raise ValueError("invalid signed package identity")
    path = release / filename
    bounded_file(path, MAX_PACKAGE, size)
    proof = read_small(release / f"{filename}.sig", 64, 64)
    canonical = f"{release_version}\n{filename}\n{size}\n{artifact['sha256']}\n".encode("ascii")
    verify_signature(key, b"FUUL-PACKAGE-V1\0" + canonical, proof)
    if digest(path) != artifact["sha256"]:
        raise ValueError("archive SHA-256 differs")
    specs = file_specs(artifact, platform)
    verify_archive(path, specs)
    return len(specs)


def expected_names(release_version):
    names = {"latest.json", "latest.json.sig"}
    for platform in PLATFORMS:
        filename = f"FUUL-{release_version}-{platform}.zip"
        names.update((filename, filename + ".sig"))
    return names


def committed_key(expected_fingerprint):
    if not is_hex(expected_fingerprint, 64):
        raise ValueError("independently reviewed publisher fingerprint required")
    source = run(["git", "show",
                  "HEAD:rust/crates/application-core/src/updater/trust.rs"], cwd=ROOT)
    raw = pinned_publisher(source.decode("utf-8"))
    if hashlib.sha256(raw).hexdigest() != expected_fingerprint:
        raise ValueError("committed publisher fingerprint differs")
    return raw


def inspect_release(release, release_version, previous, commit, raw_key, pinned=False):
    if version(release_version) <= version(previous):
        raise ValueError("release version must increase")
    commit, lock_sha = provenance(commit)
    if len(raw_key) != 32:
        raise ValueError("invalid raw Ed25519 public key")
    if not stat.S_ISDIR(ordinary(release).st_mode):
        raise ValueError("release must be an ordinary directory")
    release = release.resolve(strict=True)
    names = expected_names(release_version)
    if {p.name for p in release.iterdir()} != names:
        raise ValueError("expected exactly six release assets")
    key = DER_PREFIX + raw_key
    manifest = signed_manifest(release, key, release_version, commit, lock_sha)
    counts = {platform: verify_artifact(release, key, release_version, platform, artifact)
              for platform, artifact in manifest["artifacts"].items()}
    assets = {name: {"size": (release / name).stat().st_size,
                     "sha256": digest(release / name)} for name in sorted(names)}
    return {"repository": "Lalalalendia/fuul", "version": release_version,
            "tag": "v" + release_version, "commit": commit, "previous": previous,
            "public_key_sha256": hashlib.sha256(raw_key).hexdigest(),
            "files": counts, "assets": assets, "pinned_publisher_checked": pinned,
            "published": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--commit", required=True)
    trust = parser.add_mutually_exclusive_group(required=True)
    trust.add_argument("--publisher-fingerprint")
    trust.add_argument("--fixture-public-key", type=Path)
    args = parser.parse_args()
    pinned = args.publisher_fingerprint is not None
    raw = (committed_key(args.publisher_fingerprint) if pinned
           else read_small(args.fixture_public_key, 32, 32))
    print(json.dumps(inspect_release(args.release, args.version, args.previous,
                                    args.commit, raw, pinned=pinned)))


if __name__ == "__main__":
    main()
