"""Two-platform manifest contract with an explicitly synthetic foreign payload.

Actual cross-platform Qt/Rust executable packaging is tested separately by
M10J1's two native build jobs. This fast probe tests the shared schema.
"""
import hashlib
import json
import sys

from prepare_release import ROOT
from release_review_probe import exercise as exercise_review


def exercise(root, native_bundle, platform, key, public, raw, commit, verifier, run):
    foreign = root / "synthetic-foreign-bundle"
    foreign.mkdir()
    target = foreign / ("fuul" if platform == "windows-x64" else "fuul.exe")
    target.write_bytes(b"synthetic foreign payload, not a native executable")
    target.chmod(0o755)
    windows, linux = ((native_bundle, foreign) if platform == "windows-x64"
                      else (foreign, native_bundle))
    output = root / "combined-release"
    command = [sys.executable, ROOT / "tools/migration/update/prepare_release.py",
               "--windows-bundle", windows, "--linux-bundle", linux,
               "--out", output, "--private-key", key, "--public-key", public,
               "--version", "0.2.0", "--previous", "0.1.0", "--commit", commit]
    report = json.loads(run(command))
    assert set(report["platforms"]) == {"windows-x64", "linux-x64"}
    assert report["published"] is False and not report["pinned_publisher_checked"]
    manifest = json.loads((output / "latest.json").read_bytes())
    assert manifest["source_commit"] == commit
    assert set(manifest["artifacts"]) == {"windows-x64", "linux-x64"}
    expected = {"latest.json", "latest.json.sig"}
    for kind, artifact in manifest["artifacts"].items():
        name = f"FUUL-0.2.0-{kind}.zip"
        assert artifact["filename"] == name
        expected.update({name, name + ".sig"})
    assert {p.name for p in output.iterdir()} == expected
    stage = root / "combined-stage"
    stage.mkdir()
    receipt = json.loads(run([verifier, "--offline-preview", output, raw,
                              "0.1.0", "0.1.0", stage]))
    assert receipt["archive"] == f"FUUL-0.2.0-{platform}.zip"
    assert receipt["sha256"] == manifest["artifacts"][platform]["sha256"]
    assert receipt["production_authority"] is False
    exercise_review(root, output, raw, commit, run)
    run(command, ok=False)
    # Missing, conflicting or invalid foreign input must fail before output.
    rejected = root / "combined-rejected"
    reject = command.copy()
    reject[reject.index("--out") + 1] = rejected
    fingerprint = hashlib.sha256(raw.read_bytes()).hexdigest()
    run(reject + ["--require-pinned-publisher", "--publisher-fingerprint", fingerprint],
        ok=False)
    assert not rejected.exists()
    missing = reject.copy()
    i = missing.index("--linux-bundle")
    del missing[i:i + 2]
    run(missing, ok=False)
    run(reject + ["--bundle", native_bundle, "--platform", platform], ok=False)
    target.unlink()
    run(reject, ok=False)
    assert not rejected.exists()
    print("PASS shared Windows/Linux manifest, six assets, native selection and invalid-input refusal")
