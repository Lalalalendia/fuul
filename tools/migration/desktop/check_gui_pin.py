"""Check persisted GUI pin against its actual startup snapshot."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import zipfile

root, out = (Path(arg).resolve() for arg in sys.argv[1:])
assert root.name.startswith("fuul-native-")
assert (root / ".fuul-test-profile").read_bytes() == b"disposable\n"
evidence = json.loads((out / "native-reference.json").read_text(encoding="utf-8"))
assert evidence["status"] == "OBSERVED_NATIVE_FIXTURE_WRITE_GUI"
assert "fixture_pin_unpin_repin" in evidence["checks"]
backups = list((root / "db_backups").glob("db_m08_*.zip"))
assert len(backups) == 1


def read_projects(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM projects ORDER BY id")]


with tempfile.TemporaryDirectory(prefix="fuul-pin-evidence-") as directory:
    before_path = Path(directory) / "projects.sqlite3"
    with zipfile.ZipFile(backups[0]) as archive:
        before_path.write_bytes(archive.read("files/projects.sqlite3"))
    before = read_projects(before_path)
after = read_projects(root / "projects.sqlite3")
target = [row for row in before if row["rulate_book_id"] == 900001]
assert len(target) == 1 and not target[0]["is_pinned"]
target[0]["is_pinned"] = 1
assert before == after, "unexpected project mutations"
report = {"status": "PASS", "book": 900001, "changed_fields": ["is_pinned"],
          "project_rows_checked": len(after), "startup_backup_count": len(backups)}
(out / "pin-persistence.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print("FUUL_GUI_PIN persisted scoped change PASS")
