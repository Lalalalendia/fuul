"""M06 native ZIP parity and Python restoration on disposable data."""
from __future__ import annotations
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import warnings
import zipfile
from run_storage_snapshot import EXPECTED, EXCLUDED, make_db, logical, digest

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"


def invoke(candidate, *args):
    return subprocess.run([str(candidate), *map(str,args)], capture_output=True,
                          encoding="utf-8", timeout=120, check=False)


def checked(candidate, *args):
    result = invoke(candidate, *args)
    assert result.returncode == 0 and not result.stderr, result.stderr
    return json.loads(result.stdout)


def reject(candidate, *args):
    result = invoke(candidate, *args)
    assert result.returncode != 0 and not result.stdout, (args, result.stdout, result.stderr)


def tampered_archive(source, target, mutate):
    with zipfile.ZipFile(source) as archive:
        files = [(item.filename, archive.read(item)) for item in archive.infolist()]
    manifest = json.loads(dict(files)["manifest.json"])
    members = [(name, data) for name,data in files if name != "manifest.json"]
    mutate(manifest, members)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED) as archive:
            for name,data in members:
                archive.writestr(name,data)
            archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False))


def scenario(candidate,temp):
    from full_cycle_app.storage.backup import DatabaseBackupManager
    root = temp/"данные 中文"
    records = []
    missing = temp/"missing"
    now = datetime.now(timezone.utc).isoformat()
    local = datetime.now().astimezone().isoformat()
    assert checked(candidate,"archive",missing,temp/"empty-stage",missing/"db_backups/db_empty.zip","manual",now,local) is None
    assert not missing.exists() and not (temp/"empty-stage").exists()
    records.append("empty profile returns no archive")
    for rel in (*EXPECTED,*EXCLUDED):
        make_db(root/rel,rel+" 中文")
    manager = DatabaseBackupManager(root)
    destination = manager.backup_dir/"db_native_periodic.zip"
    stage = temp/"private-stage"
    with closing(sqlite3.connect(root/"projects.sqlite3")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO sample(label,payload,number) VALUES (?,?,?)",("committed 中文",b"\x00\xff",7))
        writer.commit()
        writer.execute("INSERT INTO sample(label) VALUES ('uncommitted')")
        reference = manager.create_backup(reason="manual",skip_if_unchanged=False,prune=False)
        before = {rel:digest(root/rel) for rel in (*EXPECTED,*EXCLUDED,"projects.sqlite3-wal")}
        signature = manager.source_signature()
        original_hash = digest(reference.path)
        result = checked(candidate,"archive",root,stage,destination,"periodic",now,local)
        assert not stage.exists() and not Path(str(destination)+".tmp").exists()
        assert result["cleanup_warning"] is None
        manifest = result["manifest"]
        assert manifest["created_at"] == now and manifest["created_at_local"] == local
        assert manifest["reason"] == "periodic" and manifest["source_signature"] == signature
        assert manifest["database_count"] == len(EXPECTED)
        assert [x["path"] for x in manifest["databases"]] == EXPECTED
        assert manager.inspect_backup(destination,verify_databases=True).manifest == manifest
        assert checked(candidate,"inspect-archive",destination) == manifest
        assert checked(candidate,"inspect-archive",reference.path) == reference.manifest
        records.extend(["native ZIP accepted by original Python full verification",
                        "native ZIP accepted by Rust stream verifier",
                        "original Python ZIP accepted by Rust stream verifier",
                        "exact Python DB/WAL source signatures and metadata"])
        with zipfile.ZipFile(destination) as actual, zipfile.ZipFile(reference.path) as oracle:
            assert actual.testzip() is None
            assert set(actual.namelist()) == {"manifest.json",*("files/"+x for x in EXPECTED)}
            for entry in manifest["databases"]:
                name = "files/"+entry["path"]
                data = actual.read(name)
                assert hashlib.sha256(data).hexdigest() == entry["sha256"]
                assert actual.getinfo(name).compress_type == zipfile.ZIP_DEFLATED
                a,b = temp/"a.sqlite",temp/"b.sqlite"
                a.write_bytes(data); b.write_bytes(oracle.read(name))
                assert logical(a) == logical(b), entry["path"]
                a.unlink(); b.unlink()
        records.append("all eight native ZIP database payloads equal Python logical contents")
        assert all(digest(root/rel)==h for rel,h in before.items())
        assert digest(reference.path)==original_hash
        records.append("original DB/WAL and old archive unchanged")
        native_hash = digest(destination)
        reject(candidate,"archive",root,temp/"collision-stage",destination,"manual",now,local)
        assert not (temp/"collision-stage").exists() and digest(destination)==native_hash
        records.append("existing archive never overwritten")
        collision = manager.backup_dir/"db_collision.zip"
        temp_collision = Path(str(collision)+".tmp")
        temp_collision.write_bytes(b"belongs to someone else")
        reject(candidate,"archive",root,temp/"tmp-collision-stage",collision,"manual",now,local)
        assert temp_collision.read_bytes()==b"belongs to someone else" and not collision.exists()
        records.append("existing temporary file never overwritten or removed")
        temp_collision.unlink()
        writer.rollback()

    restore_root = temp/"restore-target"
    restore_manager = DatabaseBackupManager(restore_root)
    restore_zip = restore_manager.backup_dir/destination.name
    shutil.copyfile(destination,restore_zip)
    restore_manager.schedule_restore(restore_zip)
    restored = restore_manager.apply_pending_restore()
    assert sorted(restored["restored"]) == EXPECTED
    with closing(sqlite3.connect(restore_root/"projects.sqlite3")) as conn:
        labels = [r[0] for r in conn.execute("SELECT label FROM sample ORDER BY id")]
        assert labels[-1] == "committed 中文" and "uncommitted" not in labels
    records.append("original Python restores native Rust ZIP into separate synthetic profile")

    def bad_hash(m, members): m["databases"][0]["sha256"]="0"*64
    def bad_size(m, members): m["databases"][0]["size"]+=1
    def bad_count(m, members): m["database_count"]+=1
    def bad_total(m, members): m["total_bytes"]+=1
    def bad_path(m, members): m["databases"][0]["path"]="../escape.sqlite"
    def duplicate_manifest(m, members): m["databases"].append(dict(m["databases"][0])); m["database_count"]+=1
    def extra(m, members): members.append(("unexpected.txt",b"x"))
    def missing_member(m, members): members.pop()
    def bad_bytes(m, members):
        name,data=members[0]
        members[0]=(name,bytes([data[0]^1])+data[1:])
    for label,mutation in (("hash",bad_hash),("size",bad_size),("count",bad_count),("total",bad_total),
                           ("path",bad_path),("duplicate manifest path",duplicate_manifest),("extra",extra),
                           ("missing",missing_member),("payload",bad_bytes)):
        altered=temp/f"bad-{label}.zip"
        tampered_archive(destination,altered,mutation)
        reject(candidate,"inspect-archive",altered)
        records.append("reject tampered archive: "+label)
    manual=manager.backup_dir/"db_native_manual.zip"
    assert checked(candidate,"archive",root,temp/"manual-stage",manual,"manual",now,local)["manifest"]["reason"]=="manual"
    manager.inspect_backup(manual,verify_databases=True)
    records.append("manual archive accepted by Python")
    corrupt=root/"source_parser/china_projects.db"
    corrupt.write_bytes(b"not sqlite")
    failed=manager.backup_dir/"db_failed.zip"
    reject(candidate,"archive",root,temp/"failure-stage",failed,"manual",now,local)
    assert not failed.exists() and not Path(str(failed)+".tmp").exists() and not (temp/"failure-stage").exists()
    assert digest(destination)==native_hash and digest(reference.path)==original_hash
    records.append("corrupt source produces no published or partial archive")
    reject(candidate,"archive",root,temp/"outside-stage",temp/"db_outside.zip","manual",now,local)
    assert not (temp/"db_outside.zip").exists()
    records.append("archive destination restricted to db_backups")
    return records


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    source="src/full_cycle_app/storage/backup.py"
    oracle=(ROOT/source).read_bytes()
    with zipfile.ZipFile(ROOT/"full_cycle_app99.zip") as archive:
        assert archive.read(source)==oracle
    sys.path.insert(0,str(ROOT/"src"))
    candidate=args.candidate.resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-archive-") as directory:
        temp=Path(directory)
        home=temp/"home";home.mkdir()
        os.environ.update(HOME=str(home),USERPROFILE=str(home),LOCALAPPDATA=str(home/"local"),
                          APPDATA=str(home/"roaming"),FULL_CYCLE_DATA_DIR=str(temp/"isolated"/"data"),
                          PYTHONDONTWRITEBYTECODE="1")
        records=scenario(candidate,temp)
    report={"status":"PASS","python_sha":BASELINE,"oracle_sha256":hashlib.sha256(oracle).hexdigest(),
            "candidate_sha256":digest(candidate),"sqlite_python":sqlite3.sqlite_version,
            "checks":len(records),"databases_per_archive":len(EXPECTED),"records":records,
            "scope":"native ZIP v1 creation and hash verification, original Python verification and synthetic restore; no native restore, retention, skip, clock or crash/power-loss acceptance"}
    (args.out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
