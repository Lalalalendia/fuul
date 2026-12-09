"""Original EPUB identity and single/batch initial-dedup comparison."""
import argparse
import hashlib
import io
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from run_queue_snapshot import CORE, load_methods

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    env = dict(hashlib=hashlib, os=os, io=io, Path=Path)
    glossary = load_methods(CORE / "queue/glossary.py", "GlossaryOperations",
                            {"_get_epub_signature"}, env)()
    tasks = load_methods(CORE / "queue/tasks.py", "TasksOperations",
                         {"_normalize_payload", "_deduplicate_initial_translation_payloads"}, env)()
    cases = [
        [],
        [["epub", "book", "a"], ["epub", "book", "a"]],
        [["epub", "book", "a"], ["epub_batch", "book", ["a", "b", "b", "c"], {"tag": 1}],
         ["epub", "book", "c"], ["epub", "other", "c"]],
        [["epub_batch", "a\\book", ["x\\y", "z"]], ["epub", "a/book", "x/y"],
         ["epub_batch", "a/book", ["z"]], ["epub_chunk", "a/book", "z", 1, 2]],
        [None, [], ["glossary_batch_task", "book", ["a"], {"phase": "discovery"}],
         ["chapter_context_task", "book", ["a"]], ["epub", "book", "a"]],
    ]
    total = 0
    for size in (0, 1, 8191, 8192, 8193, 16384, 16385, 100000):
        epub = args.out / f"book-{size}.epub"
        epub.write_bytes(bytes((i % 251 for i in range(size))))
        signature = glossary._get_epub_signature(str(epub))
        for index, payloads in enumerate(cases):
            expected, dropped = tasks._deduplicate_initial_translation_payloads(payloads)
            expected = json.loads(json.dumps(expected))
            output = args.out / f"queue-{size}-{index}.sqlite3"
            history = {"errors": {"VALIDATION": 2, "API_ERROR": 1}}
            request = dict(epub=str(epub), output=str(output), tasks=payloads, history=history)
            run = subprocess.run([str(args.candidate.resolve())], input=json.dumps(request),
                                 text=True, encoding="utf-8", capture_output=True, check=True)
            actual = json.loads(run.stdout)
            assert actual["signature"] == signature, (size, actual, signature)
            assert actual["inserted"] == len(expected)
            assert actual["dropped_chapters"] == dropped
            with sqlite3.connect(output) as conn:
                rows = conn.execute("SELECT payload FROM tasks ORDER BY sequence").fetchall()
                assert [json.loads(row[0]) for row in rows] == expected
                count = conn.execute("SELECT COUNT(*) FROM task_errors").fetchone()[0]
                assert count == len(expected) * 3
                saved = conn.execute("SELECT value FROM meta_info WHERE key='epub_sig'").fetchone()[0]
                assert saved == signature
            total += 1
    summary = {"total": total, "passed": total, "failed": 0}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("QUEUE_PLANNING", json.dumps(summary), flush=True)

if __name__ == "__main__":
    main()
