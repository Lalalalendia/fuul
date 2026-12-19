"""Direct Python/Rust comparisons on a disposable original-schema profile."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from full_cycle_app.storage.store import ProjectStore
from card_fixture import seed_card

probe, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert root.name.startswith("fuul-native-")
db = root / "projects.sqlite3"
store = ProjectStore(db)
p = store.get_project_by_rulate_id(900001)
other = store.get_project_by_rulate_id(900004)
account, pid = int(p["account_id"]), int(p["id"])
foreign, foreign_pid = int(other["account_id"]), int(other["id"])
sources = seed_card(store, pid, 900001)
foreign_sources = seed_card(store, foreign_pid, 900004)

SUMMARY = ["id", "account_id", "title_ru", "rulate_url", "rulate_chapter_count",
           "cover_url", "lifecycle_status", "account_login", "account_site_user_id"]
SOURCE = ["id", "project_id", "source_book_id", "source_url", "domain", "external_book_id",
          "toc_count", "is_primary", "auto_check", "last_new_chapters", "last_checked_at",
          "last_check_error", "discovered_only"]


def projection(row, keys):
    return {key: row.get(key) for key in keys}


def expected_card():
    return {"summary": projection(store.get_project(pid), SUMMARY),
            "sources": [projection(row, SOURCE) for row in store.list_sources(pid)],
            "rulate": store.list_rulate_chapter_metadata(pid),
            "sync": store.rulate_sync_counts(pid),
            "glossary_mirror": store.list_project_glossary(pid)}


def run(owner, project, *source, success=True):
    result = subprocess.run([str(probe), str(db), str(owner), str(project), *map(str, source)],
                            capture_output=True, encoding="utf-8", timeout=20)
    if not success:
        assert result.returncode != 0 and not result.stdout, result
        return None
    assert result.returncode == 0, result
    assert "synthetic-source-body" not in result.stdout and "synthetic-rulate-body" not in result.stdout
    return json.loads(result.stdout)


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [db, db.with_name(db.name + "-wal")] if p.exists()}


def compare():
    expected = expected_card()
    before = hashes()
    native = run(account, pid)
    native["sources"] = [projection(row, SOURCE) for row in native["sources"]]
    assert native == expected, (native, expected)
    for source in sources:
        actual = run(account, pid, source)
        assert actual == {"chapters": store.list_source_chapter_metadata(source),
                          "links": store.list_source_rulate_links(pid, source)}, actual
    run(foreign, pid, success=False)
    run(account, foreign_pid, success=False)
    run(account, pid, foreign_sources[0], success=False)
    run(account, pid, 0, success=False)
    run(account, -1, success=False)
    assert hashes() == before, "read-only probe modified persistent data"


try:
    compare()
    store.save_rulate_source_discovery(account_id=account, project_id=pid,
                                       rulate_book_id=900001, source_url="https://example.invalid/book/1",
                                       scan_status="found")
    assert len(store.list_sources(pid)) == 3
    compare()
    print("FUUL_CARD_READ Python/Rust summary sources discovered TOC sync glossary-mirror sparse-state links scoped-read PASS")
finally:
    store.close()
