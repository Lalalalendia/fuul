"""File identity, TXT structure and EPUB creation differential fixtures."""
import argparse
import ast
from dataclasses import asdict
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT / "src"))
from full_cycle_app.sources.importers import files as f
from full_cycle_app.sources.importers import n21_documents as n
from full_cycle_app.projects import translation_file_import as t
from full_cycle_app.translation.gemini.utils.epub_tools import EpubCreator


def analyzer_class():
    # Execute the original headless analyzer class, without loading the Qt widgets.
    source=ROOT/"src/full_cycle_app/translation/gemini/utils/txt_importer.py"
    tree=ast.parse(source.read_text(encoding="utf-8"))
    cls=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=="TxtChapterAnalyzer")
    env={"re":re}
    exec(compile(ast.Module(body=[cls],type_ignores=[]),str(source),"exec"),env)
    return env["TxtChapterAnalyzer"]


def xml_shape(node):
    return [node.tag,dict(node.attrib),(node.text or "").strip(),[xml_shape(c) for c in node]]


def epub_shape(path):
    with zipfile.ZipFile(path) as z:
        result={}
        for name in z.namelist():
            raw=z.read(name)
            if name in ("META-INF/container.xml","OEBPS/content.opf","OEBPS/toc.ncx"):
                result[name]=xml_shape(ET.fromstring(raw))
            else:
                result[name]=raw.hex()
        return [z.namelist(),z.infolist()[0].compress_type,result]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser()
    p.add_argument("--candidate",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    args=p.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    analyzer=analyzer_class()
    cases=[]
    def add(op,expected,**kw):
        cases.append((dict(op=op,**kw),{"ok":True,"data":expected}))
    def error(op,**kw):
        cases.append((dict(op=op,**kw),{"ok":False}))
    exports=[]
    with tempfile.TemporaryDirectory(prefix="fuul-file-export-") as work:
        root=Path(work)
        def file(name,raw):
            p=root/name
            p.write_bytes(raw if isinstance(raw,bytes) else raw.encode())
            return p
        plain=file("Глава 301 & 文.txt","Глава 301\nТекст")
        legacy=file("старый файл.text","\ufeff==========\nГЛАВА 1: Глава 301. Заголовок\r\nТело\r\n")
        html=file("книга.html","<h1>Глава 1</h1><p>Тело</p>")
        missing=root/"not existing & missing.txt"
        for path,kind,identity,url in [
            (plain,"txt",f.txt_source_identity,f.txt_chapter_url),
            (legacy,"txt",f.txt_source_identity,f.txt_chapter_url),
            (missing,"txt",f.txt_source_identity,f.txt_chapter_url),
            (html,"document",f.document_source_identity,f.document_chapter_url),
        ]:
            add("identity",identity(path),path=str(path),kind=kind)
            for i in [0,1,301]:
                add("url",url(path,i),path=str(path),kind=kind,index=i)
        rows=[{"chapter_index":301,"chapter_url":"epub://temp","internal_path":"temp.xhtml","source_text":"中文"},
              {"chapter_index":0,"internal_path":"drop"},{"chapter_index":303,"extra":"preserve"}]
        for kind,path,method in [("txt",plain,f.remap_generated_epub_chapters_to_txt),("document",html,f.remap_generated_epub_chapters_to_document)]:
            add("remap",method(rows,path),path=str(path),kind=kind,rows=rows)
        db=root/"projects.sqlite3"
        for pid in [1,301]:
            add("imported_identity",t.imported_translation_source_identity(db,pid),path=str(db),index=pid)
        error("imported_identity",path=str(db),index=0)
        for i,path in enumerate([plain,legacy,html]):
            out=root/f"py-{i}"
            target,doc,materialized=n.prepare_document_txt_for_wizard(path,out)
            expected={"name":target.name,"converted":asdict(doc),"materialized":materialized,"written":target.read_text(encoding="utf-8") if materialized else None}
            add("prepare",expected,path=str(path),output=str(root/f"rs-{i}"))
        for raw,pattern in [
            ("Глава 301\nТекст\n\nГлава 302\nТело",r"^Глава\s+\d+"),
            ("метаданные\n\nГлава 301\r\n正文\r\nГлава 302\r\n",r"^Глава\s+\d+"),
            ("第301章\n　正文\n第302章\n　后文",r"^第\d+章"),
            ("Глава 1\n　тело\nГлава 2\n  тело","__CONTEXT_INDENT_ANALYSIS__"),
            ("abc\nxyz",r"^Глава \d+"),
            ("  \n",None),
            ("Глава 1\u2028Текст\u0085Глава 2\u2029x",r"^Глава \d+"),
            ("Chapter 1\n\nChapter 2\nbody",r"^chapter \d+"),
            ("x"*510+"\nГлава 1\nend",r"^Глава \d+"),
        ]:
            a=analyzer(raw)
            add("scan",a.scan_chapter_boundaries(pattern),text=raw,pattern=pattern)
            add("split",[list(x) for x in a.split_into_chapters(custom_regex=pattern)],text=raw,pattern=pattern)
            add("stats",a.calculate_stats(custom_regex=pattern),text=raw,pattern=pattern)
        raw="Глава 336. Мастер\nТело\nГлава Ассоциации\nПродолжение\nГлава 337\nСледующая"
        pattern=r"^Глава "
        # Original wizard contract: removing a false boundary merges its line
        # and body into the preceding chapter; undo restores the exact marker.
        boundaries=analyzer(raw).scan_chapter_boundaries(pattern)
        first=dict(boundaries[0],title="Глава 336 — исправлено")
        mid=boundaries[1]
        last=boundaries[2]
        def snapshot(bs):
            ls=raw.splitlines()
            chapters=[[b["title"],"".join(x+"\n" for x in ls[b["line_idx"]+1:bs[i+1]["line_idx"] if i+1<len(bs) else len(ls)])] for i,b in enumerate(bs)]
            return {"boundaries":bs,"chapters":chapters}
        add("edit",[snapshot([first,mid,last]),snapshot([first,last]),snapshot([first,mid,last])],text=raw,pattern=pattern,
            actions=[{"op":"rename","line":0,"title":first["title"]},{"op":"merge","line":2},{"op":"undo"}])
        error("edit",text=raw,pattern=pattern,actions=[{"op":"merge","line":0}])
        style=file("custom.css","p { color: red; }")
        cover=file("cover.png",b"\x89PNG\r\n\x1a\nfixture")
        font=file("test.woff2",b"font-fixture")
        chapters=[{"filename":"Text/301.xhtml","title":"Глава 301 & 中文","content":'<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Глава 301 &amp; 中文</h1><p>Тело</p></body></html>'},
                  {"filename":"Text/302.xhtml","title":"Глава 302","content":'<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Глава 302</h1><p>正文</p></body></html>'}]
        metadata=dict(title='Книга & "中文"',author="Автор",language="ru",uuid="00000000-0000-4000-8000-000000000001")
        for mode in ["plain","resources","copy"]:
            py=root/f"{mode}-py.epub"
            rs=root/f"{mode}-rs.epub"
            creator=EpubCreator(metadata["title"],metadata["author"],metadata["language"])
            creator.uuid=metadata["uuid"]
            resources=[]
            source=None
            chosen_cover=None
            if mode=="resources":
                resources=[{"filename":"styles.css","path":str(style),"media_type":"text/css"},{"filename":"Fonts/test.woff2","path":str(font),"media_type":"font/woff2"}]
                for r in resources:creator.add_resource(r["filename"],Path(r["path"]).read_bytes(),r["media_type"])
                creator.set_cover(str(cover));chosen_cover=str(cover)
            if mode=="copy":
                source=str(root/"resources-py.epub")
                creator.import_resources_from_epub(source)
            for c in chapters:creator.add_chapter(c["filename"],c["content"],c["title"])
            creator.create_epub(py)
            add("create_epub",True,path=str(rs),**metadata,chapters=chapters,resources=resources,source=source,cover=chosen_cover)
            exports.append((py,rs))
            add("identity",f.epub_source_identity(py),path=str(py),kind="epub")
            add("url",f.epub_chapter_url(py,"OEBPS/Text/第 301.xhtml"),path=str(py),kind="epub",internal="OEBPS/Text/第 301.xhtml")
            selected=[x.internal_path for x in f.inspect_epub_chapters(py)]
            add("load_epub",f.load_epub_chapters(py,selected),path=str(py))
        protected=root/"protected.epub"
        protected.write_bytes(b"prior content")
        error("create_epub",path=str(protected),**metadata,chapters=[dict(chapters[0],filename="../escape.xhtml")],resources=[])
        error("create_epub",path=str(protected),**metadata,chapters=[chapters[0],chapters[0]],resources=[])
        payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
        run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
        actual=[json.loads(line) for line in run.stdout.splitlines()]
        failures=[]
        if len(actual)!=len(cases):raise AssertionError(f"response count {len(actual)} != {len(cases)}")
        for (case,expected),received in zip(cases,actual):
            if (not expected["ok"] and received.get("ok") is False) or received==expected:continue
            failures.append({"case":case,"expected":expected,"actual":received})
        for py,rs in exports:
            try:
                if epub_shape(py)!=epub_shape(rs):failures.append({"case":"EPUB structural roundtrip","name":rs.name,"expected":epub_shape(py),"actual":epub_shape(rs)})
                if f.get_epub_chapter_order(py)!=f.get_epub_chapter_order(rs):failures.append({"case":"Python reopen","name":rs.name})
            except Exception as e:failures.append({"case":"EPUB structural roundtrip","name":rs.name,"error":str(e)})
        if protected.read_bytes()!=b"prior content":failures.append({"case":"protected target"})
        report={"status":"FAIL" if failures else "PASS","cases":len(cases)+len(exports)+1,"expected_errors":sum(not expected["ok"] for _,expected in cases),"epub_roundtrips":len(exports),"failures":failures}
        (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(report,ensure_ascii=True))
        if failures:raise SystemExit(1)


if __name__=="__main__":
    main()
