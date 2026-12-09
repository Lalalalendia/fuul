"""Original Python DebtOperations vs Rust over the same isolated stateful scenario."""
import argparse
import ast
import contextlib
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from run_queue_snapshot import CORE, load_methods, load_original

def load_debt():
    packing = CORE / "request_packing.py"
    tree = ast.parse(packing.read_text(encoding="utf-8"))
    names = {"debt_scope_hash", "_expand_payload_for_context_echo",
             "expand_alignment_payload_for_context_echo", "expand_missing_payload_for_context_echo",
             "repair_error_candidate_fingerprint", "repair_error_reason", "repair_error_code"}
    nodes = [n for n in tree.body if
             (isinstance(n, ast.FunctionDef) and n.name in names) or
             (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and
              t.id == "_REPAIR_CANDIDATE_FP_RE" for t in n.targets))]
    module = types.ModuleType("debt_oracle.core.request_packing")
    module.__dict__.update(hashlib=hashlib, json=json, re=re)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(packing), "exec"), module.__dict__)
    sys.modules[module.__name__] = module
    env = dict(__package__="debt_oracle.core.queue", json=json, uuid=uuid,
               time=SimpleNamespace(time=lambda: 100.0))
    path = CORE / "queue/helpers.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and
               n.name in {"_payload_with_recovery_checkpoint", "_translation_debt_source_chars"}]
    exec(compile(ast.Module(body=helpers, type_ignores=[]), str(path), "exec"), env)
    debt = load_methods(CORE / "queue/debt.py", "DebtOperations",
                        {"defer_task_for_translation_debt", "claim_translation_debt_pack",
                         "release_translation_debt_pack", "complete_translation_debt_pack",
                         "get_translation_debt_results"}, env)
    class Oracle(debt, load_original()):
        @contextlib.contextmanager
        def _get_write_conn(self, **kw):
            with self.conn:
                yield self.conn
    return Oracle, env, module

def stable(value):
    # JSON serialization layout is not a data contract.
    if isinstance(value, list):
        return [stable(v) for v in value]
    if isinstance(value, dict):
        return {k: (json.loads(v) if k in {"payload_json", "result_json"} and isinstance(v, str)
                    else stable(v)) for k, v in value.items()}
    return value

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    Oracle, env, packing = load_debt()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    oracle = Oracle(conn, "")
    oracle._create_schema(conn)
    operations, expected = [], []
    def run(op, result):
        operations.append(op)
        expected.append(stable(result))
        return result
    def add(parent, seq):
        payload = ["epub", "book", parent]
        with conn:
            conn.execute("INSERT INTO tasks(task_id,payload,status,sequence,task_type) VALUES (?,?,'pending',?,'epub')",
                         (parent, json.dumps(payload), seq))
        run(dict(op="add", parent=parent, payload=payload, sequence=seq), True)
    def claim(worker):
        result = oracle.get_next_task(worker)
        return run(dict(op="claim", worker=worker),
                   None if result is None else dict(id=str(result[0]), payload=result[1]))
    def defer(parent, worker, debts, now):
        env["time"].time = lambda: now
        payload = json.loads(conn.execute("SELECT payload FROM tasks WHERE task_id=?", (parent,)).fetchone()[0])
        checkpoint = {"mode": "coverage_v2", "segments": [{"text": "已翻译"}]}
        result = oracle.defer_task_for_translation_debt(worker, (uuid.UUID(parent), payload), checkpoint, debts)
        return run(dict(op="defer", parent=parent, worker=worker, checkpoint=checkpoint, debts=debts, now=now), result)
    def pack(worker, now, jobs=24, chars=12000):
        env["time"].time = lambda: now
        return run(dict(op="pack", worker=worker, now=now, jobs=jobs, chars=chars),
                   oracle.claim_translation_debt_pack(worker, jobs, chars))
    def release(worker, ids, error, now):
        env["time"].time = lambda: now
        return run(dict(op="release", worker=worker, ids=ids, error=error, now=now),
                   oracle.release_translation_debt_pack(worker, ids, error))
    def complete(worker, accepted, errors, now):
        env["time"].time = lambda: now
        return run(dict(op="complete", worker=worker, accepted=accepted, errors=errors, now=now),
                   oracle.complete_translation_debt_pack(worker, accepted, errors))
    def results(parent):
        return run(dict(op="results", parent=parent), oracle.get_translation_debt_results(parent))
    def debt(id, kind, expansion=False):
        data = {"debt_id": id, "debt_kind": kind, "job_id": id, "chapter_path": "章",
                "payload": {"atom_ids": [id], "source_texts": ["原文"], "current_translation": "текст"}}
        if expansion:
            data["payload"][kind + "_expansion"] = {"left": {"atom_ids": ["left"],
                    "source_texts": ["左"], "target_translation": "слева"},
                    "outer_right_source_context": "右"}
        return data
    a, b = [str(uuid.UUID(int=i)) for i in (1, 2)]
    add(a, 0); add(b, 1)
    claim("worker")
    defer(a, "worker", [debt("a1", "alignment"), debt("a2", "alignment")], 1)
    claim("worker")
    defer(b, "worker", [debt("b1", "missing", True)], 2)
    first = pack("repair", 3, 1, 1)
    assert first[0]["debt_id"] == "b1"
    release("stale", ["b1"], "NETWORK ERROR", 4)
    release("repair", ["b1"], "HTTP 503", 5)
    pack("repair", 6)
    complete("repair", {}, {"b1": "CONTEXT_ECHO: wrong"}, 7)
    expanded = pack("repair", 8)
    assert expanded[0]["payload"]["scope_version"] == 2
    complete("repair", {}, {"b1": "CONTEXT_ECHO: wrong"}, 9)
    results(b)
    claim("worker")
    pack("repair", 10, 1)
    pack("other", 11)
    error = "ALIGNMENT_REJECTED: same [candidate_fp:" + "a"*24 + "]"
    complete("repair", {}, {"a1": error}, 12)
    pack("repair", 13, 1)
    complete("repair", {}, {"a1": error}, 14)
    last = pack("repair", 15)
    assert last[0]["debt_id"] == "a2"
    accepted = {"a2": {"scope_hash": last[0]["payload"]["scope_hash"], "text": "исправлено"}}
    complete("stale", accepted, {}, 16)
    complete("repair", accepted, {}, 17)
    results(a)
    claim("worker")
    completed = subprocess.run([str(args.candidate.resolve())],
                               input="".join(json.dumps(op, ensure_ascii=False)+"\n" for op in operations),
                               text=True, encoding="utf-8", capture_output=True, check=True)
    actual = [stable(json.loads(line)) for line in completed.stdout.splitlines()]
    assert len(actual) == len(expected)
    failures = [{"index": i, "op": operations[i], "expected": want, "actual": got}
                for i, (want, got) in enumerate(zip(expected, actual)) if want != got]
    summary = {"total": len(expected), "passed": len(expected)-len(failures), "failed": len(failures)}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (args.out / "failures.json").write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DEBT_QUEUE", json.dumps(summary), flush=True)
    if failures:
        print(json.dumps(failures[:3], ensure_ascii=True))
        raise SystemExit(1)
    conn.close()

if __name__ == "__main__":
    main()
