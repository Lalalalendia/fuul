"""Offline FUUL release packager; Python is build-time only, never a runtime dependency.

The operator supplies a reviewed native bundle, independent Ed25519 public key
and matching private key kept outside Git and the bundle. This tool does not
publish, provision a production key, or assert that arbitrary inputs were built
from HEAD. Only use separately accepted executable bundles.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
MAX_PACKAGE = 512 * 1024 * 1024
MAX_INSTALLED = 1024 * 1024 * 1024
MAX_MANIFEST = 512 * 1024
MAX_FILES = 4096
DER_PREFIX = bytes.fromhex("302a300506032b6570032100")


def run(args, cwd=None):
    return subprocess.run(
        [str(arg) for arg in args], cwd=cwd, check=True,
        stdout=subprocess.PIPE, timeout=120,
    ).stdout


def version(raw):
    parts = raw.split(".")
    if len(parts) != 3 or any(
        not re.fullmatch(r"0|[1-9][0-9]{0,9}", part) or int(part) > 2**32 - 1
        for part in parts
    ):
        raise ValueError("noncanonical stable version")
    return tuple(map(int, parts))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ordinary(path):
    meta = path.lstat()
    if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 0x400:
        raise ValueError("link or reparse point in release input")
    return meta


def safe_name(name):
    if len(name) > 240:
        return False
    for part in name.split("/"):
        if (not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", part)
                or part in (".", "..") or part.endswith(".")
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]",
                                part.split(".")[0], re.IGNORECASE)):
            return False
        # A release bundle is application code/resources, not a user profile.
        if part.lower() == ".git" or Path(part).suffix.lower() in (
                ".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pfx", ".p12"):
            return False
    return True


def inventory(bundle):
    entries = []
    names = {}
    total = 0
    for directory, dirs, files in os.walk(bundle, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            meta = ordinary(path)
            relative = path.relative_to(bundle).as_posix()
            folded = relative.lower()
            if not safe_name(relative) or folded in names:
                raise ValueError(f"unsafe or colliding bundle path: {relative}")
            names[folded] = relative
            if stat.S_ISDIR(meta.st_mode):
                continue
            if not stat.S_ISREG(meta.st_mode):
                raise ValueError("special bundle file")
            total += meta.st_size
            entries.append((relative, path, meta))
            if total > MAX_INSTALLED or len(entries) > MAX_FILES:
                raise ValueError("expanded bundle outside size/file limits")
    if not entries:
        raise ValueError("empty bundle")
    return sorted(entries)


def write_entry(archive, relative, path, meta, platform):
    executable = relative.lower().endswith(".exe") if platform == "windows-x64" else bool(
        meta.st_mode & 0o111)
    info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    info.file_size = meta.st_size
    sha = hashlib.sha256()
    count = 0
    with path.open("rb") as source, archive.open(info, "w") as target:
        while block := source.read(65536):
            count += len(block)
            if count > meta.st_size:
                raise ValueError("bundle file grew")
            sha.update(block)
            target.write(block)
    if count != meta.st_size:
        raise ValueError("bundle file truncated")
    return {"path": relative, "size": count, "sha256": sha.hexdigest(),
            "executable": executable}


def public_der(key, private=False):
    args = ["openssl", "pkey", "-in", key, "-outform", "DER"]
    args += ["-pubout"] if private else ["-pubin"]
    value = run(args)
    if len(value) != len(DER_PREFIX) + 32 or not value.startswith(DER_PREFIX):
        raise ValueError("expected Ed25519 public key")
    return value[len(DER_PREFIX):]


def signature(message, key, public, output):
    # Sign the exact domain-separated bytes using independent OpenSSL.
    # No secret bytes or key command output are printed.
    with tempfile.TemporaryDirectory(prefix="fuul-sign-message-") as temp:
        message_path = Path(temp) / "message.bin"
        message_path.write_bytes(message)
        run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key,
             "-in", message_path, "-out", output])
        if output.stat().st_size != 64:
            raise ValueError("invalid Ed25519 signature size")
        run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", public,
             "-in", message_path, "-sigfile", output])


def provenance(expected_commit):
    commit = run(["git", "rev-parse", "HEAD"], cwd=ROOT).decode("ascii").strip()
    if commit != expected_commit or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("checkout does not match expected source commit")
    lock = ROOT / "rust/Cargo.lock"
    committed_lock = run(["git", "show", "HEAD:rust/Cargo.lock"], cwd=ROOT)
    # Compare canonical Git bytes; Windows checkout may use CRLF.
    if lock.read_bytes().replace(b"\r\n", b"\n") != committed_lock.replace(b"\r\n", b"\n"):
        raise ValueError("Cargo.lock differs from source commit")
    return commit, hashlib.sha256(committed_lock).hexdigest()


def pinned_publisher(source):
    """Only the committed literal pin is authority; no environment override."""
    matches = re.findall(
        r"(?m)^pub\(super\) const PUBLISHER_KEY: Option<\[u8; 32\]>\s*=\s*(None|Some\(\s*\[\s*[0-9a-fx,\s]+\]\s*\))\s*;",
        source,
    )
    if len(matches) != 1:
        raise ValueError("unrecognized committed publisher pin")
    if matches[0] == "None":
        raise ValueError("HOLD: FUUL publisher key not provisioned")
    body = matches[0].split("[", 1)[1].split("]", 1)[0].strip()
    if not re.fullmatch(r"(?:0x[0-9a-f]{2}\s*,\s*){31}0x[0-9a-f]{2}\s*,?", body):
        raise ValueError("invalid pinned Ed25519 key")
    return bytes.fromhex("".join(re.findall(r"0x([0-9a-f]{2})", body)))


def require_pinned_publisher(raw_public, expected_fingerprint):
    if not re.fullmatch(r"[a-f0-9]{64}", expected_fingerprint or ""):
        raise ValueError("independently reviewed public key SHA-256 required")
    source = run(["git", "show",
                  "HEAD:rust/crates/application-core/src/updater/trust.rs"], cwd=ROOT)
    if pinned_publisher(source.decode("utf-8")) != raw_public:
        raise ValueError("signer is not the committed FUUL publisher")
    if hashlib.sha256(raw_public).hexdigest() != expected_fingerprint:
        raise ValueError("publisher fingerprint mismatch")


def bundle_inputs(args):
    if args.bundle is not None or args.platform is not None:
        if (args.bundle is None or args.platform is None
                or args.windows_bundle is not None or args.linux_bundle is not None):
            raise ValueError("use --bundle with --platform, or both platform bundle paths")
        if args.require_pinned_publisher:
            raise ValueError("pinned stable release requires both supported platforms")
        return {args.platform: args.bundle}
    if args.windows_bundle is None or args.linux_bundle is None:
        raise ValueError("both Windows and Linux bundles are required")
    return {"windows-x64": args.windows_bundle, "linux-x64": args.linux_bundle}


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def checked_bundles(inputs, out, key, public):
    bundles = {}
    for platform, path in inputs.items():
        if not stat.S_ISDIR(ordinary(path).st_mode):
            raise ValueError("expected ordinary bundle directory")
        bundle = path.resolve(strict=True)
        if (overlaps(out, bundle) or key.is_relative_to(bundle)
                or public.is_relative_to(bundle)
                or any(overlaps(bundle, previous[0]) for previous in bundles.values())):
            raise ValueError("platform bundles, keys and output must be isolated")
        entries = inventory(bundle)
        entrypoint = "fuul.exe" if platform == "windows-x64" else "fuul"
        if not any(relative == entrypoint and meta.st_size > 0
                   and (platform == "windows-x64" or meta.st_mode & 0o111)
                   for relative, _, meta in entries):
            raise ValueError(f"missing native FUUL entrypoint: {platform}")
        bundles[platform] = (bundle, entries)
    return bundles


def build_artifact(out, release_version, platform, entries):
    filename = f"FUUL-{release_version}-{platform}.zip"
    archive_path = out / filename
    with zipfile.ZipFile(archive_path, "x", allowZip64=True) as archive:
        files = [write_entry(archive, *entry, platform) for entry in entries]
    size = archive_path.stat().st_size
    if not 0 < size <= MAX_PACKAGE:
        raise ValueError("compressed package outside size limit")
    return {"filename": filename, "size": size, "sha256": digest(archive_path),
            "files": files}


def sign_artifact(artifact, release_version, key, public, out):
    filename = artifact["filename"]
    canonical = (f"{release_version}\n{filename}\n{artifact['size']}\n"
                 f"{artifact['sha256']}\n").encode("ascii")
    signature(b"FUUL-PACKAGE-V1\0" + canonical, key, public, out / f"{filename}.sig")


def prepare(args):
    if version(args.version) <= version(args.previous):
        raise ValueError("release version must increase")
    commit, lock_sha = provenance(args.commit)
    inputs = bundle_inputs(args)
    out = args.out.resolve()
    key = args.private_key.resolve(strict=True)
    public = args.public_key.resolve(strict=True)
    if (key.is_relative_to(out) or public.is_relative_to(out) or key.is_relative_to(ROOT)):
        raise ValueError("private key, source bundle and output must be isolated")
    raw_public = public_der(public)
    if args.require_pinned_publisher:
        require_pinned_publisher(raw_public, args.publisher_fingerprint)
    elif args.publisher_fingerprint is not None:
        raise ValueError("publisher fingerprint requires the pinned-publisher mode")
    if public_der(key, private=True) != raw_public:
        raise ValueError("private key does not match independent public key")
    bundles = checked_bundles(inputs, out, key, public)
    out.mkdir(parents=False, exist_ok=False)
    artifacts = {platform: build_artifact(out, args.version, platform, entries)
                 for platform, (_, entries) in bundles.items()}
    manifest = {
        "schema": 1, "product": "FUUL", "channel": "stable", "version": args.version,
        "source_commit": commit, "cargo_lock_sha256": lock_sha,
        "artifacts": artifacts,
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_MANIFEST:
        raise ValueError("manifest exceeds limit")
    for artifact in artifacts.values():
        sign_artifact(artifact, args.version, key, public, out)
    # The single shared manifest is written and signed only after both
    # package signatures succeed. Never publish output from a failed run.
    (out / "latest.json").write_bytes(raw)
    signature(b"FUUL-MANIFEST-V1\0" + raw, key, public, out / "latest.json.sig")
    summaries = {platform: {"files": len(artifact["files"]), "bytes": artifact["size"],
                             "sha256": artifact["sha256"]}
                 for platform, artifact in artifacts.items()}
    receipt = {"commit": commit, "version": args.version,
               "platforms": summaries,
               "public_key_sha256": hashlib.sha256(raw_public).hexdigest(),
               "pinned_publisher_checked": args.require_pinned_publisher,
               "published": False}
    if len(summaries) == 1:
        platform, summary = next(iter(summaries.items()))
        receipt.update({"platform": platform, **summary})
    print(json.dumps(receipt))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--windows-bundle", type=Path)
    parser.add_argument("--linux-bundle", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--platform", choices=("windows-x64", "linux-x64"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--require-pinned-publisher", action="store_true")
    parser.add_argument("--publisher-fingerprint")
    prepare(parser.parse_args())


if __name__ == "__main__":
    main()
