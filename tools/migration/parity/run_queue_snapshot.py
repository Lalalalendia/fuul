"""Original queue schema + snapshot recovery and owned-transition comparison."""
import argparse
import ast
import contextlib
import hashlib
import json
import sqlite3
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
CORE = ROOT / "src/full_cycle_app/translation/gemini/core"

def load_methods(path, cls, names, env):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    original = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    original.bases = []
    original.body = [n for n in original.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=[original], type_ignores=[]), str(path), "exec"), env)
    return env[cls]

def load_original():
    env = dict(sqlite3=sqlite3, json=json, uuid=uuid, time=SimpleNamespace(time=lambda: 101.0))
    path = CORE / "queue/helpers.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"_payload_json_default", "_encode_payload", "_decode_payload", "_task_type_from_payload",
             "_translation_debt_source_chars", "_glossary_task_phase"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), env)
    schema = load_methods(CORE / "task_manager.py", "ChapterQueueManager", {"_create_schema"}, env)
    tasks = load_methods(CORE / "queue/tasks.py", "TasksOperations",
                         {"_transition_task_in_conn", "get_next_task", "task_requeued_for_retry",
                          "task_done_with_content"}, env)
    status = load_methods(CORE / "queue/status.py", "StatusOperations",
                          {"record_failure", "get_failure_history"}, env)
    snapshots = load_methods(CORE / "queue/snapshots.py", "SnapshotsOperations",
                             {"_validate_snapshot_connection"}, env)
    class Oracle(schema, tasks, status, snapshots):
        def __init__(self, conn, signature):
            self.conn = conn
            self.signature = signature
        @contextlib.contextmanager
        def _get_write_conn(self):
            with self.conn:
                yield self.conn
        def _get_read_only_conn(self):
            return contextlib.nullcontext(self.conn)
        def _log(self, *args):
            pass
        def _safe_request_ui_update(self):
            pass
        def _get_task_display_name(self, *args):
            return "synthetic"
        def note_primary_translation_progress(self, *args):
            pass
        def _get_epub_signature(self, *args):
            return self.signature
    return Oracle

def projection(conn):
    tasks = [tuple(row) for row in conn.execute(
        "SELECT task_id,status,worker_id,priority,sequence,estimated_request_cost,task_type,payload FROM tasks ORDER BY task_id")]
    tasks = [list(row[:-1]) + [json.loads(row[-1])] for row in tasks]
    def rows(sql):
        return [list(row) for row in conn.execute(sql)]
    return dict(tasks=tasks, errors=rows("SELECT task_id,error_type,timestamp FROM task_errors ORDER BY error_id"),
                chunks=rows("SELECT task_id,translated_content,provider_id FROM chunk_results ORDER BY task_id"),
                debts=rows("SELECT debt_id,status,worker_id,updated_at,payload_json FROM translation_debts ORDER BY debt_id"),
                glossary=rows("SELECT task_id,original,rus,note FROM glossary_results ORDER BY id"))

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    source = args.out / "python.sqlite3"
    target = args.out / "rust.sqlite3"
    epub = args.out / "book.epub"
    epub.write_bytes(b"synthetic book")
    # Same bounded MD5 identity as original GlossaryOperations for this small fixture.
    signature = hashlib.md5(str(epub.stat().st_size).encode() + epub.read_bytes()).hexdigest()
    Oracle = load_original()
    ids = [str(uuid.UUID(int=i + 1)) for i in range(4)]
    replacement = ["epub", str(epub), "two", {"recovery_checkpoint": {"mode": "coverage_v2"}}]
    with contextlib.closing(sqlite3.connect(source)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        oracle = Oracle(conn, signature)
        oracle._create_schema(conn)
        with conn:
            conn.execute("CREATE TABLE meta_info(key TEXT PRIMARY KEY,value TEXT)")
            conn.executemany("INSERT INTO meta_info VALUES (?,?)",
                             [("epub_sig", signature), ("epub_path", str(epub))])
            for i, state in enumerate(("completed", "in_progress", "pending", "failed")):
                conn.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                             (ids[i], json.dumps(["epub", str(epub), str(i)]), state,
                              "old-worker" if state != "pending" else None, i, 0, i+1, "epub"))
            conn.execute("INSERT INTO chunk_results VALUES (?,?,?)", (ids[0], "saved", "gemini"))
            conn.execute("INSERT INTO glossary_results(task_id,timestamp,original,rus,note) VALUES (?,?,?,?,?)",
                         (ids[0], 1.0, "source", "translation", "note"))
            conn.execute("INSERT INTO translation_debts(debt_id,parent_task_id,debt_kind,job_id,chapter_path,payload_json,status,worker_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         ("debt", ids[1], "repair", "job", "two", "{}", "in_progress", "old-worker", 1.0, 1.0))
        oracle._validate_snapshot_connection(conn, str(epub))
        with contextlib.closing(sqlite3.connect(":memory:")) as mem:
            conn.backup(mem)
            mem.row_factory = sqlite3.Row
            mem.execute("PRAGMA foreign_keys=ON")
            # Exact startup rescue SQL from original load_queue_snapshot.
            with mem:
                mem.execute("UPDATE tasks SET status = 'pending', worker_id = NULL, priority = CASE WHEN priority < 1 THEN 1 ELSE priority END WHERE status = 'in_progress'")
                mem.execute("UPDATE translation_debts SET status = 'pending', worker_id = NULL, updated_at = ? WHERE status = 'in_progress'", (100.0,))
            oracle = Oracle(mem, signature)
            task_id, payload, cost = oracle.get_next_task("new-worker", include_request_cost=True)
            oracle.record_failure((task_id, payload), "VALIDATION")
            changed = oracle.task_requeued_for_retry("new-worker", (task_id, replacement))
            next_id, next_payload = oracle.get_next_task("new-worker")
            stale = oracle.task_done_with_content("old-worker", (next_id, next_payload), "wrong", "gemini")
            done = oracle.task_done_with_content("new-worker", (next_id, next_payload), "translated", "gemini")
            expected = dict(claimed=str(task_id), cost=cost, changed=changed, retry=str(next_id),
                            stale=stale, done=done, history=oracle.get_failure_history((task_id, payload)))
            expected_db = projection(mem)
    request = dict(input=str(source), output=str(target), epub=str(epub), signature=signature, replacement=replacement)
    completed = subprocess.run([str(args.candidate.resolve())], input=json.dumps(request),
                               text=True, encoding="utf-8", capture_output=True, check=True)
    actual = json.loads(completed.stdout)
    assert actual == expected, (actual, expected)
    with contextlib.closing(sqlite3.connect(target)) as conn:
        Oracle(conn, signature)._validate_snapshot_connection(conn, str(epub))
        assert projection(conn) == expected_db
    summary = {"scenario": "python_snapshot_to_rust_to_python", "passed": True,
               "claim": True, "retry_history": True, "stale_owner": True, "recovery": True,
               "glossary_and_debt_preserved": True}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("QUEUE_SNAPSHOT", json.dumps(summary), flush=True)

if __name__ == "__main__":
    main()
