"""M06 real SQLite files written by immutable Python and read by independent Rust."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
CORE = ("projects.sqlite3", "diagnostics.sqlite3",
        "source_parser/china_projects.db", "gemini/rpd_ledger.sqlite3")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_hashes(root):
    paths = [root / rel for rel in CORE]
    paths += [p.with_name(p.name + "-wal") for p in paths]
    marker = root / "db_backups/.startup_backup_guard.json"
    return {str(p.relative_to(root)): digest(p.read_bytes()) for p in [*paths, marker] if p.is_file()}


def invoke(candidate, command, path, value):
    return subprocess.run([str(candidate), command, str(path), str(value)],
                          capture_output=True, encoding="utf-8", timeout=30, check=False)


def checked(candidate, command, path, value, expected, root):
    before = file_hashes(root)
    results = [invoke(candidate, command, path, value) for _ in range(2)]
    assert all(r.returncode == 0 and not r.stderr for r in results), [
        (r.returncode, r.stderr) for r in results]
    assert results[0].stdout == results[1].stdout, "non-repeatable Rust output"
    actual = json.loads(results[0].stdout)
    assert actual == expected, {"command": command, "expected": expected, "actual": actual}
    after = file_hashes(root)
    assert all(after.get(name) == h for name, h in before.items()), "Rust changed DB, WAL or marker bytes"
    assert all((name in before or name.endswith("-wal")) for name in after), "unexpected database creation"
    return actual


def seed_projects(path):
    from full_cycle_app.storage.store import ProjectStore
    store = ProjectStore(path)
    try:
        account = store.add_account(login="fixture", site_user_id=1001)
        project = store.add_project(rulate_book_id=1, rulate_url="https://example.test/book/1",
                                    title_ru="Проверка", account_id=account)
        source = store.add_or_update_source(project_id=project, source_book_id=10,
            source_url="https://101kks.com/book/10.html", domain="101kks.com",
            external_book_id="10", toc_count=3)
        store.save_source_chapters(project_source_id=source, chapters=[
            {"chapter_index": i, "chapter_title": f"第{i}章", "chapter_url": f"https://example.test/{i}",
             "source_text": f"原文 {i}\nСтрока", "parse_status": "saved"} for i in (3,1,2)])
        store.save_chapter_translations(project_source_id=source, translations=[{
            "chapter_index":1,"translated_html":"<p>Машинный перевод</p>",
            "translated_text":"Машинный перевод","translation_status":"translated",
            "translation_source_hash":"fixture-hash"}])
        store.save_chapter_translation_edit(project_source_id=source,chapter_index=1,
            translated_html="<p><b>Ручная правка</b></p>",translated_text="Ручная правка")
        store.replace_project_glossary(project,[{"original":"蝙蝠侠","rus":"Бэтмен","note":"имя"}])
        other = store.add_or_update_source(project_id=project,source_book_id=11,
            source_url="https://101kks.com/book/11.html",domain="101kks.com",
            external_book_id="11",toc_count=1)
        assert other != source
        store.save_source_chapters(project_source_id=other,chapters=[
            {"chapter_index":1,"chapter_title":"别的书","chapter_url":"https://example.test/other",
             "source_text":"其他","parse_status":"saved"}])
        expected = {source:store.list_source_chapters(source),other:store.list_source_chapters(other)}
        assert [x["chapter_index"] for x in expected[source]] == [1,2,3]
        assert expected[source][0]["translation_status"]=="edited"
        return expected
    finally:
        store.close()


def scenario(candidate, temp):
    from full_cycle_app.storage.startup_guard import StartupBackupGuard
    root = temp / "data # тест 中文"
    package = temp / "fake_code"
    package.mkdir()
    module = package / "schema.py"
    module.write_text("VERSION=1\n",encoding="utf-8")
    gate = StartupBackupGuard(root, package)
    records = []

    def guard_case(label, expected_needed):
        expected = gate.state()
        needed, reason = gate.requires_pre_migration_backup()
        assert needed is expected_needed, label
        actual = checked(candidate, "guard", root, expected["build"],
                         {"state":expected,"needed":needed,"reason":reason}, root)
        records.append({"case":label,"needed":needed,"schemas":actual["state"]["core_schema"]})

    guard_case("missing profile", True)
    assert not root.exists(), "readonly guard created missing profile"
    root.mkdir()
    source_rows = seed_projects(root / "projects.sqlite3")
    for rel in CORE[1:]:
        path = root / rel
        path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path)) as con:
            con.executescript('''CREATE TABLE "таблица 中文"(id INTEGER PRIMARY KEY, label TEXT UNIQUE, n INTEGER);
CREATE VIEW "вид" AS SELECT id,label FROM "таблица 中文";
CREATE TRIGGER "событие" AFTER INSERT ON "таблица 中文" BEGIN UPDATE "таблица 中文" SET n=42 WHERE id=NEW.id; END;
INSERT INTO "таблица 中文"(label,n) VALUES ('слово',0);''')
            con.commit()
    guard_case("all four databases, no marker", True)
    gate.mark_ready()
    guard_case("Python marker accepted", False)
    marker = gate.marker_path
    original = marker.read_bytes()
    marker.write_text("{bad json", encoding="utf-8")
    guard_case("invalid marker", True)
    old = json.loads(original)
    old["version"]=2
    marker.write_text(json.dumps(old,ensure_ascii=False),encoding="utf-8")
    guard_case("unknown marker version", True)
    marker.write_bytes(original)
    module.write_text("VERSION=2\n",encoding="utf-8")
    guard_case("new executable modules", True)
    gate.mark_ready()
    for source, rows in source_rows.items():
        actual = checked(candidate,"chapters",root/"projects.sqlite3",source,rows,root)
        records.append({"case":"real ProjectStore source read","source":source,
                        "rows":len(actual),"columns":len(actual[0]),"payload_sha256":digest(
                            json.dumps(actual,ensure_ascii=False,sort_keys=True).encode("utf-8"))})
    checked(candidate,"chapters",root/"projects.sqlite3",-1,[],root)
    records.append({"case":"absent source","rows":0})

    with closing(sqlite3.connect(root/"diagnostics.sqlite3")) as con:
        con.execute('UPDATE "таблица 中文" SET n=43')
        con.commit()
    guard_case("DML does not require snapshot",False)
    with closing(sqlite3.connect(root/"diagnostics.sqlite3")) as con:
        con.execute('ALTER TABLE "таблица 中文" ADD COLUMN "новое поле" TEXT')
        con.commit()
    guard_case("DDL requires snapshot",True)
    gate.mark_ready()
    guard_case("ready after DDL",False)
    with closing(sqlite3.connect(root/"gemini/rpd_ledger.sqlite3")) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0]=="wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute('CREATE TABLE "только WAL"(id INTEGER)')
        writer.commit()
        assert (root/"gemini/rpd_ledger.sqlite3-wal").stat().st_size>0
        guard_case("committed WAL DDL",True)
    gate.mark_ready()
    guard_case("ready after WAL checkpoint",False)
    (root/"source_parser/china_projects.db").unlink()
    guard_case("core database disappeared",True)
    marker.unlink()
    corrupt = root/"source_parser/china_projects.db"
    corrupt.write_bytes(b"not a sqlite database")
    before = file_hashes(root)
    try:
        gate.state()
    except sqlite3.DatabaseError:
        pass
    else:
        raise AssertionError("Python accepted corrupt database")
    result = invoke(candidate,"guard",root,gate._build_fingerprint())
    assert result.returncode!=0 and not result.stdout
    assert file_hashes(root)==before, "corruption probe changed data"
    records.append({"case":"corrupt database fails closed","status":"PASS"})
    absent = root/"does-not-exist.sqlite3"
    result = invoke(candidate,"chapters",absent,1)
    assert result.returncode!=0 and not absent.exists()
    records.append({"case":"absent chapter database never created","status":"PASS"})
    return records


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    source_paths=("src/full_cycle_app/storage/startup_guard.py",
                  "src/full_cycle_app/storage/database.py",
                  "src/full_cycle_app/storage/schema_sql.py",
                  "src/full_cycle_app/storage/schema.py",
                  "src/full_cycle_app/storage/store.py",
                  "src/full_cycle_app/sources/repository.py")
    with zipfile.ZipFile(ROOT/"full_cycle_app99.zip") as archive:
        hashes={p:digest((ROOT/p).read_bytes()) for p in source_paths}
        assert all((ROOT/p).read_bytes()==archive.read(p) for p in source_paths)
    sys.path.insert(0,str(ROOT/"src"))
    candidate=args.candidate.resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-storage-") as directory:
        temp=Path(directory)
        home=temp/"home"
        home.mkdir()
        os.environ.update(HOME=str(home),USERPROFILE=str(home),LOCALAPPDATA=str(home/"local"),
                          APPDATA=str(home/"roaming"),FULL_CYCLE_DATA_DIR=str(temp/"isolated"/"data"),
                          PYTHONDONTWRITEBYTECODE="1")
        records=scenario(candidate,temp)
    report={"status":"PASS","python_sha":BASELINE,"oracle_sha256":hashes,
            "candidate_sha256":digest(candidate.read_bytes()),"sqlite_python":sqlite3.sqlite_version,
            "cases":len(records),"records":records,
            "scope":"read-only startup fingerprint/marker decisions and Python-created chapter rows; no user data, writes, migrations, backup or restore implementation"}
    (args.out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"status":"PASS","cases":len(records),"sqlite_python":sqlite3.sqlite_version,
                      "candidate_sha256":report["candidate_sha256"]},ensure_ascii=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
