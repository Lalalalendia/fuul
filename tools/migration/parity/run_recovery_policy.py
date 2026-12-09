"""Original RecoveryOperations state machine comparison, no external calls."""
import argparse
import ast
import json
import math
import subprocess
import threading
from pathlib import Path
from run_queue_snapshot import CORE, load_methods

def load_oracle():
    cls = load_methods(CORE / "queue/recovery.py", "RecoveryOperations",
        {"reset_deferred_recovery_policy", "_primary_translation_units",
         "note_primary_translation_progress", "recovery_policy_decision",
         "note_recovery_pack_started"}, {"math": math})
    class Oracle(cls):
        def __init__(self):
            self._recovery_policy_lock = threading.RLock()
            self.session_id = "synthetic"
            self.active = True
        def _notify_work_change(self):
            pass
        def has_active_primary_translation_tasks(self):
            return self.active
    return Oracle()

def cases():
    for config in ({}, {"enabled": True}, {"enabled": True, "high_water": 4,
                    "low_water": 8, "max_packs": 2, "rpd_ratio": 0.5},
                   {"enabled": True, "translation_interval": 0, "max_age_seconds": 0,
                    "high_water": 10, "rpd_ratio": 0}):
        for remaining in (None, 0, 1, 20, 1000):
            yield {"op": "reset", "config": config}
            for payload in (["epub", "book", "a"], ["epub", "book", "b", {"recovery_checkpoint": {}}],
                            ["epub_chunk", "book", "a"], ["epub_batch", "book", ["a", "b"]]):
                yield {"op": "progress", "payload": payload}
            yield {"op": "progress", "units": 72}
            def decide(worker, pending, active=True, age=10):
                return {"op": "decide", "worker": worker, "view": {
                    "primary_active": active, "summary": {"pending_count": pending,
                    "oldest_pending_created_at": 100.0}}, "remaining": remaining, "now": 100.0 + age}
            yield decide("a", 0)
            yield decide("a", 3)
            yield decide("a", 240)
            yield decide("b", 239)
            for _ in range(13):
                yield {"op": "start", "worker": "a", "mode": "safety"}
            yield decide("b", 100)
            yield decide("a", 60)
            yield decide("a", 1, age=1800)
            yield decide("a", 1, False)
            yield decide("b", 1, False)
            yield decide("b", 0, False)

def normalize(value):
    # Localized announcement text is diagnostic; compare presence separately.
    if isinstance(value, dict) and "announcement" in value:
        value = dict(value)
        value["announcement"] = bool(value["announcement"])
    return value

def execute(oracle, op):
    action = op["op"]
    if action == "reset":
        return oracle.reset_deferred_recovery_policy(op["config"])
    if action == "progress":
        return oracle.note_primary_translation_progress(op.get("payload"), units=op.get("units"))
    if action == "start":
        return oracle.note_recovery_pack_started(op["worker"], op["mode"])
    oracle.active = op["view"]["primary_active"]
    return oracle.recovery_policy_decision(op["worker"], op["view"]["summary"],
        remaining_requests=op["remaining"], now=op["now"])

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    ops = list(cases())
    oracle = load_oracle()
    expected = [normalize(execute(oracle, op)) for op in ops]
    result = subprocess.run([str(args.candidate.resolve())],
        input="".join(json.dumps(op)+"\n" for op in ops),
        text=True, encoding="utf-8", capture_output=True, check=True)
    actual = [normalize(json.loads(line)) for line in result.stdout.splitlines()]
    assert len(actual) == len(expected)
    failures = [{"index":i,"op":ops[i],"expected":want,"actual":got}
        for i,(want,got) in enumerate(zip(expected,actual)) if want != got]
    summary = {"total":len(ops),"passed":len(ops)-len(failures),"failed":len(failures)}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (args.out / "failures.json").write_text(json.dumps(failures, indent=2), encoding="utf-8")
    print("RECOVERY_POLICY", json.dumps(summary), flush=True)
    if failures:
        print(json.dumps(failures[:3]))
        raise SystemExit(1)

if __name__ == "__main__":
    main()
