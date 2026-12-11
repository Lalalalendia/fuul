"""Protect the accepted Rust pin without touching the Python reference."""
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {
    "backup-policy.yml", "parity-lab.yml", "repository-rules.yml", "rust-core.yml",
}


def workflow_pins(source):
    """Read the explicit command forms already used by the FUUL workflows."""
    installs, commands = [], []
    for line in source.splitlines():
        line = line.strip()
        if line.startswith("#"):
            continue
        if line.startswith("run: "):
            line = line[5:].lstrip()
        match = re.match(r"rustup\s+toolchain\s+install\s+(\S+)", line)
        if match:
            installs.append(match.group(1))
        match = re.match(r"(?:cargo|rustc)\s+(\S+)", line)
        if match:
            selection = match.group(1)
            commands.append(selection[1:] if selection.startswith("+") else None)
    return installs, commands


class RustConfigTests(unittest.TestCase):
    def test_workspace_and_ci_use_the_accepted_rust_config(self):
        pin = tomllib.loads((ROOT / "rust/rust-toolchain.toml").read_text())[
            "toolchain"
        ]["channel"]
        self.assertRegex(pin, r"^1\.\d+\.\d+$")
        policy = tomllib.loads((ROOT / "architecture/rust-policy.toml").read_text())
        self.assertEqual(policy["toolchain"], pin)
        workspace = tomllib.loads((ROOT / "rust/Cargo.toml").read_text())["workspace"]
        self.assertEqual(workspace["resolver"], "3")
        self.assertEqual(workspace["package"]["rust-version"], pin)
        edition = workspace.get("package", {}).get("edition")
        for pattern in workspace["members"]:
            manifests = list((ROOT / "rust").glob(f"{pattern}/Cargo.toml"))
            self.assertTrue(manifests, pattern)
            for path in manifests:
                with self.subTest(member=str(path.relative_to(ROOT))):
                    package = tomllib.loads(path.read_text())["package"]
                    actual = package.get("edition")
                    if actual == {"workspace": True}:
                        actual = edition
                    self.assertEqual(actual, "2024")
                    self.assertEqual(package.get("rust-version"), {"workspace": True})
        observed = set()
        for path in sorted((ROOT / ".github/workflows").iterdir()):
            if path.suffix not in (".yaml", ".yml"):
                continue
            with self.subTest(workflow=path.name):
                installs, commands = workflow_pins(path.read_text())
                self.assertEqual(installs, [pin] * len(installs))
                self.assertEqual(commands, [pin] * len(commands))
                if installs and commands:
                    observed.add(path.name)
        self.assertTrue(REQUIRED <= observed, REQUIRED - observed)
        parity = (ROOT / ".github/workflows/parity-lab.yml").read_text()
        self.assertIn(f"rustc +{pin} --edition 2024", parity)

    def test_missing_and_floating_command_pins_are_visible(self):
        self.assertEqual(workflow_pins(
            "      run: rustup toolchain install 1.100.1 --profile minimal\n"
            "          cargo +1.100.1 test --locked\n"
            "          rustc +1.100.1 --edition 2024 probe.rs\n"
        ), (["1.100.1"], ["1.100.1", "1.100.1"]))
        self.assertEqual(workflow_pins(
            "          # cargo +1.100.1 test\n"
            "          rustup toolchain install stable\n"
            "          cargo test --locked\n"
            "          rustc +1.99.0 probe.rs\n"
        ), (["stable"], [None, "1.99.0"]))


if __name__ == "__main__":
    unittest.main()
