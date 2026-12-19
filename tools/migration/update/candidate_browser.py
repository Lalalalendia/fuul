"""Signed browser driver assembly and explicit, isolated Chromium provisioning."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from prepare_release import ROOT, ordinary

SPIKE = ROOT / "tools/migration/browser-spike"
WORKER = "fuul-browser-spike"
VERSION = "Version 1.65.2"
NODE = "v26.13.1"


def browser_lock_hash():
    relative = "tools/migration/browser-spike/Cargo.lock"
    committed = subprocess.check_output(["git", "show", "HEAD:" + relative], cwd=ROOT, timeout=30)
    if (ROOT / relative).read_bytes().replace(b"\r\n", b"\n") != committed.replace(b"\r\n", b"\n"):
        raise ValueError("browser Cargo.lock differs from checkout")
    return hashlib.sha256(committed).hexdigest()


def driver_path(path):
    resolved = path.resolve()
    text = str(resolved)
    prefix = "\\\\?\\"
    if os.name == "nt" and text.startswith(prefix) and len(text) > 6 and text[5] == ":":
        normal = text[len(prefix):]
        if len(normal) < 240:
            candidate = Path(normal)
            # Missing-driver refusal deliberately uses a nonexistent path.
            if not resolved.exists() or candidate.samefile(resolved):
                return normal
    return text


def driver_env(base, directory=None, cache=None):
    env = dict(base)
    for name in ("PLAYWRIGHT_DRIVER_PATH", "PLAYWRIGHT_NODE_EXE", "PLAYWRIGHT_CLI_JS",
                 "PLAYWRIGHT_BROWSERS_PATH", "NODE_OPTIONS", "NODE_PATH"):
        env.pop(name, None)
    if directory is not None:
        env["PLAYWRIGHT_DRIVER_PATH"] = driver_path(directory)
    if cache is not None:
        env["PLAYWRIGHT_BROWSERS_PATH"] = driver_path(cache)
    return env


def run_info(worker, env):
    value = json.loads(subprocess.check_output([str(worker), "driver-info"], env=env, timeout=60))
    if value["playwright_version"] != VERSION or value["node_version"] != NODE:
        raise ValueError("unexpected resolved browser driver versions")
    return value


def node_name(platform):
    return "node.exe" if platform == "windows-x64" else "node"


def worker_name(platform):
    return WORKER + (".exe" if platform == "windows-x64" else "")


def verify_driver(worker, directory, platform, env):
    info = run_info(worker, env)
    for actual, expected in ((info["node"], directory / node_name(platform)),
                             (info["cli"], directory / "package/cli.js")):
        if not Path(actual).samefile(expected):
            raise ValueError("driver did not resolve to the signed generation")
    for path in (directory / "LICENSE", directory / "package/LICENSE"):
        if not stat.S_ISREG(ordinary(path).st_mode):
            raise ValueError("missing driver license")
    package = json.loads((directory / "package/package.json").read_bytes())
    if package["name"] != "playwright-core" or "Version " + package["version"] != VERSION:
        raise ValueError("driver package identity differs")


def copy_checked(source, destination):
    meta = ordinary(source)
    if stat.S_ISDIR(meta.st_mode):
        destination.mkdir()
        for child in sorted(source.iterdir()):
            copy_checked(child, destination / child.name)
    elif stat.S_ISREG(meta.st_mode):
        shutil.copy2(source, destination)
    else:
        raise ValueError("unexpected driver file type")


def collect_browser(bundle, platform):
    source = SPIKE / "target/release" / worker_name(platform)
    info = run_info(source, driver_env(os.environ))
    node, cli = Path(info["node"]).resolve(strict=True), Path(info["cli"]).resolve(strict=True)
    if node.name != node_name(platform) or cli != node.parent / "package/cli.js":
        raise ValueError("unexpected driver layout")
    browser = bundle / "browser"
    browser.mkdir()
    worker = browser / source.name
    shutil.copy2(source, worker)
    driver = browser / "driver"
    driver.mkdir()
    for name in (node.name, "LICENSE", "package"):
        copy_checked(node.parent / name, driver / name)
    verify_driver(worker, driver, platform, driver_env(os.environ, driver))
    print("PASS copied pinned native browser worker and driver")


def native_browser_environment(base, platform, inherited):
    """Use native OS identity for Chrome, not a synthetic Windows login home.

    Only the loopback collection fixture receives this environment. The
    database is explicitly disposable, the browser worker supplies a newly
    created user-data-dir, and the signed driver and browser cache remain
    separately selected below. The other signed GUI tests keep their fake
    home. Never alter the user's system environment or load a real profile.
    """
    selected = dict(base)
    if platform == "windows-x64":
        for name in ("HOME", "USERPROFILE"):
            if name in inherited:
                selected[name] = inherited[name]
            else:
                selected.pop(name, None)
        # Local fixture only; log the browser launch failure if it persists.
        selected["DEBUG"] = "pw:browser"
        print("Signed Windows browser: inherited OS home identity, "
              "disposable database and Chrome profile retained", flush=True)
    return selected


def exercise_browser(stage, platform, gui, bridge, collector, root, env):
    env = native_browser_environment(env, platform, os.environ)
    worker = stage / "browser" / worker_name(platform)
    driver = stage / "browser/driver"
    cache = root / "chromium"
    cache.mkdir()
    # Do not let a build-machine driver or inherited override satisfy the test.
    broken = driver_env(env, root / "missing-driver", cache)
    result = subprocess.run([str(worker), "driver-info"], env=broken,
                            input=b"", capture_output=True, timeout=60)
    if result.returncode == 0 or result.stdout.strip():
        raise ValueError("missing explicit driver did not refuse")
    selected = driver_env(env, driver, cache)
    verify_driver(worker, driver, platform, selected)
    args = [str(worker), "install"]
    if platform == "linux-x64":
        args.append("--with-deps")
    subprocess.run(args, env=selected, cwd=root, timeout=720, check=True)
    if not any(cache.iterdir()):
        raise ValueError("explicit browser cache was not populated")
    subprocess.run([sys.executable, str(SPIKE / "qt_collection_probe.py"),
                    "--gui", str(gui), "--collector", str(collector),
                    "--desktop-bridge", str(bridge), "--worker", str(worker),
                    "--output", str(root / "collection"), "--verify-worker-startup"],
                   env=selected, cwd=root, timeout=420, check=True)
    print("PASS signed staged browser driver, explicit Chromium provision and real Qt collection")
