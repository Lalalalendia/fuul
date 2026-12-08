"""Differential test of pure decisions against immutable Python retention methods.
No real backup is deleted; Path.unlink is mocked solely around prune_backups."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
SEED = 20261212

def sig(db=0,wal=None,diag=0):
    items=[{"path":"diagnostics.sqlite3","db":{"size":diag,"mtime_ns":diag}},
           {"path":"projects.sqlite3","db":{"size":db,"mtime_ns":db}}]
    if wal is not None: items[1]["wal"]={"size":wal,"mtime_ns":wal}
    return {"databases":items}

def fixture():
    rng=random.Random(SEED)
    values=[sig(),sig(diag=9),sig(db=2),sig(wal=0),sig(wal=3),None]
    cases=[]
    epoch=datetime(2026,1,1,tzinfo=timezone.utc)
    for count in (0,1,6,7,8,10,20):
        for case in range(120):
            records=[]
            for n in range(count):
                records.append({"name":f"db_{n}.zip",
                    "created_at":(epoch+timedelta(seconds=rng.randrange(0,40))).isoformat(),
                    "reason":rng.choice(("startup","periodic","manual","pre_restore","PERIODIC")),
                    "source_signature":rng.choice(values)})
            rng.shuffle(records)
            pinned=rng.choice([None,"db_missing.zip",*[r["name"] for r in records]])
            cases.append({"backups":records,"pinned_name":pinned,
                "current_signature":rng.choice(values[:-1]),"skip_if_unchanged":rng.choice((True,False))})
    # Explicit exact boundary: newest automatic matches, diagnostics only.
    base={"name":"db_0.zip","created_at":"2026-01-01","reason":"startup","source_signature":sig()}
    for current in values[:-1]:
        cases.append({"backups":[base],"pinned_name":None,"current_signature":current,"skip_if_unchanged":True})
    return cases

def oracle(cases,root):
    from full_cycle_app.storage.backup import DatabaseBackupManager,BackupInfo
    manager=DatabaseBackupManager.__new__(DatabaseBackupManager)
    manager.data_dir=root
    manager.backup_dir=root
    results=[]
    for case in cases:
        infos=[BackupInfo(root/r["name"],r["created_at"],r["reason"],1,1,
                          {"source_signature":r["source_signature"]}) for r in case["backups"]]
        infos.sort(key=lambda i:i.created_at,reverse=True)
        manager.list_backups=lambda:infos
        marker=manager.pending_restore_path
        marker.write_text(json.dumps({"backup":case["pinned_name"] or ""}),encoding="utf-8")
        prev=manager._latest_matching_signature(automatic_only=True)
        skip=case["skip_if_unchanged"] and manager._automatic_data_signature(prev)==manager._automatic_data_signature(case["current_signature"])
        removed=[]
        with patch.object(Path,"unlink",lambda self,*args,**kwargs:removed.append(self.name)):
            manager.prune_backups()
        # Original prune implementation retains the pinned archive in slot seven;
        # compare the observable set of survivors, plus exact deletion order.
        keep=sorted(info.path.name for info in infos if info.path.name not in removed)
        results.append({"skip":skip,"keep":keep,"prune":removed})
    return results

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    path="src/full_cycle_app/storage/backup.py"
    source=(ROOT/path).read_bytes()
    with zipfile.ZipFile(ROOT/"full_cycle_app99.zip") as archive:
        assert archive.read(path)==source
    sys.path.insert(0,str(ROOT/"src"))
    cases=fixture()
    wire="".join(json.dumps(c,ensure_ascii=True,separators=(",",":"))+"\n" for c in cases)
    with tempfile.TemporaryDirectory(prefix="fuul-policy-") as directory:
        expected=oracle(cases,Path(directory))
        assert expected==oracle(cases,Path(directory))
    runs=[subprocess.run([str(args.candidate.resolve())],input=wire,text=True,encoding="utf-8",
                         capture_output=True,timeout=60,check=False) for _ in range(2)]
    assert all(r.returncode==0 and not r.stderr for r in runs),[(r.returncode,r.stderr) for r in runs]
    assert runs[0].stdout==runs[1].stdout
    actual=[json.loads(line) for line in runs[0].stdout.splitlines()]
    for row in actual: row["keep"].sort()
    mismatch=None
    if len(actual)!=len(expected):
        mismatch={"expected_count":len(expected),"actual_count":len(actual)}
    else:
        for i,(left,right) in enumerate(zip(expected,actual)):
            if left!=right:
                mismatch={"index":i,"input":cases[i],"expected":left,"actual":right};break
    altered=json.loads(json.dumps(expected)); altered[0]["skip"]=not altered[0]["skip"]
    assert altered!=expected and expected[:-1]!=expected
    report={"status":"PASS" if mismatch is None else "FAIL","python_sha":BASELINE,
            "oracle_sha256":hashlib.sha256(source).hexdigest(),
            "candidate_sha256":hashlib.sha256(args.candidate.read_bytes()).hexdigest(),
            "fixture_sha256":hashlib.sha256(wire.encode("ascii")).hexdigest(),
            "seed":SEED,"cases":len(cases),"backup_records":sum(len(c["backups"]) for c in cases),
            "first_mismatch":mismatch,
            "scope":"canonical manifest metadata, automatic skip and retention decisions; unlink mocked; no actual file deletion, inventory, scheduling or restore"}
    for name,value in (("fixture.jsonl",wire),("python.json",json.dumps(expected,indent=2)),
                       ("rust.json",json.dumps(actual,indent=2)),("report.json",json.dumps(report,indent=2))):
        (args.out/name).write_text(value,encoding="utf-8")
    print(json.dumps(report))
    return 0 if mismatch is None else 1

if __name__=="__main__":
    raise SystemExit(main())
