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
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (db, glossary, db.with_name(db.name+"-wal")) if path.is_file()}


def read(owner=account, *source):
    before = hashes()
    proc = subprocess.run([str(bridge), "--card-read", str(db), str(owner), str(pid), *map(str, source)],
                          capture_output=True, encoding="utf-8", timeout=20)
    assert hashes() == before, "view changed original data"
    return proc


def current():
    result = read()
    assert result.returncode == 0, result
    return json.loads(result.stdout)


def view():
    return current()["glossary"]


assert view()["origin"] == "sqlite" and view()["rows"][0]["original"] == "甲"
assert current()["numbering"]["issue_count"] == 1
with closing(sqlite3.connect(db)) as conn:
    source = conn.execute("SELECT id FROM project_sources WHERE project_id=? ORDER BY toc_count DESC LIMIT 1", (pid,)).fetchone()[0]
result = read(account, source)
assert result.returncode == 0, result
quality = json.loads(result.stdout)["quality"]
assert quality["issue_count"] == 0 and quality["severity"] == "ok"
glossary.write_text("{", encoding="utf-8")
assert view()["origin"] == "sqlite" and view()["warning"]
glossary.write_text(json.dumps({"旧": "Старый"}, ensure_ascii=False), encoding="utf-8")
assert view()["origin"] == "json" and view()["rows"][0]["rus"] == "Старый"
glossary.write_text("[]", encoding="utf-8")
assert view()["origin"] == "sqlite"
rows = [{"original": f"词{i:03}", "rus": f"Перевод {104-i:03}", "note": ""} for i in range(105)]
glossary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
actual = view()
assert actual["origin"] == "json" and actual["warning"] and len(actual["rows"]) == 105
assert actual["rows"][0]["sort_keys"] == ["词000", "перевод 104", ""]
denied = read(foreign)
assert denied.returncode != 0 and not denied.stdout
print("FUUL_CARD_GLOSSARY JSON authority legacy fallback mismatch no repair TOC diagnostics scope PASS")
