"""Qt glossary edits, Python mirror oracle and both interrupted commit endpoints."""
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import zipfile

from full_cycle_app.storage.store import ProjectStore

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
mode = sys.argv[3]
assert root.name.startswith("fuul-native-") and mode in {"before", "after"}
db = root / "projects.sqlite3"
journal = root / ".fuul_glossary_txn.json"
evidence = root / "glossary-edit-evidence.json"
with closing(sqlite3.connect(db)) as conn:
    pid, account = conn.execute("SELECT id,account_id FROM projects WHERE rulate_book_id=900001").fetchone()
    foreign = conn.execute("SELECT account_id FROM projects WHERE rulate_book_id=900004").fetchone()[0]
folder = root / "gemini" / "projects" / f"project_{pid}"
glossary = folder / "project_glossary.json"
generation = folder / "glossary_generation_map.json"


def signature(rows):
    result = {}
    for row in rows:
        result.setdefault(row["original"].strip(), [row["rus"], row["note"]])
    return result


def sql(path=db):
    with closing(sqlite3.connect(path)) as conn:
        return {original: [rus, note] for original, rus, note in conn.execute(
            "SELECT original,rus,note FROM project_glossary WHERE project_id=?", (pid,))}


def replace(rows, path=db):
    store = ProjectStore(path)
    try:
        store.replace_project_glossary(pid, rows)
    finally:
        store.close()


def view():
    result = subprocess.run([str(bridge), "--card-read", str(db), str(account), str(pid)],
                            capture_output=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result
    return json.loads(result.stdout)["glossary"]


def commands(write, requests=(), success=True):
    command = [str(bridge), str(db)] + (["--fixture-write"] if write else [])
    if not success:
        result = subprocess.run(command, input="", capture_output=True, encoding="utf-8", timeout=60)
        assert result.returncode != 0 and not result.stdout
        return
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def send(op, **fields):
        proc.stdin.write(json.dumps({"op": op, "epoch": 1, "today": date.today().isoformat(), **fields},
                                    ensure_ascii=False) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    try:
        assert send("accounts")["value"]["fixture_writable"] is write
        response = send("choose", account=account)
        deadline = time.monotonic() + 15
        while response["busy"]:
            assert time.monotonic() < deadline
            time.sleep(.025)
            response = send("poll")
        for request in requests:
            response = send("glossary_edit", **request)
            assert not response["ok"] or not response["value"]["saved"], response
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert proc.returncode == 0


def unchanged():
    with closing(sqlite3.connect(db)) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("source_chapters", "project_glossary_chapters", "projects", "rulate_chapters")
        }


def start_journal(target, endpoint):
    before = glossary.read_bytes()
    target_json = json.dumps(target, ensure_ascii=False, indent=2)
    intent = {"version": 1, "account": account, "project": pid,
              "before_sql": sql(), "before_file": hashlib.sha256(before).hexdigest(),
              "target_json": target_json}
    journal.write_text(json.dumps(intent, ensure_ascii=False), encoding="utf-8")
    if endpoint == "sql":
        replace(target)
    elif endpoint == "file":
        glossary.write_bytes(target_json.encode())
    else:
        raise AssertionError(endpoint)
    assert view()["edit_revision"] is None
    commands(True)
    assert not journal.exists()
    assert glossary.read_bytes() == target_json.encode()
    assert sql() == signature(target)
    assert len(view()["edit_revision"]) == 64


def request(revision):
    return {"account": account, "id": pid, "source": 0, "revision": revision,
            "changes": [{"index": 0, "row": {"original": "词000", "rus": "Wrong", "note": ""}}]}


if mode == "before":
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"original": f"词{i:03}", "rus": f"Перевод {i:03}", "note": "",
             "timestamp": 1000+i} for i in range(105)]
    glossary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    replace(rows)
    generation.write_text('["chapter_0002.xhtml"]', encoding="utf-8")
    snapshot = view()
    assert snapshot["origin"] == "json" and len(snapshot["edit_revision"]) == 64
    before = sql(), glossary.read_bytes()
    commands(False, [request(snapshot["edit_revision"])])
    assert (sql(), glossary.read_bytes()) == before
    evidence.write_text(json.dumps({"revision": snapshot["edit_revision"], "rows": rows,
                                    "unrelated": unchanged()}, ensure_ascii=False), encoding="utf-8")
else:
    initial = json.loads(evidence.read_text(encoding="utf-8"))
    rows = initial["rows"]
    backups = list((root / "db_backups").glob("db_m08_*.zip"))
    assert len(backups) == 1
    oracle = root / "glossary-oracle.sqlite3"
    with zipfile.ZipFile(backups[0]) as archive:
        oracle.write_bytes(archive.read("files/projects.sqlite3"))
    assert sql(oracle) == signature(rows)
    expected = [dict(row) for row in rows if row["original"] != "词103"]
    expected[-1]["rus"] = "Исправленный термин"
    actual = json.loads(glossary.read_bytes())
    assert len(actual) == 105 and actual[-1]["timestamp"] > 0
    expected.append({"original": "新词", "rus": "Новый термин", "note": "Контекст",
                     "timestamp": actual[-1]["timestamp"]})
    assert actual == expected
    replace(expected, oracle)
    assert sql() == sql(oracle)
    assert not journal.exists()
    assert generation.read_text(encoding="utf-8") == '["chapter_0002.xhtml"]'
    assert json.loads(json.dumps(unchanged())) == initial["unrelated"]
    latest = view()["edit_revision"]
    assert latest != initial["revision"]
    wrong = request(latest)
    before = sql(), glossary.read_bytes()
    commands(True, [request(initial["revision"]), dict(wrong, account=foreign),
                    dict(wrong, changes=[{"index": 9999, "row": None}]),
                    dict(wrong, changes=[{"index": 0, "row": None}, {"index": 0, "row": None}])])
    assert (sql(), glossary.read_bytes()) == before and not journal.exists()

    first = [dict(row) for row in actual]
    first[0]["note"] = "SQL committed first"
    start_journal(first, "sql")
    second = [dict(row) for row in first]
    second[-1]["note"] = "JSON committed first"
    start_journal(second, "file")

    # An unrelated third state must not be overwritten by automatic recovery.
    third = [dict(row) for row in second]
    third[0]["note"] = "Independent change"
    intent = {"version": 1, "account": account, "project": pid,
              "before_sql": sql(), "before_file": hashlib.sha256(glossary.read_bytes()).hexdigest(),
              "target_json": json.dumps(first, ensure_ascii=False, indent=2)}
    journal.write_text(json.dumps(intent), encoding="utf-8")
    glossary.write_text(json.dumps(third, ensure_ascii=False), encoding="utf-8")
    before = sql(), glossary.read_bytes()
    commands(True, success=False)
    assert (sql(), glossary.read_bytes()) == before and journal.exists()
    assert json.loads(json.dumps(unchanged())) == initial["unrelated"]
    print("FUUL_GLOSSARY_EDITOR Qt paged patch + Python SQL parity + history/map preservation + stale rejection + both recovery endpoints + third-state refusal PASS")
