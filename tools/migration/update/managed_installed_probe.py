"""Signed Qt update with a continuously locked, distinct managed source profile."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile

from prepare_release import ROOT, digest
from release_probe import run

SUFFIX = ".exe" if os.name == "nt" else ""
BIN = ROOT / "rust/target/debug"


def command(root, op, version):
    return [BIN / ("fuul_update_profile_lab" + SUFFIX),
            "--managed-profile-twin", root, op, version]


def bridge_refusal(database, mode, env):
    result = subprocess.run([BIN / ("desktop_read_bridge" + SUFFIX), database, mode],
                            input=b"", capture_output=True, env=env, timeout=30)
    assert result.returncode != 0 and not result.stdout, (result.stdout, result.stderr)


def live_update(root, database, env, version, expected, await_session, interrupt=False):
    pending = root / "install/.fuul-boot-pending"
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        operation = "checkpoint-update-interrupt-release" if interrupt else "checkpoint-update"
        child = subprocess.Popen(command(root, operation, version),
                                 env=env, stdout=stdout, stderr=stderr)
        try:
            token = await_session(child, pending, expected)
            history = root / "install" / f".fuul-history-{version}"
            assert (history / ("confirmed" if version == expected else "rolled-back")).is_file()
            # At the actual admitted candidate/retained GUI, neither source
            # owner nor direct writer can reopen the managed source.
            bridge_refusal(database, "--managed-disposable-profile", env)
            bridge_refusal(database, "--fixture-write", env)
            assert (database.parent / ".fuul-managed-update-pending/plan.json").is_file()
            assert child.poll() is None
            (pending / "test-close").write_bytes(token)
            child.wait(timeout=45)
            stdout.seek(0)
            stderr.seek(0)
            output, errors = stdout.read(), stderr.read()
            if interrupt:
                assert child.returncode == 74, (output, errors)
                return None
            assert child.returncode == 0, (output, errors)
            return json.loads(output)
        finally:
            if child.poll() is None:
                ticket = pending / "admission"
                if ticket.is_file():
                    (pending / "test-close").write_bytes(ticket.read_bytes())
                try:
                    child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            if child.returncode and not (interrupt and child.returncode == 74):
                stderr.seek(0)
                print(stderr.read().decode("utf-8", "replace")[-8000:])


def assert_checkpoint(root, version, expected, before):
    data = root / "fuul-native-profile"
    backup = data / "db_backups" / f"db_m10_writable_twin-{version}.zip"
    files = data / "db_backups" / f"m10-profile-files-{version}" / "files"
    with zipfile.ZipFile(backup) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for row in manifest["databases"]:
            payload = archive.read("files/" + row["path"])
            assert hashlib.sha256(payload).hexdigest() == row["sha256"]
        assert {row["path"] for row in manifest["databases"]} == {
            "projects.sqlite3", "diagnostics.sqlite3"}
        copy = root / "install/fuul-native-profile/projects.sqlite3"
        assert copy.read_bytes() == archive.read("files/projects.sqlite3")
    with closing(sqlite3.connect(copy)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT title_ru FROM projects ORDER BY id LIMIT 1").fetchone() == (expected,)
    assert (files / "ui_preferences.json").read_bytes() == (data / "ui_preferences.json").read_bytes()
    assert {path: digest(data / path) for path in before} == before
    return digest(backup)


def exercise_managed(root, previous_install, env, seed, await_session):
    root.mkdir()
    install = root / "install"
    install.mkdir()
    shutil.copytree(previous_install / "releases", install / "releases", copy_function=os.link)
    shutil.copy2(previous_install / "publisher.raw", install / "publisher.raw")
    (install / ".fuul-install-fixture").write_bytes(b"FUUL disposable installation v1\n")
    (install / ".fuul-writable-install").write_bytes(b"FUUL writable twin install v1\n")
    database, _ = seed(root)
    data = database.parent
    env = {**env, "FULL_CYCLE_DATA_DIR": str(data),
           "HOME": str(root / "home"), "USERPROFILE": str(root / "home")}
    (data / ".fuul-writable-data").write_bytes(b"FUUL writable twin data v1\n")
    (data / ".fuul-managed-profile").write_bytes(b"managed-disposable\n")
    (data / "db_backups").mkdir(exist_ok=True)
    (data / "ui_preferences.json").write_bytes(b'{"theme":"dark"}')
    with closing(sqlite3.connect(data / "diagnostics.sqlite3")) as db, db:
        db.execute("CREATE TABLE fixture(value TEXT)")
        db.execute("INSERT INTO fixture VALUES('keep')")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        title = db.execute("SELECT title_ru FROM projects ORDER BY id LIMIT 1").fetchone()[0]
    tracked = ["projects.sqlite3", "diagnostics.sqlite3", "ui_preferences.json"]
    before = {path: digest(data / path) for path in tracked}
    result = json.loads(run(command(root, "checkpoint-install", "0.1.0"), env=env, timeout=300))
    assert result["outcome"] == "installed" and result["source_unchanged"]
    first = assert_checkpoint(root, "0.1.0", title, before)
    fence = data / ".fuul-managed-update-pending"
    assert not fence.exists()
    assert (data / "db_backups/m10-source-release-0.1.0/completed.json").is_file()
    bridge_refusal(install / "fuul-native-profile/projects.sqlite3", "--fixture-write", env)
    # A new committed fixture value must be in the next startup projection,
    # not a stale copy of the initial installation.
    title = "Committed managed checkpoint title"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE projects SET title_ru=? WHERE id=(SELECT MIN(id) FROM projects)", (title,))
    (data / "ui_preferences.json").write_bytes(b'{"theme":"light"}')
    before = {path: digest(data / path) for path in tracked}
    result = live_update(root, database, env, "0.2.0", "0.2.0", await_session)
    assert result["outcome"] == "Confirmed" and result["source_unchanged"]
    second = assert_checkpoint(root, "0.2.0", title, before)
    # The supervisor exits after the joined rollback session and durable
    # completion receipt but before archiving the source fence.
    live_update(root, database, env, "0.3.0", "0.2.0", await_session, interrupt=True)
    completion = fence / "completed.json"
    assert completion.is_file()
    assert json.loads(completion.read_bytes())["outcome"] == "RolledBack"
    bridge_refusal(database, "--managed-disposable-profile", env)
    bridge_refusal(database, "--fixture-write", env)
    run(command(root, "checkpoint-release", "0.2.0"), env=env, ok=False)
    original = completion.read_bytes()
    completion.write_bytes(b"{}")
    run(command(root, "checkpoint-release", "0.3.0"), env=env, ok=False)
    assert fence.is_dir()
    completion.write_bytes(original)
    result = json.loads(run(command(root, "checkpoint-release", "0.3.0"), env=env))
    assert result["outcome"] == "released" and result["version"] == "0.2.0"
    assert not fence.exists()
    assert (data / "db_backups/m10-source-release-0.3.0/completed.json").is_file()
    assert_checkpoint(root, "0.3.0", title, before)
    run(command(root, "checkpoint-update", "0.1.0"), env=env, ok=False)
    assert digest(data / "db_backups/db_m10_writable_twin-0.1.0.zip") == first
    assert digest(data / "db_backups/db_m10_writable_twin-0.2.0.zip") == second
    assert not (install / ".fuul-boot-pending").exists()
    assert not (install / ".fuul-update").exists()
    result = subprocess.run([BIN / ("desktop_read_bridge" + SUFFIX), database,
                             "--managed-disposable-profile"], input=b"",
                            env=env, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    print("PASS managed checkpointed signed Qt install, update and rollback")
