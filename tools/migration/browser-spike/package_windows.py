"""Build a relocatable internal pilot artifact from the exact tested binaries.

This is not a signed release or a complete license clearance. Never include a
browser profile, database, user credentials, browser cache, or user content.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer

from comparison import Fixture

ROOT = Path(__file__).resolve().parents[3]
SPIKE = Path(__file__).resolve().parent
WORKER = SPIKE / "target/debug/fuul-browser-spike.exe"
READER = ROOT / "rust/target/debug/playwright_read_chapter.exe"
VERSION = "1.65.2"
NODE = "v26.13.1"
SUPPLEMENTAL_NOTICES = {
    ("playwright-rs", "0.22.0"): ("playwright-rs-0.22.0-LICENSE",
        "https://github.com/padamson/playwright-rust/blob/v0.22.0/LICENSE",
        "cc8db5128bc8ac7a738c74c57471dfa6bb701f81"),
    ("playwright-rs-macros", "0.1.2"): ("playwright-rs-0.22.0-LICENSE",
        "https://github.com/padamson/playwright-rust/blob/v0.22.0/LICENSE",
        "cc8db5128bc8ac7a738c74c57471dfa6bb701f81"),
    ("r-efi", "7.2.0"): ("r-efi-7.2.0-AUTHORS",
        "https://github.com/r-efi/r-efi/blob/v7.2.0/AUTHORS",
        "d4a0956a0facf1a4ea7f8df94b0910c0a983fc68"),
}


def run(args, *, env=None, cwd=None, timeout=90):
    result = subprocess.run(
        [str(arg) for arg in args], env=env, cwd=cwd,
        check=False, capture_output=True, encoding="utf-8", timeout=timeout,
    )
    if result.returncode != 0:
        # All commands in this packaging harness use local fixtures or tooling.
        print(result.stdout[-12000:], flush=True)
        print(result.stderr[-12000:], flush=True)
        result.check_returncode()
    return result.stdout


def driver_environment(directory=None):
    env = os.environ.copy()
    for key in ("PLAYWRIGHT_DRIVER_PATH", "PLAYWRIGHT_NODE_EXE", "PLAYWRIGHT_CLI_JS",
                "NODE_OPTIONS", "NODE_PATH"):
        env.pop(key, None)
    if directory is not None:
        env["PLAYWRIGHT_DRIVER_PATH"] = str(directory.resolve())
    return env


def driver_info(worker, env):
    value = json.loads(run([worker, "driver-info"], env=env))
    assert value["playwright_version"] == f"Version {VERSION}", value
    assert value["node_version"] == NODE, value
    return value


def copy_driver(out):
    info = driver_info(WORKER, driver_environment())
    node = Path(info["node"]).resolve(strict=True)
    cli = Path(info["cli"]).resolve(strict=True)
    directory = node.parent
    assert node.name == "node.exe" and cli == directory / "package/cli.js"
    assert (directory / "LICENSE").is_file()
    assert (directory / "package/LICENSE").is_file()
    destination = out / "driver"
    destination.mkdir()
    shutil.copy2(node, destination / "node.exe")
    shutil.copy2(directory / "LICENSE", destination / "LICENSE")
    shutil.copytree(directory / "package", destination / "package")
    package = json.loads((destination / "package/package.json").read_text(encoding="utf-8"))
    assert package["name"] == "playwright-core" and package["version"] == VERSION
    return info


def collect_notices(out):
    # This deliberately over-inclusive inventory covers the resolved Cargo
    # graphs (including tooling/build/dev/target packages), not an exact SBOM.
    records = {}
    for manifest in (SPIKE / "Cargo.toml", ROOT / "rust/Cargo.toml"):
        metadata = json.loads(run([
            "cargo", "+1.100.1", "metadata", "--locked", "--format-version", "1",
            "--manifest-path", manifest,
        ], timeout=180))
        for package in metadata["packages"]:
            if package.get("source") is None:
                continue
            key = (package["name"], package["version"], package["source"])
            records[key] = package
    inventory = []
    notices = out / "licenses" / "cargo"
    notices.mkdir(parents=True)
    for index, (key, package) in enumerate(sorted(records.items()), 1):
        name, version, source = key
        path = Path(package["manifest_path"]).parent
        files = {
            file.resolve() for file in path.iterdir()
            if file.is_file() and file.name.lower().startswith(
                ("license", "licence", "copying", "notice", "copyright"))
        }
        if package.get("license_file"):
            file = (path / package["license_file"]).resolve()
            if file.is_file():
                files.add(file)
        supplemental = SUPPLEMENTAL_NOTICES.get((name, version))
        origin = None
        if supplemental is not None:
            filename, url, blob = supplemental
            notice = SPIKE / "notices" / filename
            # Verify the exact upstream Git blob, not a generic license template.
            actual = run(["git", "hash-object", "--no-filters", notice], cwd=ROOT).strip()
            # Core Git may have converted checkout newlines on Windows. The
            # upstream texts are normalized to their original LF bytes.
            if actual != blob:
                data = notice.read_bytes().replace(b"\r\n", b"\n")
                header = f"blob {len(data)}\0".encode("ascii")
                assert hashlib.sha1(header + data).hexdigest() == blob, filename
            files.add(notice.resolve())
            origin = {"url": url, "git_blob": blob}
        folder = notices / f"{index:04d}-{name}-{version}"
        copied = []
        if files:
            folder.mkdir()
            for number, file in enumerate(sorted(files), 1):
                dest = folder / f"{number:02d}-{file.name}"
                shutil.copy2(file, dest)
                copied.append(dest.relative_to(out).as_posix())
        inventory.append({
            "name": name, "version": version, "source": source,
            "license_expression": package.get("license"), "notices": copied,
            "supplemental_notice": origin,
            "needs_review": not copied or not package.get("license"),
        })
    (out / "licenses/cargo-inventory.json").write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copy2(ROOT / "rust/crates/source-core/data/LICENSE-unicode.txt",
                 out / "licenses/LICENSE-unicode.txt")
    shutil.copy2(SPIKE / "notices/README.md", out / "licenses/upstream-notices.md")
    missing = sum(item["needs_review"] for item in inventory)
    print(f"License review inventory: {len(inventory)} resolved packages; {missing} require manual review")
    for item in inventory:
        if item["needs_review"]:
            print("REVIEW", item["name"], item["version"], item["license_expression"],
                  f"notice_files={len(item['notices'])}")
    return len(inventory), missing


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(out):
    files = [
        {"path": file.relative_to(out).as_posix(), "bytes": file.stat().st_size,
         "sha256": digest(file)}
        for file in sorted(out.rglob("*")) if file.is_file()
    ]
    (out / "manifest.json").write_text(
        json.dumps({"schema": 1, "files": files}, indent=2) + "\n", encoding="utf-8"
    )


def verify(out):
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == 1
    expected = {item["path"] for item in manifest["files"]}
    actual = {f.relative_to(out).as_posix() for f in out.rglob("*") if f.is_file()}
    assert actual == expected | {"manifest.json"}
    for item in manifest["files"]:
        file = out / item["path"]
        assert file.stat().st_size == item["bytes"] and digest(file) == item["sha256"]
    return len(expected)


def assert_rejected(args, env, cwd):
    result = subprocess.run(
        [str(arg) for arg in args], env=env, cwd=cwd, capture_output=True,
        encoding="utf-8", timeout=10,
    )
    assert result.returncode != 0
    assert not result.stdout.strip()


def same_driver_file(actual, expected):
    actual, expected = Path(actual), Path(expected)
    # Windows path spelling can differ (extended-length path, drive/volume
    # name, short path, or junction). Compare the actual filesystem identity,
    # not just string or Path equality. A fallback to a different file fails.
    print(f"Driver identity: resolved={str(actual)!r} expected={str(expected)!r}", flush=True)
    assert actual.is_file() and expected.is_file(), (actual, expected)
    assert actual.samefile(expected), (
        "driver did not resolve to the relocated package", str(actual), str(expected)
    )
    assert digest(actual) == digest(expected)


def smoke(out):
    # Move the actual packaged files under a fresh path with spaces. Require
    # the runtime resolver to return THAT copy, not a build machine cache.
    with tempfile.TemporaryDirectory(prefix="fuul relocated pilot ") as temp:
        destination = Path(temp) / "portable reader"
        shutil.copytree(out, destination)
        count = verify(destination)
        env = driver_environment(destination / "driver")
        worker = destination / WORKER.name
        reader = destination / READER.name
        print(f"Requested driver root: {env['PLAYWRIGHT_DRIVER_PATH']!r}", flush=True)
        # A broken explicit override must fail, even though the runner has a
        # valid build-time driver cached. Never accept silently falling back.
        bad_env = driver_environment(destination / "missing-driver")
        assert_rejected([worker, "driver-info"], bad_env, destination)
        info = driver_info(worker, env)
        same_driver_file(info["node"], destination / "driver/node.exe")
        same_driver_file(info["cli"], destination / "driver/package/cli.js")
        assert_rejected([reader, worker, "https://example.invalid/"], env, destination)
        assert_rejected([reader, worker, "https://example.invalid/", "--allow-public-read"],
                        env, destination)
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                # The exact redistributed worker, explicitly using its moved
                # driver directory, must capture a normal local chapter.
                receipt = json.loads(run([
                    worker, "reader-pilot-fixture", "https://101kks.com/txt/123/9.html", origin,
                ], env=env, cwd=destination))
                assert receipt["closed"] is True and receipt["outcome"] == "ready"
                assert receipt["status"] == 200 and "First part." in receipt["html"]
                env["FUUL_FIXTURE_WORKER"] = str(worker)
                env["FUUL_FIXTURE_ORIGIN"] = origin
                print(run([
                    "cargo", "+1.100.1", "test", "--manifest-path", ROOT / "rust/Cargo.toml",
                    "--locked", "-p", "fuul-application-core", "--lib",
                    "playwright_reader_pilot_contract", "--", "--ignored", "--nocapture",
                    "--test-threads=1",
                ], env=env, cwd=destination, timeout=240))
            finally:
                server.shutdown()
                thread.join()
        assert verify(destination) == count
        print(f"PASS relocated packaged driver, explicit CLI refusals and full core pilot; {count} files verified")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    for binary in (WORKER, READER):
        shutil.copy2(binary, out / binary.name)
    info = copy_driver(out)
    packages, missing = collect_notices(out)
    shutil.copy2(SPIKE / "run-reader.ps1", out / "run-reader.ps1")
    shutil.copy2(SPIKE / "PORTABLE-README.md", out / "README.md")
    provenance = {
        "commit": run(["git", "rev-parse", "HEAD"], cwd=ROOT).strip(),
        "rust": run(["rustc", "+1.100.1", "--version"], cwd=ROOT).strip(),
        "profile": "debug (same binaries tested by CI)",
        "playwright_rs": "0.22.0", "playwright": info["playwright_version"], "node": info["node_version"],
        "worker_lock_sha256": digest(SPIKE / "Cargo.lock"),
        "core_lock_sha256": digest(ROOT / "rust/Cargo.lock"),
        "cargo_inventory_packages": packages, "cargo_license_review_items": missing,
        "distribution": "unsigned internal acceptance candidate; not cleared for release",
    }
    (out / "build-info.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    write_manifest(out)
    smoke(out)


if __name__ == "__main__":
    main()
