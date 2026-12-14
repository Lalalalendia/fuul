"""User-oriented preview smoke: import, real Qt edit, restart, original untouched."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SUFFIX = ".exe" if os.name == "nt" else ""


def run(args, env, ok=True, timeout=180):
    result = subprocess.run([str(x) for x in args], env=env, capture_output=True,
                            timeout=timeout)
    if (result.returncode == 0) != ok:
        raise AssertionError((args, result.returncode, result.stdout, result.stderr))
    return result


def projects(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM projects ORDER BY id")]


def hashes(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def stage(gui, bridge, program, env):
    program.mkdir()
    shutil.copy2(gui, program / ("fuul" + SUFFIX))
    shutil.copy2(bridge, program / ("desktop_read_bridge" + SUFFIX))
    if os.name == "nt":
        deploy = Path(env["QT_SDK"]) / "bin/windeployqt.exe"
        run([deploy, "--release", "--no-translations", program / "fuul.exe"], env, timeout=240)
        assert (program / "platforms/qwindows.dll").is_file()
    (program / "README.txt").write_text(
        "FUUL local preview (internal candidate, not the production release).\n"
        "Extract the complete folder and start fuul.exe (Windows) or ./fuul (Linux).\n"
        "Linux requires system Qt6 Widgets and the platform plugin.\n"
        "Close the old Python application before selecting its data directory.\n"
        "FUUL makes a separate local copy; it does not edit the original.\n"
        "Only local operations are admitted. Real providers, collection, publication,\n"
        "complete functional parity and automatic updates are not accepted yet.\n"
        "Never delete SQLite WAL/SHM/journal files manually.\n",
        encoding="utf-8",
    )


def exercise(program, root, env):
    source = root / "fuul-native-source"
    source.mkdir()
    source_db = source / "projects.sqlite3"
    source_env = {**env, "FULL_CYCLE_DATA_DIR": str(source)}
    run([sys.executable, ROOT / "tools/migration/desktop/seed_gui_fixture.py", source_db], source_env)
    with closing(sqlite3.connect(source_db)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    glossary = source / "gemini/projects/project_1/project_glossary.json"
    glossary.parent.mkdir(parents=True, exist_ok=True)
    glossary.write_text("[]", encoding="utf-8")
    (source / "db_backups").mkdir(exist_ok=True)
    (source / "db_backups/history.txt").write_text("keep original history", encoding="utf-8")
    expected = projects(source_db)
    before = hashes(source)
    target = root / "fuul-native-workspace"
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    gui = program / ("fuul" + SUFFIX)

    # Refuse an unresolved SQLite sidecar before creating any workspace.
    wal = source / "projects.sqlite3-wal"
    wal.write_bytes(b"fixture unresolved journal")
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert not target.exists() and wal.read_bytes() == b"fixture unresolved journal"
    wal.unlink()
    assert hashes(source) == before

    # Refuse a pending restore, even though its containing history directory
    # would otherwise be excluded from a legacy copy.
    pending = source / "db_backups/restore_pending.json"
    pending.write_text("{}", encoding="utf-8")
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert not target.exists()
    pending.unlink()

    # Real Qt account switching, filtering, and pin/unpin/repin via the same
    # no-argument workspace startup path; only the folder picker is scripted.
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert (target / ".fuul-workspace-ready").is_file()
    assert (target / "gemini/projects/project_1/project_glossary.json").read_bytes() == glossary.read_bytes()
    assert not (target / "db_backups/history.txt").exists()
    assert hashes(source) == before
    for row in expected:
        if row["rulate_book_id"] == 900001:
            row["is_pinned"] = 1
    assert projects(target / "projects.sqlite3") == expected

    # Reopen the same copy without reimporting, confirm actual GUI state,
    # and refuse a second import into the already existing workspace.
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert projects(target / "projects.sqlite3") == expected
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert projects(target / "projects.sqlite3") == expected
    assert hashes(source) == before
    # Use the same startup entry and actual modal registration forms.
    marker = root / "registry-test"
    marker.touch()
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    marker.unlink()
    with closing(sqlite3.connect(target / "projects.sqlite3")) as db:
        account = db.execute(
            "SELECT id,site_user_id,auth_status FROM rulate_accounts WHERE login='reference-new'"
        ).fetchone()
        assert account is not None and account[1:] == (900000003, "new")
        assert db.execute("SELECT COUNT(*) FROM rulate_accounts").fetchone() == (3,)
        assert db.execute(
            "SELECT account_id,title_ru,rulate_chapter_count FROM projects WHERE rulate_book_id=900005"
        ).fetchone() == (account[0], "Новый проект", 12)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    registered = projects(target / "projects.sqlite3")
    assert len(registered) == 5
    assert [row for row in registered if row["rulate_book_id"] != 900005] == expected
    (root / "registry-reopen").touch()
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert projects(target / "projects.sqlite3") == registered
    assert hashes(source) == before
    print("PASS local account and project creation, duplicate refusal, restart and unchanged original")
    print("PASS local preview import, real Qt write, restart and unchanged original")


def main():
    gui, bridge, evidence, output = (Path(arg).resolve() for arg in sys.argv[1:])
    evidence.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="fuul-preview-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        home.mkdir()
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home),
               "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if os.name != "nt":
            env["QT_QPA_PLATFORM"] = "offscreen"
        program = root / "FUUL-preview"
        stage(gui, bridge, program, env)
        exercise(program, root, env)
        shutil.copytree(root / "evidence/initial", evidence / "initial")
        (evidence / "result.txt").write_text(
            "PASS local preview import, real Qt write, restart and unchanged original\n",
            encoding="utf-8",
        )
        output.mkdir(parents=True, exist_ok=False)
        if os.name == "nt":
            shutil.make_archive(str(output / "FUUL-local-preview-windows"), "zip",
                                root_dir=root, base_dir=program.name)
        else:
            with tarfile.open(output / "FUUL-local-preview-linux.tar.gz", "w:gz") as archive:
                archive.add(program, arcname=program.name)


if __name__ == "__main__":
    main()
