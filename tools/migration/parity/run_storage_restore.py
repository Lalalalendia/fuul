"""Offline restore candidate: real Python ZIP, ordinary failure and process-exit recovery."""
from __future__ import annotations
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from run_storage_snapshot import EXPECTED, make_db, logical, digest
ROOT=Path(__file__).resolve().parents[3]
BASELINE="1d137e2da8e8ede685e4194e6a45670ecd29a3a5"

def invoke(candidate,*args):
    return subprocess.run([str(candidate),*map(str,args)],capture_output=True,encoding="utf-8",timeout=90,check=False)

def good(candidate,*args):
    result=invoke(candidate,*args)
    assert result.returncode==0 and not result.stderr,result.stderr
    return json.loads(result.stdout)

def bad(candidate,*args):
    result=invoke(candidate,*args)
    assert result.returncode!=0 and not result.stdout,(result.returncode,result.stdout,result.stderr)
    return result

def profile(root,source):
    root.mkdir()
    (root/".fuul-test-profile").write_bytes(b"disposable\n")
    (root/"db_backups").mkdir()
    archive=root/"db_backups"/source.name
    shutil.copyfile(source,archive)
    for rel in EXPECTED:
        (root/rel).parent.mkdir(parents=True,exist_ok=True)
        if rel!="projects.sqlite3": make_db(root/rel,"old "+rel)
    make_db(root/"unowned.sqlite3","never touch")
    return archive

def state(root):
    return {rel:digest(root/rel) if (root/rel).exists() else None for rel in (*EXPECTED,"unowned.sqlite3")}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    candidate=args.candidate.resolve()
    sys.path.insert(0,str(ROOT/"src"))
    records=[]
    with tempfile.TemporaryDirectory(prefix="fuul-restore-") as directory:
        temp=Path(directory)
        home=temp/"home";home.mkdir()
        os.environ.update(HOME=str(home),USERPROFILE=str(home),LOCALAPPDATA=str(home/"local"),APPDATA=str(home/"roaming"),
                          FULL_CYCLE_DATA_DIR=str(temp/"isolated"/"data"),PYTHONDONTWRITEBYTECODE="1")
        from full_cycle_app.storage.backup import DatabaseBackupManager
        source=temp/"source"
        for rel in EXPECTED: make_db(source/rel,"new 中文 "+rel)
        manager=DatabaseBackupManager(source)
        reference=manager.create_backup(reason="manual",skip_if_unchanged=False,prune=False).path
        reference_hash=digest(reference)
        # Compare actual Python restore into a separate disposable profile.
        oracle=temp/"python"
        oracle_archive=profile(oracle,reference)
        python_manager=DatabaseBackupManager(oracle)
        python_manager.schedule_restore(oracle_archive)
        assert sorted(python_manager.apply_pending_restore()["restored"])==EXPECTED
        root=temp/"success 中文"
        archive=profile(root,reference); before=state(root)
        result=good(candidate,"apply",root,archive,"success")
        assert result["status"]=="COMMITTED" and sorted(result["restored"])==EXPECTED
        for rel in EXPECTED:
            assert logical(root/rel)==logical(oracle/rel)
            old=root/".fuul_restore_txn"/"old"/rel
            assert (digest(old) if old.exists() else None)==before[rel]
        assert state(root)["unowned.sqlite3"]==before["unowned.sqlite3"]
        assert digest(archive)==reference_hash
        assert good(candidate,"recover",root)["status"]=="COMMITTED"
        after=state(root);bad(candidate,"apply",root,archive,"success");assert state(root)==after
        records+=["Rust restoration matches Python for eight databases","previous file bytes retained, absent DB restored",
                  "unowned database and source archive unchanged","committed recovery idempotent, existing journal not overwritten"]
        root=temp/"failure"
        archive=profile(root,reference);before=state(root)
        result=bad(candidate,"apply",root,archive,"fail")
        assert "rolled back" in result.stderr,result.stderr
        assert state(root)==before and good(candidate,"recover",root)["status"]=="ROLLED_BACK"
        records.append("failure after two replacements restores every original byte and missing-file state")
        root=temp/"crash"
        archive=profile(root,reference);before=state(root)
        result=bad(candidate,"apply",root,archive,"crash")
        assert result.returncode==73 and state(root)!=before
        assert good(candidate,"recover",root)["status"]=="ROLLED_BACK" and state(root)==before
        assert good(candidate,"recover",root)["status"]=="ROLLED_BACK" and state(root)==before
        records.append("abrupt process exit after first replacement rolls back on restart, repeat safe")
        root=temp/"unknown"
        archive=profile(root,reference);before=state(root)
        assert bad(candidate,"apply",root,archive,"crash").returncode==73
        (root/EXPECTED[0]).write_bytes(b"unexpected external change")
        changed=state(root);bad(candidate,"recover",root);assert state(root)==changed
        records.append("ambiguous external mutation blocks recovery without further changes")
        root=temp/"sidecar"
        archive=profile(root,reference);before=state(root)
        (root/"diagnostics.sqlite3-wal").write_bytes(b"guard")
        bad(candidate,"apply",root,archive,"success")
        assert state(root)==before and not (root/".fuul_restore_txn").exists()
        records.append("existing WAL sidecar blocks before mutation")
        root=temp/"corrupt"
        archive=profile(root,reference);before=state(root)
        with zipfile.ZipFile(archive) as z:
            members={name:z.read(name) for name in z.namelist()}
        manifest=json.loads(members["manifest.json"])
        item=manifest["databases"][0];payload=b"not a SQLite database"
        manifest["total_bytes"]+=len(payload)-item["size"]
        item["size"]=len(payload);item["sha256"]=hashlib.sha256(payload).hexdigest()
        members["files/"+item["path"]]=payload
        members["manifest.json"]=json.dumps(manifest).encode()
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for name,data in members.items():z.writestr(name,data)
        bad(candidate,"apply",root,archive,"success")
        assert state(root)==before and not (root/".fuul_restore_txn").exists()
        records.append("hash-valid but non-SQLite archive rejected before replacement")
        if sys.platform=="win32":
            root=temp/"held"
            archive=profile(root,reference);before=state(root)
            with (root/"diagnostics.sqlite3").open("rb") as held:
                result=bad(candidate,"apply",root,archive,"success")
                assert state(root)==before,result.stderr
            assert good(candidate,"recover",root)["status"]=="ROLLED_BACK"
            records.append("Windows open file prevents replacement; previous replacements rolled back")
        assert digest(reference)==reference_hash
    report={"status":"PASS","python_sha":BASELINE,"candidate_sha256":digest(candidate),
            "checks":len(records),"databases":len(EXPECTED),"records":records,
            "scope":"exclusive synthetic offline profile, ordinary fault and process exit recovery, no application startup integration or power-loss guarantee"}
    (args.out/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report))
    return 0
if __name__=="__main__":
    raise SystemExit(main())
