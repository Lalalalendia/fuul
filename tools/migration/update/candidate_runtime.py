"""Native signed candidate runtime contract; no real user profile or provider calls."""
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from prepare_release import ROOT, digest, inventory, ordinary
from candidate_browser import exercise_browser


WORKERS = (
    "fuul_collect_source",
    "fuul_translate_source",
    "fuul_translate_batch",
    "fuul_publication_lab",
)


def suffix(platform):
    return ".exe" if platform == "windows-x64" else ""


def stable_names(platform):
    ending = suffix(platform)
    return tuple(name + ending for name in ("fuul_update_install", "fuul_update_profile_lab"))


def executable(stage, name, platform):
    path = stage / (name + suffix(platform))
    mode = ordinary(path).st_mode
    if not stat.S_ISREG(mode) or (platform == "linux-x64" and not mode & 0o111):
        raise ValueError("missing or nonexecutable signed component: " + name)
    return path


def file_hashes(stage):
    return {relative: digest(path) for relative, path, _ in inventory(stage)}


def refusal(worker, root, env):
    result = subprocess.run([str(worker)], input=b"", capture_output=True,
                            cwd=root, env=env, timeout=30)
    if result.returncode == 0 or result.stdout.strip() or not result.stderr.strip():
        raise ValueError("worker failed explicit-argument refusal: " + worker.name)


def exercise_workers(stage, platform):
    """Reuse functional offline GUI oracles on the verified staged executables."""
    stage = stage.resolve(strict=True)
    before = file_hashes(stage)
    gui = executable(stage, "fuul", platform)
    bridge = executable(stage, "desktop_read_bridge", platform)
    workers = {name: executable(stage, name, platform) for name in WORKERS}
    if set(stable_names(platform)) & set(before):
        raise ValueError("stable supervisor belongs outside signed generation")
    with tempfile.TemporaryDirectory(prefix="fuul-signed-worker-") as temp:
        root = Path(temp).resolve()
        home = root / "home"
        home.mkdir()
        empty = root / "unadmitted"
        empty.mkdir()
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
               "FULL_CYCLE_DATA_DIR": str(empty), "HOME": str(home),
               "USERPROFILE": str(home), "PYTHONUTF8": "1",
               "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QTDIR"):
            env.pop(name, None)
        if platform == "linux-x64":
            env["QT_QPA_PLATFORM"] = "offscreen"
        for worker in workers.values():
            refusal(worker, empty, env)
        if list(empty.iterdir()):
            raise ValueError("worker refusal modified unadmitted directory")
        print("PASS signed generation contains all four explicitly gated Rust workers", flush=True)
        for script, worker, label, extra in (
            ("qt_translation_probe.py", "fuul_translate_source", "translation", []),
            ("qt_batch_probe.py", "fuul_translate_batch", "batch", ["--recorded-only"]),
            ("qt_publication_lab_probe.py", "fuul_publication_lab", "publication", []),
        ):
            output = root / label
            subprocess.run([sys.executable, str(ROOT / "tools/migration/desktop" / script),
                            str(gui), str(bridge), str(workers[worker]), str(output), *extra],
                           env=env, cwd=ROOT, timeout=480, check=True)
        # Exercise the actual signed Qt and reader on a synthetic, admitted
        # legacy profile, including the read-only portable startup proof.
        sys.path.insert(0, str(ROOT / "tools/migration/desktop"))
        from workspace_probe import exercise_live_workspace
        exercise_live_workspace(stage, root, env)
        exercise_browser(stage, platform, gui, bridge, workers["fuul_collect_source"], root, env)
        if file_hashes(stage) != before:
            raise ValueError("runtime execution changed signed generation")
    print("PASS verified signed Qt staged collection, translation, batch and recorded publication; unchanged payload")
