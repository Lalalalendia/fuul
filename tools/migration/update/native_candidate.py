"""Collect and unpack disposable native CI candidates; never publish or sign.

Transport archives preserve Linux executable bits across Actions artifacts.
Receipts bind platform/version/checkout/lockfile/archive bytes; they are CI
evidence, not independent signatures or proof of a trusted compiler.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile

from prepare_release import (
    ROOT, MAX_FILES, MAX_INSTALLED, digest, inventory, ordinary, provenance,
    safe_name, version,
)
from release_probe import run
from candidate_runtime import WORKERS, exercise_workers, stable_names
from candidate_browser import collect_browser, browser_lock_hash
from candidate_delivery import copy_delivery, finish_delivery

PLATFORMS = ("windows-x64", "linux-x64")
NATIVE = PLATFORMS[0] if os.name == "nt" else PLATFORMS[1]
SUFFIX = ".exe" if os.name == "nt" else ""
BUILD = ROOT / "desktop-build"
RUST = ROOT / "rust/target/release"


def bridge_status(executable, expected, stable_updater=False):
    result = subprocess.run(
        [str(executable), "--stdio"],
        input=b'{"protocol":1,"id":1,"op":"status"}\n{"protocol":1,"id":2,"op":"close"}\n',
        capture_output=True, check=True, timeout=30,
    )
    status, closed = map(json.loads, result.stdout.splitlines())
    if (status["current_version"] != expected or status["channel_ready"] is not stable_updater
            or status["install_supported"] is not stable_updater or not closed["closed"]):
        raise ValueError("unexpected bridge identity, channel or install authority")


def collect_bundle(bundle, expected, stable_updater=False):
    bundle.mkdir()
    gui = BUILD / ("Release" if os.name == "nt" else "") / f"fuul-desktop{SUFFIX}"
    target = bundle / f"fuul{SUFFIX}"
    shutil.copy2(gui, target)
    for name in ("desktop_read_bridge", "fuul_update_bridge", *WORKERS):
        shutil.copy2(RUST / f"{name}{SUFFIX}", bundle / f"{name}{SUFFIX}")
    collect_browser(bundle, NATIVE)
    bridge_status(bundle / f"fuul_update_bridge{SUFFIX}", expected, stable_updater)
    if os.name == "nt":
        deploy = Path(os.environ["QT_SDK"]) / "bin/windeployqt.exe"
        run([deploy, "--release", "--no-translations", "--no-compiler-runtime", target],
            timeout=180)
        for runtime in ("Qt6Widgets.dll", "platforms/qwindows.dll"):
            if not (bundle / runtime).is_file():
                raise ValueError("missing Windows Qt runtime: " + runtime)
    else:
        for name in ("fuul", "desktop_read_bridge", "fuul_update_bridge", *WORKERS):
            if not (bundle / name).stat().st_mode & 0o111:
                raise ValueError("missing native executable permission")


def archive_bundle(bundle, output):
    entries = inventory(bundle)
    with tarfile.open(output, "x", format=tarfile.USTAR_FORMAT) as archive:
        for relative, path, meta in entries:
            info = tarfile.TarInfo(relative)
            info.size = meta.st_size
            info.mode = 0o755 if meta.st_mode & 0o111 else 0o644
            with path.open("rb") as stream:
                archive.addfile(info, stream)
    return len(entries)


def collect(args):
    if args.platform != NATIVE:
        raise ValueError("native build must run on its declared platform")
    commit, lock_hash = provenance(args.commit)
    version(args.version)
    output = args.out.resolve()
    output.mkdir(parents=False, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="fuul-native-candidate-") as temp:
        bundle = Path(temp) / "bundle"
        collect_bundle(bundle, args.version, args.stable_updater)
        count = archive_bundle(bundle, output / "bundle.tar")
    verifier = output / f"fuul_update_verify{SUFFIX}"
    shutil.copy2(RUST / verifier.name, verifier)
    stable = {}
    for name in stable_names(args.platform):
        shutil.copy2(RUST / name, output / name)
        stable[name] = digest(output / name)
    receipt = {"schema": 5, "platform": args.platform, "version": args.version,
               "stable_updater": args.stable_updater,
               "commit": commit, "cargo_lock_sha256": lock_hash, "files": count,
               "browser_lock_sha256": browser_lock_hash(),
               "bundle_sha256": digest(output / "bundle.tar"),
               "verifier_sha256": digest(verifier),
               "stable_sha256": stable,
               "production_authority": False}
    (output / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    print(json.dumps(receipt))


def checked_input(args):
    root = args.input.resolve(strict=True)
    commit, lock_hash = provenance(args.commit)
    receipt_file = root / "receipt.json"
    if not stat.S_ISREG(ordinary(receipt_file).st_mode) or receipt_file.stat().st_size > 4096:
        raise ValueError("invalid native candidate receipt")
    receipt = json.loads(receipt_file.read_bytes())
    if (receipt["schema"] != 5 or receipt["platform"] != args.platform
            or receipt["stable_updater"] is not args.stable_updater
            or receipt["version"] != args.version or receipt["commit"] != commit
            or receipt["cargo_lock_sha256"] != lock_hash
            or receipt["browser_lock_sha256"] != browser_lock_hash()
            or receipt["production_authority"] is not False):
        raise ValueError("candidate receipt identity differs")
    archive = root / "bundle.tar"
    meta = ordinary(archive)
    if (not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= MAX_INSTALLED + 16 * 1024 * 1024
            or digest(archive) != receipt["bundle_sha256"]):
        raise ValueError("candidate transport archive differs")
    expected = stable_names(args.platform)
    if set(receipt["stable_sha256"]) != set(expected):
        raise ValueError("stable executable inventory differs")
    for name in expected:
        path = root / name
        if (not stat.S_ISREG(ordinary(path).st_mode)
                or digest(path) != receipt["stable_sha256"][name]):
            raise ValueError("stable executable differs from build receipt: " + name)
    return root, receipt


def unpack(args):
    root, receipt = checked_input(args)
    destination = args.out.resolve()
    if destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError("transport and extracted bundle must be separate")
    destination.mkdir(parents=False, exist_ok=False)
    names = set()
    reserved = {name.lower() for name in stable_names(args.platform)}
    total = 0
    with tarfile.open(root / "bundle.tar", "r:") as archive:
        for entry in archive:
            folded = entry.name.lower()
            total += entry.size
            if (not entry.isfile() or not safe_name(entry.name) or folded in names
                    or folded in reserved
                    or entry.size < 0 or entry.mode not in (0o644, 0o755)
                    or len(names) >= MAX_FILES or total > MAX_INSTALLED):
                raise ValueError("unsafe transport archive entry")
            names.add(folded)
            archive.extract(entry, destination, filter="data")
    if len(names) != receipt["files"] or len(inventory(destination)) != len(names):
        raise ValueError("transport inventory mismatch")
    print(f"PASS unpacked {args.platform} candidate: {len(names)} files")


def verify_launchers(root, platform):
    # The transported launcher is separate from the replaceable signed tree.
    # Smoke-test the actual executable in a new, unadmitted install root.
    with tempfile.TemporaryDirectory(prefix="fuul-launcher-check-") as temp:
        location = Path(temp)
        launcher_name, supervisor_name = stable_names(platform)
        launcher = location / launcher_name
        shutil.copy2(root / launcher.name, launcher)
        if os.name != "nt":
            launcher.chmod(0o755)
        result = subprocess.run([str(launcher), "--installed-fixture", "probe"],
                                cwd=root, capture_output=True, timeout=30)
        if (result.returncode == 0 or result.stdout.strip()
                or b"only disposable" not in result.stderr
                or (location / ".fuul-install.lock").exists()):
            raise ValueError("stable launcher failed unadmitted-root refusal")
        supervisor = location / supervisor_name
        shutil.copy2(root / supervisor.name, supervisor)
        if os.name != "nt":
            supervisor.chmod(0o755)
        twin = location / "unadmitted"
        twin.mkdir()
        (twin / "install").mkdir()
        (twin / "fuul-native-profile").mkdir()
        refusal = subprocess.run([str(supervisor), "--managed-profile-twin", str(twin), "hold"],
                                 cwd=root, input=b"", capture_output=True, timeout=30)
        if (refusal.returncode == 0 or refusal.stdout.strip() or not refusal.stderr.strip()
                or list((twin / "install").iterdir())
                or list((twin / "fuul-native-profile").iterdir())):
            raise ValueError("stable supervisor failed unadmitted-profile refusal")
    print("PASS transported stable launcher and supervisor refuse unadmitted roots")


def verify(args):
    if args.platform != NATIVE:
        raise ValueError("native verification must run on the selected OS")
    root, receipt = checked_input(args)
    verifier = root / f"fuul_update_verify{SUFFIX}"
    if not stat.S_ISREG(ordinary(verifier).st_mode) or digest(verifier) != receipt["verifier_sha256"]:
        raise ValueError("native verifier differs from build receipt")
    if os.name != "nt":
        verifier.chmod(0o755)
    verify_launchers(root, args.platform)
    release = args.release.resolve(strict=True)
    manifest = json.loads((release / "latest.json").read_bytes())
    if (manifest["source_commit"] != args.commit or manifest["version"] != args.version
            or manifest["cargo_lock_sha256"] != receipt["cargo_lock_sha256"]
            or set(manifest["artifacts"]) != set(PLATFORMS)):
        raise ValueError("combined release identity differs")
    public_key = args.public_key.resolve(strict=True)
    delivery = None
    if args.delivery_out is not None:
        delivery = copy_delivery(release, public_key, args.delivery_out, args.version, args.platform)
        release, public_key = delivery, delivery / "fixture-publisher.raw"
    with tempfile.TemporaryDirectory(prefix="fuul-combined-preview-") as temp:
        result = json.loads(run([verifier, "--offline-preview", release,
                                 public_key, args.previous, args.previous, temp],
                                timeout=240))
        expected = manifest["artifacts"][args.platform]
        if (result["archive"] != expected["filename"] or result["sha256"] != expected["sha256"]
                or result["version"] != args.version or result["files"] != receipt["files"]
                or result["production_authority"] is not False):
            raise ValueError("native verification receipt differs")
        stage = Path(result["verified_stage"])
        bridge_status(stage / f"fuul_update_bridge{SUFFIX}", args.version, args.stable_updater)
        exercise_workers(stage, args.platform)
        print(json.dumps(result))
    if delivery is not None:
        finish_delivery(delivery, manifest, args.platform, result, args.stable_updater)
    print(f"PASS actual {args.platform} candidate selected and verified from shared manifest")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    for op in ("collect", "unpack", "verify"):
        command = sub.add_parser(op)
        command.add_argument("--platform", choices=PLATFORMS, required=True)
        command.add_argument("--version", required=True)
        command.add_argument("--stable-updater", action="store_true")
        command.add_argument("--commit", required=True)
        if op != "collect":
            command.add_argument("--input", type=Path, required=True)
        if op != "verify":
            command.add_argument("--out", type=Path, required=True)
        else:
            command.add_argument("--previous", default="0.1.0")
            command.add_argument("--release", type=Path, required=True)
            command.add_argument("--public-key", type=Path, required=True)
            command.add_argument("--delivery-out", type=Path)
    args = parser.parse_args()
    {"collect": collect, "unpack": unpack, "verify": verify}[args.op](args)


if __name__ == "__main__":
    main()
