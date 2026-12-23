"""Exercise file authority and immutable read-only snapshots, leaving a 105-row GUI fixture."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import closing

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert root.name.startswith("fuul-native-")
db = root / "projects.sqlite3"
with closing(sqlite3.connect(db)) as conn:
    pid, account = conn.execute("SELECT id,account_id FROM projects WHERE rulate_book_id=900001").fetchone()
    foreign = conn.execute("SELECT account_id FROM projects WHERE rulate_book_id=900004").fetchone()[0]
folder = root / "gemini" / "projects" / f"project_{pid}"
folder.mkdir(parents=True, exist_ok=True)
glossary = folder / "project_glossary.json"


def hashes():
    # The DB and glossary are durable files. SQLite may create empty WAL and
    # mutable SHM lock/index sidecars even when opened READ_ONLY and query_only.
    # An empty WAL contains no committed frames; a nonempty one is durable data.
    durable = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
               for path in (db, glossary) if path.is_file()}
    wal = db.with_name(db.name + "-wal")
    if wal.is_file() and wal.stat().st_size != 0:
        durable[str(wal)] = hashlib.sha256(wal.read_bytes()).hexdigest()
    return durable


def sidecars():
    return {suffix: path.stat().st_size
            for suffix in ("-wal", "-shm")
            if (path := db.with_name(db.name + suffix)).is_file()}


def read(owner=account, *source):
    before, side_before = hashes(), sidecars()
    proc = subprocess.run([str(bridge), "--card-read", str(db), str(owner), str(pid), *map(str, source)],
                          capture_output=True, encoding="utf-8", timeout=20)
    after, side_after = hashes(), sidecars()
    assert after == before, ("view changed durable data", before, after, side_before, side_after)
    if side_before != side_after:
        print("SQLite read-only sidecars:", side_before, "->", side_after)
    return proc


def current():
    result = read()
    assert result.returncode == 0, result
    return json.loads(result.stdout)


def view():
    return current()["glossary"]


def consistency(owner=account, success=True):
    before = hashes()
    proc = subprocess.run([str(bridge), "--card-term-consistency", str(db), str(owner), str(pid)],
                          capture_output=True, encoding="utf-8", timeout=20)
    assert hashes() == before, "consistency changed durable data"
    if not success:
        assert proc.returncode != 0 and not proc.stdout, proc
        return None
    assert proc.returncode == 0, proc
    value = json.loads(proc.stdout)
    assert value["mode"] == "term_consistency" and value["cache_written"] is False
    assert value["account_id"] == owner and value["project_id"] == pid
    return value


assert view()["origin"] == "sqlite" and view()["rows"][0]["original"] == "甲"
report = consistency()
assert report["checked"] == 0 and report["unverified"] == report["chapters"] == 4
assert report["terms"][0]["status"] == "not_observed"
consistency(foreign, success=False)
assert len(view()["edit_revision"]) == 64
assert current()["numbering"]["issue_count"] == 1
with closing(sqlite3.connect(db)) as conn:
    source = conn.execute("SELECT id FROM project_sources WHERE project_id=? ORDER BY toc_count DESC LIMIT 1", (pid,)).fetchone()[0]
result = read(account, source)
assert result.returncode == 0, result
quality = json.loads(result.stdout)["quality"]
assert quality["issue_count"] == 0 and quality["severity"] == "ok"
glossary.write_text("{", encoding="utf-8")
assert view()["origin"] == "sqlite" and view()["warning"]
assert view()["edit_revision"] is None
glossary.write_text(json.dumps({"旧": "Старый"}, ensure_ascii=False), encoding="utf-8")
assert view()["origin"] == "json" and view()["rows"][0]["rus"] == "Старый"
glossary.write_text("[]", encoding="utf-8")
assert view()["origin"] == "sqlite"
rows = [{"original": f"词{i:03}", "rus": f"Перевод {104-i:03}", "note": ""} for i in range(105)]
glossary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
actual = view()
assert actual["origin"] == "json" and actual["warning"] and len(actual["rows"]) == 105
assert actual["edit_revision"] is None
report = consistency()
assert report["status"] == "glossary_conflict" and report["terms"] == []
assert "checked" not in report and "chapters" not in report
assert actual["rows"][0]["sort_keys"] == ["词000", "перевод 104", ""]
denied = read(foreign)
assert denied.returncode != 0 and not denied.stdout
# Explicitly cover a nonempty WAL with uncheckpointed committed data.
# Keep the writer open so SQLite cannot perform a last-writer checkpoint.
with closing(sqlite3.connect(db)) as writer:
    assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE project_glossary SET note=? WHERE project_id=?", ("wal sentinel", pid))
    writer.commit()
    assert db.with_name(db.name+"-wal").stat().st_size > 32
    assert current()["glossary_mirror"][0]["note"] == "wal sentinel"
print("FUUL_CARD_GLOSSARY JSON authority legacy fallback mismatch no repair TOC diagnostics scope nonempty WAL PASS")
