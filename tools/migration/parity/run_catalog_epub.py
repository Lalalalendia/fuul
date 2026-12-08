"""Catalog portfolio/export parity and original EPUB updater roundtrip fixtures."""
import argparse
from contextlib import closing
from dataclasses import asdict
import hashlib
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
from full_cycle_app.books.portfolio import load_book_portfolio,load_china_book_details,_rulate_id
from full_cycle_app.books.export import export_book_catalog_json
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.utils.epub_tools import EpubCreator,EpubUpdater,get_epub_chapter_order

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    a=parser.parse_args()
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
    def snap(root,external=None):
        expected=json.loads(json.dumps(asdict(load_book_portfolio(root,external_china_db=external))))
        actual=call("portfolio",root=str(root),external=str(external) if external else None)
        check(actual==expected,("portfolio",actual,expected))
        return expected
    def checksum(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    def xml_shape(raw):
        node=ET.fromstring(raw)
        def walk(n):return [n.tag,dict(n.attrib),(n.text or "").strip(),[walk(c) for c in n]]
        return walk(node)
    def epub_shape(path):
        with zipfile.ZipFile(path) as z:
            return {name:xml_shape(z.read(name)) if name.endswith((".xml",".opf",".ncx",".xhtml")) else z.read(name).hex() for name in z.namelist() if not name.endswith("/")}
    with tempfile.TemporaryDirectory(prefix="fuul-catalog-epub-") as work:
        root=Path(work)
        empty=root/"empty"
        snap(empty)
        check(not empty.exists(),"missing profile not created")
        data=root/"profile"
        store=ProjectStore(data/"projects.sqlite3")
        full=ChineseProjectsDatabase(data/"source_parser/china_projects.db")
        standalone=ChineseProjectsDatabase(data/"china_projects.sqlite3")
        ext_path=root/"other"/"china_projects.sqlite3"
        ext=ChineseProjectsDatabase(ext_path)
        aid=store.add_account(login="owner",site_user_id=301)
        def project(rid,title):
            return store.add_project(rulate_book_id=rid,rulate_url=f"https://tl.rulate.ru/book/{rid}",title_ru=title,account_id=aid)
        p1=project(150,"Рабочая")
        b1=full.create_book(cn_title="中文",ru_title="Наша книга",rulate_url="https://tl.rulate.ru/book/150",rulate_status="mine",chapter_count=9)
        full.add_or_update_source(book_id=b1,domain="example.org",book_url="https://example.org/book/9",external_book_id="9")
        full.replace_book_toc_entries(book_id=b1,source_url="https://example.org/book/9",entries=[{"title":f"Глава {i}","url":f"https://example.org/book/9/{i}"} for i in range(1,10)])
        s1=store.add_or_update_source(project_id=p1,source_book_id=b1,source_url="https://example.org/book/9",domain="example.org",external_book_id="9",toc_count=9)
        store.save_source_chapters(project_source_id=s1,chapters=[{"chapter_index":1,"chapter_title":"Глава 1","source_text":"原文"},{"chapter_index":2,"chapter_title":"Глава 2","source_text":"原文二"}])
        store.save_chapter_translation_edit(project_source_id=s1,chapter_index=1,translated_html="<p>Перевод</p>",translated_text="Перевод")
        p2=project(250,"Не связывать по названию")
        full.create_book(cn_title="相似",ru_title="Не связывать по названию")
        p3=project(350,"Спорная")
        b3=full.create_book(cn_title="争议",rulate_url="https://tl.rulate.ru/book/350")
        b4=full.create_book(cn_title="Другой источник")
        full.add_or_update_source(book_id=b4,domain="example.org",book_url="https://example.org/b/4",external_book_id="4")
        store.add_or_update_source(project_id=p3,source_book_id=b4,source_url="https://example.org/b/4",domain="example.org",external_book_id="4",toc_count=3)
        standalone.create_book(cn_title="独立",rulate_status="taken")
        ext_id=ext.create_book(cn_title="Внешняя",ru_title="Внешняя книга",rulate_status="free")
        # Confirmed external link with the actual catalog path/fingerprint.
        with closing(sqlite3.connect(ext_path)) as lookup:
            lookup.row_factory=sqlite3.Row
            ext_book=dict(lookup.execute("SELECT * FROM books WHERE id=?",(ext_id,)).fetchone())
        p4=project(450,"Внешний проект")
        store.close();full.close();standalone.close();ext.close()
        # Explicit link fixture uses the existing additive schema if present.
        with closing(sqlite3.connect(data/"projects.sqlite3")) as con:
            with con:
                if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='book_catalog_links'").fetchone():
                    import os
                    con.execute("INSERT INTO book_catalog_links(project_id,catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title) VALUES(?,?,?,?,?,?)",(p4,"external",os.path.normcase(str(ext_path.resolve())),ext_id,ext_book["created_at"],ext_book["cn_title"]))
        db_paths=[data/"projects.sqlite3",data/"source_parser/china_projects.db",data/"china_projects.sqlite3",ext_path]
        before={p:checksum(p) for p in db_paths}
        snapshot=snap(data,ext_path)
        snap(data)
        for catalog,id in [("full",b1),("standalone",1),("external",ext_id)]:
            expected=load_china_book_details(data,id,catalog=catalog,external_china_db=ext_path,max_toc=3)
            check(call("details",root=str(data),id=id,catalog=catalog,external=str(ext_path),max_toc=3)==expected,"book details")
        for keys in [None,[snapshot["books"][0]["key"],snapshot["books"][-1]["key"]],[]]:
            py_out=root/"py.json";rs_out=root/"rs.json"
            expected_count=export_book_catalog_json(data,py_out,external_china_db=ext_path,keys=keys)
            actual=call("export",root=str(data),external=str(ext_path),path=str(rs_out),keys=keys,created="2026-12-08T12:00:00+00:00")
            check(actual==expected_count,"book count")
            p=json.loads(py_out.read_text(encoding="utf-8"));r=json.loads(rs_out.read_text(encoding="utf-8"))
            p.pop("generated_at");r.pop("generated_at")
            check(p==r,("export",p,r))
        check(before=={p:checksum(p) for p in db_paths},"SQLite unchanged")
        protected=root/"protected.json";protected.write_text("prior",encoding="utf-8")
        call("export",ok=False,root=str(data),path=str(protected),keys=["missing"])
        call("export",ok=False,root=str(data),path=str(protected),external=str(root/"missing.db"))
        check(protected.read_text()=="prior","prior export unchanged")
        for url in ["https://tl.rulate.ru/book/150?x=1","https://bad-rulate.ru/book/150","https://tl.rulate.ru/book/150/chapters","https://www.rulate.ru/book/9/","http://tl.rulate.ru:8080/book/4","https://tl.rulate.ru/book/0"]:
            check(call("rulate_id",url=url)==_rulate_id(url),"URL identity")
        # Original creator and updater oracle, including binary resources,
        # NCX title, nav anchor, cross-chapter relative reference and in-place save.
        original=root/"original.epub"
        creator=EpubCreator("Книга","Автор")
        creator.uuid="00000000-0000-4000-8000-000000000001"
        creator.add_resource("Images/cover.png",b"\x89PNG\r\n\x1a\nfixture","image/png")
        creator.add_resource("Fonts/test.woff2",b"\xfffont","font/woff2")
        creator.add_chapter("Text/301.xhtml",'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Старое</title></head><body><h1>Старое</h1><p>原文</p></body></html>',"Старое")
        creator.add_chapter("Text/302.xhtml",'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>302</title></head><body><h1>302</h1><a href="301.xhtml#p">link</a></body></html>',"302")
        creator.create_epub(original)
        with zipfile.ZipFile(original,"a") as z:
            z.writestr("OEBPS/nav.xhtml",'<html xmlns="http://www.w3.org/1999/xhtml"><body><nav><a href="Text/301.xhtml">Старое</a></nav></body></html>')
        changed=root/"translated301.xhtml"
        changed.write_text('<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Старый title</title></head><body><h1>Новый &amp; 中文</h1><p id="p">Перевод</p></body></html>',encoding="utf-8")
        py=root/"py.epub";rs=root/"rs.epub"
        original_hash=checksum(original)
        updater=EpubUpdater(original)
        updater.add_replacement("OEBPS/Text/301.xhtml",str(changed));updater.update_and_save(py)
        replacements=[{"internal_path":"OEBPS/Text/301.xhtml","file":str(changed)}]
        call("update",path=str(original),output=str(rs),replacements=replacements)
        check(epub_shape(py)==epub_shape(rs),("EPUB semantic shape",epub_shape(py),epub_shape(rs)))
        check(get_epub_chapter_order(py)==get_epub_chapter_order(rs),"EPUB order")
        check(checksum(original)==original_hash,"source EPUB unchanged")
        inplace=root/"inplace.epub";shutil.copyfile(original,inplace)
        call("update",path=str(inplace),output=str(inplace),replacements=replacements)
        check(epub_shape(inplace)==epub_shape(rs),"in-place update")
        prior=checksum(inplace)
        collision=root/"302.xhtml";collision.write_bytes(changed.read_bytes())
        call("update",ok=False,path=str(original),output=str(inplace),replacements=[{"internal_path":"OEBPS/Text/301.xhtml","file":str(collision)}])
        check(checksum(inplace)==prior,"failed update preserved target")
        call("update",ok=False,path=str(original),output=str(inplace),replacements=[{"internal_path":"../escape.xhtml","file":str(changed)}])
    report={"status":"PASS","checks":count,"scope":"multi-catalog portfolio, JSON export, EPUB relative references and staged update"}
    (a.out/"result.json").write_text(json.dumps(report),encoding="utf-8")
    print(json.dumps(report))

if __name__=="__main__":main()
