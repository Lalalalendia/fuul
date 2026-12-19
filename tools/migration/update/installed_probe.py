"""Install/update two real native Qt FUUL generations in an isolated root.

Windows bundles actual Qt DLLs/plugins, Linux uses the system Qt SDK runtime.
Both generations use the current actual Rust read-only bridge and update bridge.
No private key, release asset, profile or database is uploaded.
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

from prepare_release import ROOT, digest, public_der
from release_probe import run
from managed_installed_probe import exercise_managed

SUFFIX = ".exe" if os.name == "nt" else ""
PLATFORM = "windows-x64" if os.name == "nt" else "linux-x64"
BUILD = ROOT / "desktop-build"
GUI = BUILD / ("Release" if os.name == "nt" else "") / f"fuul-desktop{SUFFIX}"
RUST = ROOT / "rust/target/debug"


def bundle(directory, version):
    directory.mkdir()
    target = directory / f"fuul{SUFFIX}"
    shutil.copy2(GUI, target)
    for name in ("desktop_read_bridge", "fuul_update_bridge"):
        shutil.copy2(RUST / f"{name}{SUFFIX}", directory / f"{name}{SUFFIX}")
    result = subprocess.run(
        [str(directory / f"fuul_update_bridge{SUFFIX}"), "--stdio"],
        input=b'{"protocol":1,"id":1,"op":"status"}\n{"protocol":1,"id":2,"op":"close"}\n',
        capture_output=True, check=True, timeout=20,
    )
    status, closed = map(json.loads, result.stdout.splitlines())
    assert status["current_version"] == version
    assert closed["closed"] is True and not status["install_supported"]
    if os.name == "nt":
        deploy = Path(os.environ["QT_SDK"]) / "bin/windeployqt.exe"
        run([deploy, "--release", "--no-translations", "--no-compiler-runtime", target], timeout=180)
        assert (directory / "Qt6Widgets.dll").is_file()
        assert (directory / "platforms/qwindows.dll").is_file()


def package(directory, release, private, public, commit, version, previous):
    return json.loads(run([
        sys.executable, ROOT / "tools/migration/update/prepare_release.py",
        "--bundle", directory, "--out", release, "--private-key", private,
        "--public-key", public, "--platform", PLATFORM, "--version", version,
        "--previous", previous, "--commit", commit,
    ], timeout=240))


def seed(root):
    profile = root / "fuul-native-profile"
    profile.mkdir()
    database = profile / "projects.sqlite3"
    home = root / "home"
    home.mkdir()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
           "FULL_CYCLE_DATA_DIR": str(profile), "HOME": str(home),
           "USERPROFILE": str(home), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    run([sys.executable, ROOT / "tools/migration/desktop/seed_gui_fixture.py", database], env=env)
    connection = sqlite3.connect(database)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        assert connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()
    (profile / ".fuul-test-profile").write_bytes(b"disposable\n")
    return database, env


def installed_command(launcher, root, env, op, version=None, ok=True):
    assert launcher.parent == root
    args = [launcher, "--installed-fixture", op]
    if version is not None:
        args.append(version)
    output = run(args, env=env, ok=ok, timeout=300)
    return json.loads(output) if ok else None


def describe_failure(process, pending, stdout_file, stderr_file):
    print(f"Supervisor exit: {process.poll()}; pending: {pending.exists()}", file=sys.stderr)
    if pending.is_dir():
        print("Pending files:", sorted(p.name for p in pending.iterdir()), file=sys.stderr)
    for label, stream in (("stdout", stdout_file), ("stderr", stderr_file)):
        stream.seek(0, os.SEEK_END)
        stream.seek(max(0, stream.tell() - 16000))
        print(f"Supervisor {label}:\n{stream.read().decode('utf-8', 'replace')}", file=sys.stderr)


def await_session(process, pending, expected, previous=None):
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        assert process.poll() is None, "supervisor exited before live admission"
        try:
            token = (pending / "admission").read_bytes()
            if token == previous or len(token) != 32:
                time.sleep(0.1)
                continue
            if (pending / "continue").read_bytes() == token:
                ready = json.loads((pending / "ready.json").read_bytes())
                assert ready["ready"] and not ready["reader_closed"]
                assert ready["nonce"].encode() == token and ready["version"] == expected
                return token
        except FileNotFoundError:
            pass
        except PermissionError as error:
            if os.name != "nt" or error.winerror not in (32, 33):
                raise
        time.sleep(0.1)
    raise AssertionError("live admission timeout")


def exercise_card(process, pending, token):
    (pending / "test-card").write_bytes(token)
    deadline = time.monotonic() + 90
    proof = pending / "card-closed.json"
    while not proof.is_file():
        assert process.poll() is None, "card interaction terminated the session"
        assert time.monotonic() < deadline, "card quiescence proof timed out"
        time.sleep(0.1)
    report = json.loads(proof.read_bytes())
    assert report["schema"] == 1 and report["nonce"].encode() == token
    assert report["successful_readers"] >= 2 and report["blocked_while_card_open"] is True


def close_with_observer(pending, token):
    # Windows readers can deny delete even after the child has joined.
    # A status observer deliberately retains the admission handle while
    # asking the real GUI to close. The bounded cleanup must tolerate it.
    if os.name == "nt":
        with (pending / "admission").open("rb") as observer:
            assert observer.read() == token
            (pending / "test-close").write_bytes(token)
            time.sleep(0.4)
    else:
        (pending / "test-close").write_bytes(token)


def installed_live_update(launcher, root, env, version, expected, current=None, apply=True):
    pending = root / ".fuul-boot-pending"
    operation = "run-update" if current is not None else "update-run"
    # Spool to private temporary files: a full Qt stderr pipe cannot block
    # the supervisor, and failure diagnostics survive early process exit.
    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        process = subprocess.Popen(
            [launcher, "--installed-fixture", operation, version],
            env=env, stdout=stdout_file, stderr=stderr_file,
        )
        return drive_live_update(process, launcher, root, env, version, expected,
                                 current, apply, stdout_file, stderr_file)


def drive_live_update(process, launcher, root, env, version, expected, current, apply,
                      stdout_file, stderr_file):
    pending = root / ".fuul-boot-pending"
    try:
        token = await_session(process, pending, current or expected)
        time.sleep(0.5)
        assert process.poll() is None and not (pending / "receipt.json").exists()
        # A concurrent installer cannot acquire the supervisor's lease.
        installed_command(launcher, root, env, "probe", ok=False)
        if current is not None and apply:
            exercise_card(process, pending, token)
            (pending / "test-update").write_bytes(token)
            token = await_session(process, pending, expected, previous=token)
            # Confirmation must already be durable while this same GUI is
            # alive; the rollback session must not claim candidate authority.
            history = root / f".fuul-history-{version}"
            assert history.is_dir() and not (root / ".fuul-update").exists()
            if expected == version:
                assert (history / "confirmed").is_file()
                assert (pending / "confirmed-live").read_bytes() == token
            else:
                assert (history / "rolled-back").is_file()
                assert not (pending / "confirmed-live").exists()
            time.sleep(0.5)
            assert process.poll() is None and not (pending / "receipt.json").exists()
        close_with_observer(pending, token)
        process.wait(timeout=30)
        assert process.returncode == 0, "supervisor failed after closing"
        assert not pending.exists()
        stdout_file.seek(0)
        result = json.loads(stdout_file.read())
        assert result["version"] == expected
        if apply:
            assert result["session_closed"] is True
        else:
            assert result["outcome"] == "unchanged"
        return result
    except Exception:
        describe_failure(process, pending, stdout_file, stderr_file)
        raise
    finally:
        if process.poll() is None:
            if (pending / "admission").is_file():
                (pending / "test-close").write_bytes((pending / "admission").read_bytes())
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    commit = run(["git", "rev-parse", "HEAD"]).strip()
    with tempfile.TemporaryDirectory(prefix="fuul signed Qt installation ") as temp:
        temp = Path(temp)
        root = temp / "installation"
        root.mkdir()
        (root / ".fuul-install-fixture").write_bytes(b"FUUL disposable installation v1\n")
        releases = root / "releases"
        releases.mkdir()
        key, public = temp / "signing.pem", temp / "public.pem"
        run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", key])
        run(["openssl", "pkey", "-in", key, "-pubout", "-out", public])
        (root / "publisher.raw").write_bytes(public_der(public))
        old, new = temp / "bundle-v1", temp / "bundle-v2"
        bundle(old, "0.1.0")
        run(["cmake", "-S", ROOT / "desktop/qt", "-B", BUILD,
             "-DFUUL_DESKTOP_BUILD_VERSION=0.2.0"])
        run(["cmake", "--build", BUILD, "--config", "Release", "--parallel", "2"], timeout=240)
        # Rebuild the actual Rust update bridge with the same compile-time
        # product generation. option_env! participates in Cargo invalidation.
        env = {**os.environ, "FUUL_DESKTOP_BUILD_VERSION": "0.2.0"}
        run(["cargo", "+1.100.1", "build", "--manifest-path", ROOT / "rust/Cargo.toml",
             "--locked", "--offline", "-p", "fuul-application-core",
             "--bin", "fuul_update_bridge"], env=env, timeout=240)
        bundle(new, "0.2.0")
        assert digest(old / f"fuul{SUFFIX}") != digest(new / f"fuul{SUFFIX}")
        for directory, version, previous in [(old, "0.1.0", "0.0.0"),
                (new, "0.2.0", "0.1.0"), (old, "0.3.0", "0.2.0")]:
            # v3 is a validly signed but wrong-build payload: v1's actual
            # generation-bound receipt cannot satisfy signed v3 identity.
            print(json.dumps(package(directory, releases / version, key, public,
                                     commit, version, previous)))
        database, env = seed(root)
        before = digest(database)
        # Keep the actual supervisor outside either installed generation.
        launcher = root / f"fuul_update_install{SUFFIX}"
        shutil.copy2(RUST / launcher.name, launcher)
        launcher_before = digest(launcher)
        for name in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QTDIR"):
            env.pop(name, None)
        if os.name == "nt":
            sdk = (Path(os.environ["QT_SDK"]) / "bin").resolve()
            env["PATH"] = os.pathsep.join(part for part in env["PATH"].split(os.pathsep)
                                         if Path(part).resolve() != sdk)
        else:
            env["QT_QPA_PLATFORM"] = "offscreen"
        result = installed_command(launcher, root, env, "install", "0.1.0")
        assert result["outcome"] == "installed" and result["version"] == "0.1.0"
        assert installed_command(launcher, root, env, "probe")["version"] == "0.1.0"
        result = installed_live_update(launcher, root, env, "0.2.0", "0.1.0", current="0.1.0", apply=False)
        assert result["outcome"] == "unchanged"
        assert not (root / ".fuul-history-0.2.0").exists()
        result = installed_live_update(launcher, root, env, "0.2.0", "0.2.0", current="0.1.0")
        assert result["outcome"] == "Confirmed" and result["version"] == "0.2.0"
        assert installed_command(launcher, root, env, "probe")["version"] == "0.2.0"
        result = installed_live_update(launcher, root, env, "0.3.0", "0.2.0", current="0.2.0")
        assert result["outcome"] == "RolledBack" and result["version"] == "0.2.0"
        installed_command(launcher, root, env, "update", "0.1.0", ok=False)
        assert installed_command(launcher, root, env, "probe")["version"] == "0.2.0"
        assert digest(root / "current" / f"fuul{SUFFIX}") == digest(new / f"fuul{SUFFIX}")
        assert digest(root / ".fuul-history-0.2.0/previous" / f"fuul{SUFFIX}") == digest(old / f"fuul{SUFFIX}")
        assert digest(database) == before
        assert digest(launcher) == launcher_before
        assert not (root / "current" / launcher.name).exists()
        check = sqlite3.connect(database)
        try:
            assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            check.close()
        backups = sorted(database.parent.glob("db_backups/db_m10_*.zip"))
        assert len(backups) == 3
        assert not (root / ".fuul-update").exists()
        # Simulate the durable guard after an uncertain owned process; a
        # subsequent invocation must not apply/boot even with a free OS lock.
        pending = root / ".fuul-boot-pending"
        pending.mkdir()
        installed_command(launcher, root, env, "probe", ok=False)
        assert digest(database) == before
        pending.rmdir()
        print("PASS signed native Qt v1/v2 install, version-bound render, verified SQLite backup, rollback, live supervised handoff and persisted floor")
        exercise_managed(temp / "managed", root, env, seed, await_session)


if __name__ == "__main__":
    main()
