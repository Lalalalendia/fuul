"""Differential file conversion and ready-translation fixtures. Original source stays unchanged."""
import argparse
import copy
from dataclasses import asdict
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from full_cycle_app.sources.importers import n21_documents as n
from full_cycle_app.sources.importers import files as f
from full_cycle_app.projects import translation_file_import as t
from full_cycle_app.publishing.content import text_to_html


def main():
    # Python's own EPUB fallback emits Cyrillic diagnostics on stdout.
    # A redirected Windows console otherwise uses cp1252.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cases = []
    def add(op, expected, **kwargs):
        cases.append((copy.deepcopy(dict(op=op, **kwargs)), {"ok": True, "data": copy.deepcopy(expected)}))
    def error(op, **kwargs):
        cases.append((dict(op=op, **kwargs), {"ok": False}))

    with tempfile.TemporaryDirectory(prefix="fuul-book-text-") as work:
        root = Path(work)
        def file(name, text):
            path = root / name
            path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
            return path
        def convert(path):
            add("convert", asdict(n.convert_document_to_text(path)), path=str(path))
        for text in ["普通章节\n正文", "Глава 12\r\nТекст", "\ufeffГЛАВА 1: Глава 416. Земля\n==========\n正文",
                     "ГЛАВА 3: просто имя\n\n\n\n\n正文", "===\nГЛАВА 2: ## Chapter 301 test\n\n\n\n\n尾",
                     "ГЛАВА 2: 第 301 章", "  \u200b "]:
            add("normalize", list(n.normalize_n21_full_translation_text(text)), text=text)
        for text in ["", "  ", "one\nline\n\nnext", "<中文 & русский>\r\n", "a\n\n\n b\n\n", "\t a \t"]:
            add("text_to_html", text_to_html(text), text=text)
        txt = file("Глава 301.txt", "Глава 301. Title\n\nТело & <текст>")
        txt2 = file("Глава 310.txt", "Тело 310\n\nТекст")
        txt3 = file("Глава 9.txt", "Глава 9\nНачало")
        legacy = file("legacy.text", "\ufeff==========\nГЛАВА 1: Глава 415. Name\r\nТело\r\n")
        html = file("normal.html", "<html><head><title>Название</title></head><body><h1>Глава 8</h1><p>A &amp; B&nbsp;C <em>中文</em></p><script>if(a<b) junk()</script><style>x{}</style><noscript>no</noscript><template>hidden</template><p>Конец</p></body></html>")
        malformed_html = file("malformed.htm", "<p>Первый<p>Второй &lt; &copy;")
        fb2 = file("book.fb2", '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description><p>junk</p></description><body><section><title><p>Глава 3</p></title><p>FB2 <emphasis>正文</emphasis></p><subtitle>Подзаголовок</subtitle><poem><v>Строка</v></poem></section></body><binary>junk</binary></FictionBook>')
        broken_fb2 = file("broken.fb2","<FictionBook><body><p>Текст &amp; продолжение</p></body><binary>junk</binary>")
        xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Глава 1</w:t></w:r></w:p><w:p/><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Ячейка A</w:t></w:r></w:p><w:p><w:r><w:t>A2</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B &amp; 中文</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:t>Текст</w:t></w:r><w:r><w:t> главы.</w:t></w:r></w:p></w:body></w:document>'
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml",xml)
        docx=file("Глава 20.docx",buf.getvalue())
        archive=root/"docs.zip"
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for name in ["z.docx","__MACOSX/a.docx","nested/._a.docx","nested/a.docx"]:
                z.writestr(name,buf.getvalue())
        for path in [txt,txt2,txt3,legacy,html,malformed_html,fb2,broken_fb2,docx,archive]:
            convert(path)
        for keep in [False,True]:
            for box in [False,True]:
                add("docx",n.docx_bytes_to_text_fast(buf.getvalue(),keep_empty_lines=keep,include_textboxes=box),path=str(docx),keep_empty=keep,textboxes=box)
        for name in [None,"z.docx"]:
            add("zip_docx",list(n.convert_zip_docx_to_text_fast(archive,docx_filename=name)),path=str(archive),selected=name)
        for title,body,ordinal in [("Глава 450. Имя","строка\n\nтекст",1),("Chapter 99 - test","正文 & <tag>",1),("0015. First","hello",1),("Пролог","abc",2),(""," body\r\nx ",4),("第301章","中文 😀",3),("Глава 301. A"," a ",1)]:
            add("candidate",t.make_translation_candidate(title=title,body=body,ordinal=ordinal,origin="fixture"),title=title,body=body,ordinal=ordinal,origin="fixture")
        paths=[txt2,docx,txt,txt3]
        ready=t.load_translation_documents_as_chapters(paths)
        add("documents",ready,paths=[str(p) for p in paths])
        ready[0].update(chapter_title='Тест "A" & <B>',on_conflict="replace",expected_translation_hash="abc")
        add("prepare",t.import_translations_as_html(ready),items=ready)
        error("prepare",items=[{"chapter_index":0,"translated_text":"abc"}])
        error("prepare",items=[{"chapter_index":3,"translated_text":" "}])
        error("candidate",title="Глава 1",body=" ",ordinal=1)
        error("convert",path=str(file("empty.txt"," \n")))
        error("convert",path=str(file("no.pdf","pdf")))
        error("convert",path=str(file("broken.docx",b"bad zip")))
        error("zip_docx",path=str(archive),selected="missing.docx")
        # Spine has an intentional contiguous inversion. Canonical title order should repair it.
        for mode in ["spine","filename","ambiguous","partial"]:
            epub=root/(mode+".epub")
            with zipfile.ZipFile(epub,"w",compression=zipfile.ZIP_DEFLATED) as z:
                if mode!="filename":
                    z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
                    z.writestr("OEBPS/content.opf",'<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="a" href="ch2.xhtml"/><item id="b" href="ch10.xhtml"/><item id="c" href="ch1.xhtml"/><item id="n" href="nav.xhtml"/></manifest><spine><itemref idref="a"/><itemref idref="n"/><itemref idref="b"/><itemref idref="c"/></spine></package>')
                for name,num in [("ch2.xhtml",302),("ch10.xhtml",303),("ch1.xhtml",301)]:
                    title=f"Глава {num}" if mode!="ambiguous" or num!=301 else "Пролог"
                    body=f"<p>正文 {num} &amp; текст</p><p>Конец</p>" if mode!="partial" or num!=303 else ""
                    z.writestr("OEBPS/"+name,f'<html><head><title>{title}</title></head><body><h1>{title}</h1>{body}</body></html>')
                z.writestr("OEBPS/nav.xhtml","<nav>menu</nav>")
                z.writestr("OEBPS/toc2.xhtml",'<nav epub:type="toc">menu</nav>')
            candidates=f.inspect_epub_chapters(epub)
            add("inspect_epub",[asdict(c) for c in candidates],path=str(epub))
            selected=[c.internal_path for c in candidates]
            for selection in [selected, selected[1:], []]:
                expected=f.load_epub_chapters(epub,selection)
                for row in expected: row.pop("chapter_url")
                add("load_epub",expected,path=str(epub),selected=selection)
            add("ready_epub",t.load_translation_epub(epub),path=str(epub))
        error("documents",paths=[str(root/"spine.epub")])
        payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
        run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
        actual=[json.loads(line) for line in run.stdout.splitlines()]
        failures=[]
        if len(actual)!=len(cases):
            raise AssertionError(f"response count {len(actual)} != {len(cases)}")
        for (case,expected),received in zip(cases,actual):
            if (not expected["ok"] and received.get("ok") is False) or received==expected:
                continue
            failures.append({"case":case,"expected":expected,"actual":received})
        report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not expected["ok"] for _,expected in cases),"failures":failures}
        (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(report,ensure_ascii=True))
        if failures: raise SystemExit(1)


if __name__=="__main__":
    main()
