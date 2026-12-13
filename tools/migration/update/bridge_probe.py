"""Independent process-level acceptance of the actual desktop bridge."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[3]


def run(bridge, frames, ok=True):
    result = subprocess.run([str(bridge), "--stdio"], input=frames,
                            capture_output=True, timeout=20)
    assert (result.returncode == 0) == ok, (result.returncode, result.stderr)
    return [json.loads(line) for line in result.stdout.splitlines()]


def frame(id_, op):
    return json.dumps({"protocol": 1, "id": id_, "op": op}).encode() + b"\n"


def main():
    suffix = ".exe" if os.name == "nt" else ""
    bridge = ROOT / f"rust/target/debug/fuul_update_bridge{suffix}"
    replies = run(bridge, b"".join(frame(i, op) for i, op in enumerate(
        ["status", "check", "status", "download", "cancel", "check", "close"], 1)))
    assert [r["id"] for r in replies] == list(range(1, 8))
    assert all(r["protocol"] == 1 and not r["install_supported"] and
               not r["channel_ready"] for r in replies)
    assert [r["ok"] for r in replies] == [True, False, True, False, False, False, True]
    assert replies[0]["status"]["state"] == "idle"
    assert replies[1]["status"]["state"] == "failed"
    assert "HOLD" in replies[1]["error"]
    assert replies[-1]["closed"] is True
    assert len(run(bridge, frame(1, "status"))) == 1  # EOF, no orphan runtime
    for bad in [
        frame(1, "apply"), frame(1, "claim_package"),
        b'{"protocol":1,"id":1,"op":"check","key":"untrusted"}\n',
        b'{"protocol":1,"id":1,"op":"check","version":"0.0.0"}\n',
        b'x' * 4097 + b'\n', frame(1, "status").rstrip(),
    ]:
        assert not run(bridge, bad, ok=False)
    assert len(run(bridge, frame(1, "status") + frame(1, "status"), ok=False)) == 1
    print("PASS actual updater bridge: HOLD, retry, EOF and protocol refusal")


if __name__ == "__main__":
    main()
