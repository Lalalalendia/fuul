"""Read-only local QC parity against a fresh original Python book audit."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from full_cycle_app.quality.service import QcService
from full_cycle_app.storage.store import ProjectStore

bridge, root = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert root.name.startswith("fuul-native-")
db = root / "projects.sqlite3"
store = ProjectStore(db)


def hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (db, db.with_name(db.name+"-wal")) if p.is_file() and p.stat().st_size}


def read(mode, account, pid, success=True):
    before = hashes()
    proc = subprocess.run([str(bridge), mode, str(db), str(account), str(pid)],
                          capture_output=True, encoding="utf-8", timeout=30)
    assert hashes() == before, "quality read changed durable bytes"
    if not success:
        assert proc.returncode != 0 and not proc.stdout, proc
        return None
    assert proc.returncode == 0, proc
    return json.loads(proc.stdout)


def compare(book):
    project = store.get_project_by_rulate_id(book)
    pid, account = int(project["id"]), int(project["account_id"])
    metadata = store.list_project_source_chapter_metadata(pid)
    translated = [r for r in metadata if int(r.get("translated_text_len") or 0) > 0]
    counts = {
        "chapters": len(metadata),
        "translated_chapters": sum(r["translation_status"] in {"translated", "edited"}
                                   or int(r["translated_text_len"] or 0) > 0 for r in metadata),
        "aligned_chapters": sum(int(r["translation_revision_id"] or 0) > 0 for r in metadata),
        "review_chapters": len(translated),
    }
    assert read("--card-read", account, pid)["quality_summary"] == counts
    by_source = defaultdict(list)
    for row in translated:
        by_source[int(row["project_source_id"])].append(row)
    expected, checked = [], 0
    for source, metas in by_source.items():
        by_index = {int(r["chapter_index"]): r for r in store.list_translated_chapters_for_qc(source)}
        chapters = []
        for meta in metas:
            index = int(meta["chapter_index"])
            body = str(by_index[index].get("translated_text") or "")
            if not body.strip():
                continue
            chapters.append({"id": index, "chapter_no": index, "title": str(meta["chapter_title"] or ""),
                             "body": body, "qc_fast": {}})
        service = QcService()
        results = service.run_for_project_incremental(
            chapters, stale_ids={c["id"] for c in chapters}, cached_qc={})
        for chapter in chapters:
            checked += 1
            index = chapter["id"]
            qc = results[index]
            for issue in qc.get("issues") or []:
                hit = str(issue.get("hit") or "").strip()
                code = str(issue.get("key") or "QC")
                expected.append({"layer": "quick", "project_source_id": source, "chapter_index": index,
                                 "chapter_title": chapter["title"], "code": code,
                                 "severity": str(qc.get("severity") or "warn"),
                                 "message": hit or code, "translation_excerpt": hit, "details": issue})
    actual = read("--card-quick-review", account, pid)
    assert actual["account_id"] == account and actual["project_id"] == pid
    assert actual["cache_written"] is False and actual["mode"] == "quick"
    assert actual["chapters"] == len(translated) and actual["checked"] == checked
    assert actual["findings"] == expected, (actual["findings"], expected)
    return pid, account, actual


try:
    pid, account, actual = compare(900001)
    other_pid, other, foreign = compare(900004)
    assert actual["chapters"] == 4 and actual["checked"] == 3
    assert actual["findings"] and foreign["findings"]
    assert "FOREIGN_QC_SENTINEL" not in json.dumps(actual)
    assert len({f["project_source_id"] for f in actual["findings"]}) == 2
    read("--card-quick-review", other, pid, success=False)
    read("--card-quick-review", account, other_pid, success=False)
    print("FUUL_CARD_QUALITY fresh Python/Rust QC findings + source scope + account scope + durable bytes PASS")
finally:
    store.close()
