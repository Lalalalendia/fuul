"""Actual installer entry-point negative acceptance, on disposable local data.

No real user profile, production publisher key, network or release involved.
"""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def refuse(launcher, args):
    result = subprocess.run([str(launcher), *map(str, args)], capture_output=True, timeout=20)
    assert result.returncode != 0, (args, result.stdout, result.stderr)
    assert not result.stdout.strip(), result.stdout
    return result.stderr.decode("utf-8", "replace")


def snapshot(root):
    # The installer may create its stable lock after admitting an exact
    # fixture marker. It must not change any profile or generation bytes.
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*")
            if path.is_file() and path.name != ".fuul-install.lock"}


def seed(root):
    profile = root / "fuul-native-profile"
    profile.mkdir()
    with closing(sqlite3.connect(profile / "projects.sqlite3")) as db, db:
        db.execute("create table retained(id integer primary key, title text)")
        db.execute("insert into retained values(1, 'preserve this record')")
    current = root / "current"
    current.mkdir()
    (current / "application.bin").write_bytes(b"retained generation")
    (profile / "settings.json").write_text('{"keep":true}', encoding="utf-8")


def main():
    suffix = ".exe" if os.name == "nt" else ""
    launcher = ROOT / f"rust/target/debug/fuul_update_install{suffix}"
    with tempfile.TemporaryDirectory(prefix="fuul-production-hold-") as temp:
        root = Path(temp).resolve() / "installation"
        root.mkdir()
        seed(root)
        installed = root / launcher.name
        shutil.copy2(launcher, installed)
        before = snapshot(root)
        refuse(launcher, ["--installation", root, "install", "0.2.0"])
        assert "only disposable" in refuse(
            launcher, ["--disposable-installation", root, "install", "0.2.0"])
        assert "only disposable" in refuse(installed, ["--installed-fixture", "probe"])
        assert snapshot(root) == before
        assert not (root / ".fuul-install.lock").exists()
        marker = root / ".fuul-install-fixture"
        marker.write_bytes(b"FUUL disposable installation v1\n")
        before = snapshot(root)
        assert "fixture profile marker absent" in refuse(
            launcher, ["--disposable-installation", root, "update", "0.2.0"])
        assert "fixture profile marker absent" in refuse(installed, ["--installed-fixture", "run"])
        assert snapshot(root) == before
        profile_marker = root / "fuul-native-profile/.fuul-test-profile"
        profile_marker.write_bytes(b"production\n")
        before = snapshot(root)
        assert "invalid locked disposable profile marker" in refuse(
            launcher, ["--disposable-installation", root, "run"])
        assert "invalid locked disposable profile marker" in refuse(
            installed, ["--installed-fixture", "run"])
        assert snapshot(root) == before
        assert not (root / ".fuul-update").exists()
        assert not (root / ".fuul-boot-pending").exists()
        with closing(sqlite3.connect(root / "fuul-native-profile/projects.sqlite3")) as db:
            assert db.execute("select title from retained").fetchone()[0] == "preserve this record"
    print("PASS production entry points refuse unadmitted roots and profiles")


if __name__ == "__main__":
    main()
