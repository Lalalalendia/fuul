"""Verify isolated chapter reads, the GUI source copy, and optimistic conflict rejection."""
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

from full_cycle_app.storage.store import ProjectStore
import project_control_probe as controls

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
mode = sys.argv[3]
assert root.name.startswith("fuul-native-") and mode in {"read", "before", "after"}
db = root / "projects.sqlite3"
evidence = root / "chapter-edit-evidence.json"
COPY = "手动修订 — сохранённая копия"


def digest():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (db, db.with_name(db.name+"-wal")) if p.is_file() and p.stat().st_size}


def read(account, project, kind, *ids, success=True):
    before = digest()
    result = subprocess.run([str(bridge), "--card-chapter", str(db), str(account),
                             str(project), kind, *map(str, ids)], capture_output=True,
                            encoding="utf-8", timeout=30)
    assert digest() == before
    if not success:
        assert result.returncode != 0 and not result.stdout, result
        return None
    assert result.returncode == 0, result
    return json.loads(result.stdout)


def rows(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM source_chapters ORDER BY id")]


def command_test(write, requests):
    cmd = [str(bridge), str(db)] + (["--fixture-write"] if write else [])
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8")
    def send(op, **fields):
        proc.stdin.write(json.dumps({"op":op,"epoch":1,"today":date.today().isoformat(),**fields},
                                    ensure_ascii=False)+"\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())
    try:
        assert send("accounts")["value"]["fixture_writable"] is write
        response = send("choose", account=account)
        deadline = time.monotonic()+15
        while response["busy"]:
            assert time.monotonic()<deadline
            time.sleep(.025)
            response = send("poll")
        for request in requests:
            payload = dict(request)
            response = send(payload.pop("op", "source_edit"), **payload)
            assert not response["ok"] or not response["value"]["saved"], response
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert proc.returncode == 0


store = ProjectStore(db)
try:
    p = store.get_project_by_rulate_id(900001)
    q = store.get_project_by_rulate_id(900004)
    pid, account = int(p["id"]), int(p["account_id"])
    foreign, foreign_account = int(q["id"]), int(q["account_id"])
    source = int(store.list_sources(pid)[0]["id"])
    other_source = int(store.list_sources(foreign)[0]["id"])
    data = read(account,pid,"source",source,2)
    original = store.get_source_chapter(source,2)
    assert data["kind"]=="source" and data["account_id"]==account and data["project_id"]==pid
    assert all(original[k]==v for k,v in data["chapter"].items())
    assert len(data["revision"])==64
    rulate = read(account,pid,"rulate",9000011)
    expected = store.get_rulate_chapter_local_text(pid,9000011)
    assert all(expected[k]==v for k,v in rulate["chapter"].items())
    read(foreign_account,pid,"source",source,2,success=False)
    read(account,pid,"source",other_source,1,success=False)
    read(account,pid,"source",source,9999,success=False)
    read(account,pid,"rulate",9000012,success=False)
    read(foreign_account,pid,"rulate",9000011,success=False)
finally:
    store.close()

request = {"account":account,"id":pid,"source":source,"chapter":2,
           "revision":data["revision"],"text":"unexpected edit"}
if mode in {"read","before"}:
    before = rows(db)
    project_before = controls.snapshot(db)
    command_test(False,[request] + controls.rejected(account,pid,source,foreign_account,other_source,read_only=True))
    assert rows(db)==before and controls.snapshot(db)==project_before
    if mode=="before":
        evidence.write_text(json.dumps({"revision":data["revision"],"rows":before,
                                        "project_controls":project_before},ensure_ascii=False),encoding="utf-8")
else:
    expected = json.loads(evidence.read_text(encoding="utf-8"))
    before = expected["rows"]
    backups = list((root/"db_backups").glob("db_m08_*.zip"))
    assert len(backups)==1
    with tempfile.TemporaryDirectory(prefix="fuul-chapter-backup-") as directory:
        path = Path(directory)/"projects.sqlite3"
        with zipfile.ZipFile(backups[0]) as archive:
            path.write_bytes(archive.read("files/projects.sqlite3"))
        assert rows(path)==before
        controls.compare(db,path,expected["project_controls"],pid,source)
    after = rows(db)
    target = next(r for r in after if r["project_source_id"]==source and r["chapter_index"]==2)
    old = next(r for r in before if r["id"]==target["id"])
    assert target["source_text"]==old["source_text"] and target["translated_text"]==old["translated_text"]
    assert target["edited_source_text"]==COPY and target["edited_text_len"]==len(COPY)
    assert target["translation_status"]=="stale" and target["edited_at"]
    for field in ("edited_source_text","edited_text_len","edited_at","translation_status","updated_at"):
        old[field]=target[field]
    assert before==after, "unexpected source chapter mutations"
    stale = dict(request, revision=expected["revision"])
    assert stale["revision"]!=request["revision"]
    project_after = controls.snapshot(db)
    command_test(True,[stale,dict(request,source=other_source,chapter=1),
                       dict(request,account=foreign_account),dict(request,text="   ")]
                 + controls.rejected(account,pid,source,foreign_account,other_source))
    assert rows(db)==after and controls.snapshot(db)==project_after, "rejected requests changed data"
    print("FUUL_CHAPTER_EDIT actual GUI copy + unchanged original/translation + verified backup + stale and scope rejection PASS")
print("FUUL_CHAPTER_READ original scoped snapshots and read-only gate PASS")
