"""Compare Rust card summaries with the original Python persistence APIs."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from full_cycle_app.storage.store import ProjectStore

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert root.name.startswith("fuul-native-")
db = root / "projects.sqlite3"
store = ProjectStore(db)


def hashes():
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (db, db.with_name(db.name+"-wal"))
            if path.is_file() and path.stat().st_size}


def read(account, project, success=True):
    before = hashes()
    proc = subprocess.run([str(bridge), "--card-metrics", str(db), str(account), str(project)],
                          capture_output=True, encoding="utf-8", timeout=30)
    assert hashes() == before, "metrics view changed persistent data"
    if not success:
        assert proc.returncode != 0 and not proc.stdout, proc
        return None
    assert proc.returncode == 0, proc
    assert "synthetic-ad" not in proc.stdout and "synthetic-own-ad" not in proc.stdout
    return json.loads(proc.stdout)


def compare(book):
    project = store.get_project_by_rulate_id(book)
    pid, account = int(project["id"]), int(project["account_id"])
    ads = store.get_project_ad_summary(pid)
    summary = store.get_project_statistics_summary(pid)
    daily = store.list_rulate_daily_stats(pid, limit=20000)
    value = read(account, pid)
    assert value["project_id"] == pid and value["account_id"] == account
    assert value["rulate_book_id"] == book
    actual_ads = value["advertising"]
    assert actual_ads.pop("rulate_book_id") == book
    assert actual_ads == ads, (actual_ads, ads)
    assert value["statistics"]["summary"] == summary, (value, summary)
    assert value["statistics"]["daily"] == daily
    cumulative = 0
    expected = []
    for row in reversed(daily):
        increment = max(0, int(row["bookmarks"]))
        cumulative += increment
        expected.append({"stat_date": row["stat_date"], "bookmarks_new": increment,
                         "bookmarks_total": cumulative, "series": "Всего закладок",
                         "value": float(cumulative)})
    assert value["statistics"]["bookmarks"] == expected
    return pid, account, value


try:
    pid, account, value = compare(900001)
    foreign_pid, foreign, other = compare(900004)
    assert value["advertising"]["usage_count"] == 2
    assert value["advertising"]["usage_projects"][0]["pending_regen"] == 1
    assert value["advertising"]["mapped_chapters"] == 1
    assert value["statistics"]["summary"]["income_all"] == 331
    assert value["statistics"]["summary"]["api_requests"] == 12
    assert value["statistics"]["summary"]["delayed_chapters"] == 1
    assert value["statistics"]["bookmarks"][-1]["bookmarks_total"] == 17
    assert other["statistics"]["summary"]["income_all"] == 9999
    read(foreign, pid, success=False)
    read(account, foreign_pid, success=False)
    print("FUUL_CARD_METRICS original advertising summary + daily/API/publication aggregates + cumulative bookmarks + account scope + immutable data PASS")
finally:
    store.close()
