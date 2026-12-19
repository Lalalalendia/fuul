"""Cross-tool signing acceptance on disposable native executables only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from prepare_release import ROOT, public_der
from publisher_probe import exercise as exercise_publisher
from multiplatform_probe import exercise as exercise_multiplatform


def run(args, env=None, ok=True, timeout=180):
    result = subprocess.run(
        [str(arg) for arg in args], env=env, cwd=ROOT, timeout=timeout,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if (result.returncode == 0) != ok:
        print(result.stdout[-10000:])
        print(result.stderr[-10000:])
        raise RuntimeError(f"unexpected subprocess exit {result.returncode}")
    return result.stdout


def verify(verifier, release, public, staging, ok=True, floor="0.1.0"):
    return run([verifier, "--offline-preview", release, public, "0.1.0", floor,
                staging], ok=ok)


def main():
    suffix = ".exe" if os.name == "nt" else ""
    platform = "windows-x64" if os.name == "nt" else "linux-x64"
    verifier = ROOT / f"rust/target/debug/fuul_update_verify{suffix}"
    candidate = Path(os.environ["FUUL_UPDATE_V2"])
    commit = run(["git", "rev-parse", "HEAD"]).strip()
    with tempfile.TemporaryDirectory(prefix="fuul disposable signing ") as temp:
        root = Path(temp)
        key = root / "ephemeral.pem"
        public_pem = root / "ephemeral-public.pem"
        other = root / "other.pem"
        other_public = root / "other-public.pem"
        raw = root / "public.raw"
        wrong_raw = root / "other.raw"
        run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", key])
        run(["openssl", "pkey", "-in", key, "-pubout", "-out", public_pem])
        run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", other])
        run(["openssl", "pkey", "-in", other, "-pubout", "-out", other_public])
        raw.write_bytes(public_der(public_pem))
        wrong_raw.write_bytes(public_der(other_public))
        bundle = root / "bundle"
        bundle.mkdir()
        shutil.copy2(candidate, bundle / f"fuul{suffix}")
        (bundle / "runtime").mkdir()
        (bundle / "runtime/driver.bin").write_bytes(b"fixture runtime")
        release = root / "release"
        command = [sys.executable, ROOT / "tools/migration/update/prepare_release.py",
                   "--bundle", bundle, "--out", release, "--private-key", key,
                   "--public-key", public_pem, "--platform", platform,
                   "--version", "0.2.0", "--previous", "0.1.0", "--commit", commit]
        exercise_publisher(root, key, public_pem, other, other_public, command, run)
        print(run(command).strip())
        # The synthetic Linux bundle needs POSIX executable permission bits.
        # Windows consumes the real combined package in the native matrix.
        if os.name != "nt":
            exercise_multiplatform(root, bundle, platform, key, public_pem, raw,
                                   commit, verifier, run)
        # Release contains only the four assets, never private/public key files.
        manifest = json.loads((release / "latest.json").read_bytes())
        artifact = manifest["artifacts"][platform]
        filename = artifact["filename"]
        assert set(p.name for p in release.iterdir()) == {
            filename, filename + ".sig", "latest.json", "latest.json.sig"}
        assert manifest["source_commit"] == commit
        stage = root / "stage"
        stage.mkdir()
        receipt = json.loads(verify(verifier, release, raw, stage))
        assert receipt["version"] == "0.2.0"
        assert receipt["files"] == 2 and receipt["production_authority"] is False
        assert receipt["sha256"] == artifact["sha256"]
        assert (stage / "fuul-stage-0.2.0" / f"fuul{suffix}").read_bytes() == candidate.read_bytes()

        refuse = root / "refuse"
        refuse.mkdir()
        verify(verifier, release, wrong_raw, refuse, ok=False)
        verify(verifier, release, raw, refuse, ok=False, floor="0.3.0")
        for name in ("latest.json", "latest.json.sig", filename, filename + ".sig"):
            path = release / name
            data = path.read_bytes()
            changed = bytearray(data)
            changed[len(changed) // 2] ^= 1
            path.write_bytes(changed)
            try:
                verify(verifier, release, raw, refuse, ok=False)
                assert not list(refuse.iterdir())
            finally:
                path.write_bytes(data)
        assert not list(refuse.iterdir())
        run(command, ok=False)  # Existing output is never overwritten.
        wrong_command = command.copy()
        wrong_command[wrong_command.index("--public-key") + 1] = other_public
        wrong_command[wrong_command.index("--out") + 1] = root / "wrong-key-release"
        run(wrong_command, ok=False)
        assert not (root / "wrong-key-release").exists()
        env = {**os.environ, "FUUL_UPDATE_RELEASE": str(release),
               "FUUL_UPDATE_PUBLIC_KEY": str(raw)}
        print(run(["cargo", "+1.100.1", "test", "--manifest-path", ROOT / "rust/Cargo.toml",
                   "--locked", "-p", "fuul-application-core", "--lib",
                   "updater::tests::transaction_fixture::signed_release::openssl_release_upgrade",
                   "--", "--ignored", "--exact", "--nocapture"], env=env, timeout=180))
        print("PASS independent release signer, Rust verifier, wrong keys, tamper, floor and upgrade")


if __name__ == "__main__":
    main()
