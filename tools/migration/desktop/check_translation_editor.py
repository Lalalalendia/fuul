"""Verify original translation-save semantics against the real native GUI result."""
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

from bs4 import BeautifulSoup
from full_cycle_app.storage.store import ProjectStore

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
mode = sys.argv[3]
assert root.name.startswith("fuul-native-") and mode in {"before", "after"}
db = root / "projects.sqlite3"
evidence = root / "translation-editor-evidence.json"
HTML = "<h2>Глава 2</h2><p>Исправленный перевод.</p><p><b>Сохранённый формат.</b></p>"
TEXT = BeautifulSoup(HTML, "html.parser").get_text(separator="\n", strip=True)


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (db, db.with_name(db.name+"-wal")) if p.is_file() and p.stat().st_size}


def read(account, project, source, chapter, success=True):
    before = hashes()
    result = subprocess.run([str(bridge), "--card-chapter", str(db), str(account),
                             str(project), "translation", str(source), str(chapter)],
                            capture_output=True, encoding="utf-8", timeout=30)
    assert hashes() == before
    if not success:
        assert result.returncode != 0 and not result.stdout, result
        return None
    assert result.returncode == 0, result
    value = json.loads(result.stdout)
    assert value["kind"] == "translation" and value["account_id"] == account
    assert value["project_id"] == project and len(value["revision"]) == 64
    assert value["chapter"]["project_source_id"] == source and value["chapter"]["chapter_index"] == chapter
    assert not {"source_text", "normalized_source_text", "edited_source_text"} & value["chapter"].keys()
    return value


def rows(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM source_chapters ORDER BY id")]


def command_test(write, requests):
    cmd = [str(bridge), str(db)] + (["--fixture-write"] if write else [])
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
            response = send("translation_edit", **request)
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
    data = read(account, pid, source, 2)
    original = store.get_source_chapter(source, 2)
    assert all(original[k] == v for k, v in data["chapter"].items())
    read(account, pid, source, 5)
    read(foreign_account, pid, source, 2, success=False)
    read(account, pid, other_source, 1, success=False)
    read(account, pid, source, 9999, success=False)
finally:
    store.close()

request = {"account": account, "id": pid, "source": source, "chapter": 2,
           "revision": data["revision"], "text": HTML}
if mode == "before":
    before = rows(db)
    command_test(False, [request])
    assert rows(db) == before
    evidence.write_text(json.dumps({"revision": data["revision"], "rows": before},
                                    ensure_ascii=False), encoding="utf-8")
else:
    initial = json.loads(evidence.read_text(encoding="utf-8"))
    before = initial["rows"]
    backups = list((root / "db_backups").glob("db_m08_*.zip"))
    assert len(backups) == 1
    with tempfile.TemporaryDirectory(prefix="fuul-translation-oracle-") as directory:
        path = Path(directory) / "projects.sqlite3"
        with zipfile.ZipFile(backups[0]) as archive:
            path.write_bytes(archive.read("files/projects.sqlite3"))
        assert rows(path) == before
        oracle = ProjectStore(path)
        try:
            oracle.save_chapter_translation_edit(project_source_id=source, chapter_index=2,
                                                 translated_html=HTML, translated_text=TEXT)
        finally:
            oracle.close()
        expected = rows(path)
    actual = rows(db)
    target = next(r for r in actual if r["project_source_id"] == source and r["chapter_index"] == 2)
    expected_target = next(r for r in expected if r["id"] == target["id"])
    assert target["translation_status"] == "edited"
    assert target["translation_edited_at"] and target["translation_revision_id"] == 0
    assert target["translation_qc_json"] == "{}" and target["translation_quality_json"] == "{}"
    assert target["translated_html"] == HTML and target["translated_text"] == TEXT
    for field in ("translation_edited_at", "updated_at"):
        expected_target[field] = target[field]
    assert expected == actual, "native edit differs from original Python update"
    stale = dict(request, revision=initial["revision"])
    assert stale["revision"] != request["revision"]
    command_test(True, [stale, dict(request, source=other_source, chapter=1),
                        dict(request, account=foreign_account), dict(request, text="<p> </p>")])
    assert rows(db) == actual, "rejected requests changed data"
    print("FUUL_TRANSLATION_EDITOR real Qt HTML save + original Python row parity + verified backup + stale and scope rejection PASS")
