"""Signed Qt update with a continuously locked, distinct managed source profile."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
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
    run([sys.executable, ROOT / "tools/migration/desktop/seed_card_gui_fixture.py", database],
        env=env, timeout=60)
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
    exercise_writable_session(root, database, env)


def chapter_rows(database):
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM source_chapters ORDER BY id")]


def local_controls(database):
    with closing(sqlite3.connect(database)) as db:
        return (db.execute("SELECT id,lifecycle_status FROM projects ORDER BY id").fetchall(),
                db.execute("SELECT project_id,project_source_id,source_chapter_index,rulate_chapter_id "
                           "FROM source_rulate_links ORDER BY 1,2,3,4").fetchall())


def exercise_writable_session(root, database, env):
    install = root / "install"
    guard = install / ".fuul-managed-session"
    data = database.parent
    before = chapter_rows(database)
    old_projects, old_links = local_controls(database)
    old_diag = digest(data / "diagnostics.sqlite3")
    old_settings = digest(data / "ui_preferences.json")
    target = next(row for row in before if row["chapter_index"] == 2)
    with closing(sqlite3.connect(database)) as db:
        project = db.execute("SELECT id FROM projects WHERE rulate_book_id=900001").fetchone()[0]
    # Malformed session plans are rejected before the GUI admission guard or
    # any source mutation. The test profile deliberately has no browser cache.
    worker_plan = data / ".fuul-managed-worker-session.json"
    for plan in (
        None,
        {"schema": 1, "translation": "none", "publication": False},
        {"schema": 1, "translation": "live", "publication": False},
        {"schema": 1, "translation": "none", "publication": False,
         "collection_origin": "https://example.invalid"},
        {"schema": 1, "translation": "none", "publication": True},
        {"schema": 1, "translation": "none", "publication": False,
         "collection_origin": "http://127.0.0.1:12345"},
        {"schema": 1, "translation": "batch", "publication": False},
    ):
        if plan is not None:
            worker_plan.write_text(json.dumps(plan), encoding="utf-8")
        run(command(root, "checkpoint-run-workers", "0.2.0"), env=env, ok=False)
        assert not guard.exists() and chapter_rows(database) == before
    worker_plan.unlink()
    # The supervisor must never open the stale signed v1 generation for writing.
    run(command(root, "checkpoint-card-test", "0.1.0"), env=env, ok=False)
    assert not guard.exists()
    # Model a previously interrupted managed session. No update or second
    # installed session may proceed, even if its process locks are free.
    guard.mkdir()
    run(command(root, "checkpoint-card-test", "0.2.0"), env=env, ok=False)
    run(command(root, "checkpoint-update", "0.4.0"), env=env, ok=False)
    assert guard.is_dir() and chapter_rows(database) == before
    guard.rmdir()  # only this artificially created disposable test marker
    result = json.loads(run(command(root, "checkpoint-card-test", "0.2.0"), env=env, timeout=300))
    assert result["outcome"] == "managed_session_closed" and result["writable_fixture"]
    assert result["version"] == "0.2.0" and not guard.exists()
    # Inspect before opening any Python connection (which could hide the
    # last-reader WAL/SHM regression by cleaning it on close).
    for db in (database, data / "diagnostics.sqlite3"):
        assert not any(Path(str(db) + suffix).exists()
                       for suffix in ("-wal", "-shm", "-journal")), db
    after = chapter_rows(database)
    observed = next(row for row in after if row["id"] == target["id"])
    assert observed["edited_source_text"] == "手动修订 — сохранённая копия"
    assert observed["translation_status"] == "stale" and observed["edited_at"]
    # Every other row and the original source/translation fields remain unchanged.
    for field in ("edited_source_text", "edited_text_len", "edited_at",
                  "translation_status", "updated_at"):
        target[field] = observed[field]
    assert before == after
    projects, links = local_controls(database)
    expected_projects = [(pid, "completed" if pid == project else state)
                         for pid, state in old_projects]
    source = target["project_source_id"]
    expected_links = [row for row in old_links if not (row[0] == project and row[3] == 9000011)]
    expected_links.extend((project, source, index, 9000012) for index in (2, 4))
    assert projects == expected_projects and links == sorted(set(expected_links))
    assert digest(data / "diagnostics.sqlite3") == old_diag
    assert digest(data / "ui_preferences.json") == old_settings
    assert (install / "managed-card-evidence/card_local_controls_saved.png").is_file()
    assert (install / "managed-card-evidence/chapter_source_saved.png").is_file()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    print("PASS confirmed signed Qt writable profile session and independent SQLite readback")
