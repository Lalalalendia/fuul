"""Actual Python DOCX/ZIP export -> Rust import and Rust export -> Python import."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET
import zipfile

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
sys.path.insert(0,str(ROOT/"tests"))
from full_cycle_app.projects import chapter_docx as d, chapter_exchange as z
from full_cycle_app.storage.store import ProjectStore
from test_chapter_exchange import _make_store, _rewrite_docx_text, _rewrite_zip_text

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser()
    p.add_argument("--candidate",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    count=0
    def check(value,label):
        nonlocal count
        count+=1
        if not value:raise AssertionError(label)
    def call(op,ok=True,**kw):
        raw=json.dumps(dict(op=op,**kw),ensure_ascii=False)+"\n"
        run=subprocess.run([str(a.candidate.resolve())],input=raw,encoding="utf-8",capture_output=True,check=True)
        result=json.loads(run.stdout)
        check(result["ok"]==ok,(op,result))
        return result.get("data")
    def table(path):
        with closing(sqlite3.connect(path)) as con:
            con.row_factory=sqlite3.Row
            result={}
            for name in ["source_chapters","project_sources"]:
                rows=[dict(x) for x in con.execute(f"SELECT * FROM {name} ORDER BY id")]
                for row in rows:
                    for col in ["created_at","updated_at","translated_at","edited_at","translation_edited_at"]:
                        if col in row:row[col]=bool(row[col])
                result[name]=rows
            return result
    def shape(n):
        return [n.tag,dict(n.attrib),n.text or "",[shape(c) for c in n]]
    def archive_shape(path,docx):
        with zipfile.ZipFile(path) as a:
            result={}
            for name in a.namelist():
                raw=a.read(name)
                if name=="manifest.json":
                    m=json.loads(raw)
                    m.pop("created_at",None)
                    result[name]=m
                elif docx:
                    tree=ET.fromstring(raw)
                    if name=="docProps/core.xml":
                        for x in tree.iter():
                            if x.tag.endswith("}created"):x.text=""
                    for x in tree.iter():
                        if x.tag.endswith("}t"):continue
                        if x.text is not None and not x.text.strip():x.text=""
                    result[name]=shape(tree)
                else:result[name]=raw.hex()
            return result
    with tempfile.TemporaryDirectory(prefix="fuul-chapter-exchange-") as work:
        root=Path(work)
        py,project_id,sid=_make_store(root)
        base=root/"projects-9001.sqlite3"
        source=dict(py.get_project_source(sid))
        check(call("hash",source=source)==d.source_identity_hash(source),"source identity")
        for docx in [True,False]:
            name_fn=d.suggested_document_name if docx else z.suggested_archive_name
            check(call("name",project="A<>中文",domain="a/b",kind="source",docx=docx)==name_fn(project_title="A<>中文",source_domain="a/b",kind="source"),"filename")
        files=[]
        for docx in [True,False]:
            for kind in ["source","translation"]:
                label=("docx" if docx else "zip")+"-"+kind
                suffix=".docx" if docx else ".zip"
                py_path=root/(label+"-py"+suffix)
                rs_path=root/(label+"-rs"+suffix)
                writer=(d.export_source_document if kind=="source" else d.export_translation_document) if docx else (z.export_source_archive if kind=="source" else z.export_translation_archive)
                manifest=writer(py,sid,py_path)
                files.append((docx,kind,py_path,rs_path,manifest))
        py.close()
        for docx,kind,py_path,rs_path,manifest in files:
            common=dict(db=str(base),source_id=sid,docx=docx)
            expected=d.inspect_document(py_path) if docx else z.inspect_archive(py_path)
            check(call("inspect",docx=docx,path=str(py_path))==expected,"inspect Python export")
            other=dict(source,external_book_id="other")
            check(call("matches",docx=docx,info=expected,source=other) is False,"source mismatch")
            created="2026-12-08T12:00:00Z" if docx else "2026-12-08T12:00:00+00:00"
            call("export",**common,path=str(rs_path),kind=kind,created=created)
            check(archive_shape(py_path,docx)==archive_shape(rs_path,docx),("archive structure",py_path.name))
            # Reopen actual Rust output with the original Python inspector.
            info=d.inspect_document(rs_path) if docx else z.inspect_archive(rs_path)
            check(info["chapter_count"]==2,"Python reopen Rust output")
            if docx:
                check(call("parse",path=str(rs_path))==d._parse_document(rs_path),"full DOCX parse")
            for edited in [False,True]:
                # Both sides consume the exact same input archive. Rust also exports
                # equivalent artifacts above. No modification of the baseline DB.
                path=root/(py_path.stem+("-edited" if edited else "-same")+py_path.suffix)
                shutil.copyfile(py_path,path)
                if edited:
                    if docx:_rewrite_docx_text(path,"原文一" if kind=="source" else "Перевод один","外部修正版" if kind=="source" else "Новый перевод из Word")
                    else:_rewrite_zip_text(path,"chapters/000001.txt","外部修正版" if kind=="source" else "Глава 1\nНовый перевод из ZIP")
                py_db=root/"py-import.sqlite3"
                rs_db=root/"rs-import.sqlite3"
                for dst in [py_db,rs_db]:
                    if dst.exists():dst.unlink()
                    shutil.copyfile(base,dst)
                store=ProjectStore(py_db)
                try:expected=(d.import_document if docx else z.import_archive)(store,sid,path)
                finally:store.close()
                actual=call("import",db=str(rs_db),source_id=sid,docx=docx,path=str(path),edited_at="2026-12-08 12:00:00")
                check(expected==actual,("import summary",path.name,expected,actual))
                check(table(py_db)==table(rs_db),("persisted rows",path.name,table(py_db),table(rs_db)))
                if edited and kind=="source":
                    row=table(rs_db)["source_chapters"][0]
                    check(row["source_text"]=="原文一" and row["edited_source_text"]=="外部修正版" and row["translation_status"]=="stale","source revision protection")
                if edited and kind=="translation":
                    row=table(rs_db)["source_chapters"][0]
                    check(row["translation_status"]=="edited" and row["translation_source_hash"]=="" and "Новый перевод" in row["translated_html"],"translation provenance")
            # Cross-source guard intentionally requires explicit caller confirmation.
            other_db=root/(py_path.stem+"-other.sqlite3")
            shutil.copyfile(base,other_db)
            with closing(sqlite3.connect(other_db)) as con:
                with con:con.execute("UPDATE project_sources SET external_book_id='other'")
            before=table(other_db)
            call("import",ok=False,db=str(other_db),source_id=sid,docx=docx,path=str(py_path))
            check(before==table(other_db),"cross source guard leaves DB unchanged")
        invalid=root/"bad.docx"
        invalid.write_bytes(b"bad")
        call("inspect",ok=False,docx=True,path=str(invalid))
        invalid=root/"bad.zip"
        invalid.write_bytes(b"bad")
        call("inspect",ok=False,docx=False,path=str(invalid))
    report={"status":"PASS","checks":count,"exchange_formats":4,"paired_import_scenarios":8}
    (a.out/"result.json").write_text(json.dumps(report),encoding="utf-8")
    print(json.dumps(report))

if __name__=="__main__":main()
