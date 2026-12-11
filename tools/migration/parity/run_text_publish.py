"""TXT deterministic discovery and native publish payload parity."""
import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Optional
import unicodedata
import zipfile
from xml.etree import ElementTree as ET

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.sources.chapter_titles import (
    normalize_translated_chapter_title,remove_duplicate_leading_translated_title_html,
    strip_leading_translated_title,
)
from full_cycle_app.publishing.content import extract_title_and_body,prepare_chapter_for_publish

def oracle():
    source=ROOT/"src/full_cycle_app/translation/gemini/utils/txt_importer.py"
    tree=ast.parse(source.read_text(encoding="utf-8"))
    names={"smart_replace_number_in_title","_cjk_to_int","_english_words_to_int","_roman_to_int","_looks_like_title_line","smart_extract_number_from_title","TxtChapterAnalyzer"}
    maps={"_CJK_DIGITS","_CJK_UNITS","_CJK_BIG","_EN_UNITS","_EN_TENS","_EN_SCALES","_ROMAN_MAP"}
    body=[n for n in tree.body if (isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in names) or (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in maps for t in n.targets))]
    env=dict(re=re,math=math,Counter=Counter,Optional=Optional,unicodedata=unicodedata,HAS_RECOGNIZERS=False)
    exec(compile(ast.Module(body=body,type_ignores=[]),str(source),"exec"),env)
    return env

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    a=parser.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    env=oracle()
    cases=[]
    def add(op,expected_result,**kw):cases.append((dict(op=op,**kw),{"ok":True,"data":json.loads(json.dumps(expected_result,ensure_ascii=False))}))
    def err(op,**kw):cases.append((dict(op=op,**kw),{"ok":False}))
    from full_cycle_app.publishing.pacing import spread_publish_deadline
    for start,slot,total,duration in [(1.0,0,1,3600.0),(10.0,1,4,3600.0),(10.0,3,4,3600.0),
        (0.0,2,3,0.0),(1.0,2,3,7.5),(1.0,0,0,1.0),(1.0,3,3,10.0),(1.0,0,1,-1.0)]:
        kw=dict(started=start,slot=slot,total=total,duration=duration)
        try:expected=spread_publish_deadline(start,slot,total,duration)
        except ValueError:err("spread",**kw)
        else:add("spread",expected,**kw)
    from full_cycle_app.publishing.file_reupload import build_file_reupload_pairs, trailing_unmatched_file_positions, build_file_new_publish_rows
    targets=[dict(rulate_chapter_id=42,chapter_title="Глава 900"),dict(rulate_chapter_id=7,chapter_title="Пролог")]
    files=[dict(chapter_title=f"Chapter {n}",translated_text="Текст & < >\n\nАбзац",origin="fixture") for n in (30,10,20,40)]
    for assignment in [None,[1,0],[None,2],[0,0],[None,None],[True,1],[9,0],[0],[-1,0]]:
        kw=dict(targets=targets,files=files,assignments=assignment)
        try:expected=build_file_reupload_pairs(targets,files,assignment)
        except ValueError:err("file_pairs",**kw)
        else:add("file_pairs",expected,**kw)
    for assignment in [[0,1],[2,0],[None,None],[0,None],[3,0],[-1,False],[0,9]]:
        add("file_tail",trailing_unmatched_file_positions(len(files),assignment),count=len(files),assignments=assignment)
    for positions in [[2,3],[3,2],[0,3],[2,2],[9],[],[True]]:
        assignment=[0,1];options={2:(False,True),3:(True,False)}
        kw=dict(files=files,assignments=assignment,positions=positions,options=options)
        try:expected=build_file_new_publish_rows(files,assignment,positions,options=options)
        except ValueError:err("file_new",**kw)
        else:add("file_new",expected,**kw)
    from datetime import datetime
    from dataclasses import asdict
    from full_cycle_app.rulate.schedule import parse_rulate_schedule_text
    from full_cycle_app.rulate.book_snapshot import rulate_lifecycle_from_site_status, normalize_rulate_book_snapshot
    from full_cycle_app.rulate.chapter_structure import inspect_chapter_html
    now=datetime(2026,12,10,12,0)
    stamp=now.isoformat()
    for text in ["11 декабря в 9:30","1 янв. в 12 ч","5 мая 2027, 8:05","10 декабря в 11:30",
                 "29 февраля","31 апреля","12 сент 2026","17 октября 2028","нет даты",""]:
        add("rulate_schedule",parse_rulate_schedule_text(text,now=now),text=text,now=stamp)
    for text in ["В работе","  завершён  ","Заброшена","неизвестно","в процессе",""]:
        add("rulate_lifecycle",rulate_lifecycle_from_site_status(text),text=text)
    for html in ["", "<p>Привет</p><p>Мир</p>","a\n\nb","<div>甲<br>乙</div>",
                 "<p>"+("слово "*400)+"</p>","<p>"+("甲"*1300)+"</p>",
                 "<p>"+("甲"*900)+"</p><p>"+("乙"*900)+"</p><p>конец</p>",
                 "<p>А &amp; Б</p><script>hidden</script>"]:
        add("rulate_structure",asdict(inspect_chapter_html(html)),html=html)
    snapshot=dict(bookDetected=True,tocComplete=True,rowCount=2,siteStatus="В работе",
        coverUrl="/i/book/1/2/3.jpg",bookmarkCount=18,genres=["Фэнтези"],tags=[],
        items=[dict(dataId="41",title="Глава 4",href="/book/1/41",isPaid=False,isDelayed=False,chapterStatus="3"),
               dict(rowId="chapter_42",title="Пролог",href="/book/1/42",isPaid=True,isDelayed=True,scheduleText="11 декабря 2027 в 12:00",chapterStatus="3")])
    chapters,cover,status,lifecycle=normalize_rulate_book_snapshot(snapshot)
    add("rulate_snapshot",dict(chapters=chapters,cover_url=cover,site_status=status,lifecycle_status=lifecycle,
        bookmark_count=18,genres=["Фэнтези"],tags=[]),snapshot=snapshot,book=1,now=stamp)
    for changes in [dict(rowCount=3),dict(tocComplete=False),dict(bookDetected=False)]:
        err("rulate_snapshot",snapshot=dict(snapshot,**changes),book=1,now=stamp)
    from full_cycle_app.advertising.block import build_ad_block
    from full_cycle_app.advertising.policy import ad_pool_reason
    # Load pure fragment recognizer without importing browser/Qt dependencies.
    marker_src=ROOT/"src/full_cycle_app/advertising/fragment.py"
    node=next(n for n in ast.parse(marker_src.read_text(encoding="utf-8")).body if isinstance(n,ast.FunctionDef) and n.name=="_looks_like_ad_block")
    marker_env={"AD_BLOCK_MARKER":"FULL_CYCLE_PROJECT_ADS_V1"}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(marker_src),"exec"),marker_env)
    pool=[dict(id=i,rulate_book_id=100+i,rulate_url=f"https://tl.rulate.ru/book/{100+i}",
               title_ru=f"Книга {i} & <текст>",ad_title="Другое \"название\"" if i==2 else "",
               cover_url=f"/i/book/1/2/{i}.jpg",ads_excluded=0,ads_is_new=int(i%2==0),
               ads_new_excluded=0,ads_settings_revision=4) for i in range(1,10)]
    for seed in ["","https://tl.rulate.ru/book/7/88","🐼","second","тест"]:
        for limit in [1,2,4]:
            add("ad_block",build_ad_block(pool,seed_text=seed,limit=limit),projects=pool,seed=seed,limit=limit)
    duplicate=dict(pool[1],cover_url="/i/book/1/2/1-400400.jpg")
    for group in [[],[pool[0]], [pool[0],duplicate,pool[2]], [dict(pool[0],cover_url=""),pool[1]]]:
        add("ad_block",build_ad_block(group,seed_text="fixture"),projects=group,seed="fixture",limit=4)
    for project in [pool[0],pool[1],dict(pool[0],ads_excluded=1),dict(pool[1],ads_new_excluded=1),dict(pool[0],cover_url=""),dict(pool[0],rulate_book_id=0)]:
        for mode,minimum,require_cover in [("all",0,True),("new",0,True),("new",101,False),("unknown",0,True)]:
            add("ad_reason",ad_pool_reason(project,mode=mode,min_book_id=minimum,require_cover=require_cover),
                project=project,mode=mode,minimum=minimum,require_cover=require_cover)
    for html in ["", "<p>text</p>", "<!-- FULL_CYCLE_PROJECT_ADS_V1 -->",
                 "<!-- FULL_CYCLE_PROJECT_ADS_V1 --> erolate.org/book/1",
                 build_ad_block(pool,seed_text="fixture")[0].replace("FULL_CYCLE_PROJECT_ADS_V1","legacy")]:
        add("ad_marker",marker_env["_looks_like_ad_block"](html),html=html)
    from dataclasses import asdict
    from datetime import datetime
    from full_cycle_app.boosty.builder import build_chapter_block,build_post_plan
    from full_cycle_app.boosty.ready_text import rulate_ready_chapters
    snapshot=[
        dict(chapter_number=1,chapter_title="Пролог",chapter_html="<p>Пролог</p><p>Текст.</p><!--FULL_CYCLE_PROJECT_ADS_V1--><table><tr><td>Реклама</td></tr></table>"),
        dict(chapter_number=0,chapter_title="Глава 301",toc_order=2,chapter_html="<h2>Глава 301</h2><p>Первый</p><p>Второй &amp; 林月</p>"),
        dict(chapter_number=None,chapter_title="",toc_order=302,chapter_html="<p>Текст 🐼</p>"),
        dict(chapter_number=303,chapter_title="Глава 303",chapter_html="<script>noise</script><style>x</style><template>hidden</template><p>Текст.</p>"),
        dict(chapter_number=304,chapter_title="Глава 304",chapter_html="<h2>Глава 304</h2>"),
    ]
    for sample,start in [(snapshot,1),(snapshot,301),(snapshot,305),([snapshot[1],snapshot[1]],1),([snapshot[0]],1),([snapshot[2]],1)]:
        try:expected=rulate_ready_chapters(sample,start_chapter_index=start)
        except ValueError:err("boosty_snapshot",rows=sample,start=start)
        else:add("boosty_snapshot",expected,rows=sample,start=start)
    rows=[dict(chapter_index=i,chapter_title=f"第{i}章",translated_text=f"Глава {i}\n\nТекст {i} 🐼",
               translated_html=f"<h2>Глава {i}</h2><p>Текст {i} 🐼</p>") for i in range(1,7)]
    for row in rows+[dict(chapter_index=7,translated_text="Тело перевода.",translated_html="<h2>Глава 7. Название</h2><p>Тело <em>перевода</em>.</p>"),
               dict(chapter_index=8,translated_text="Глава 8\nПервый Второй",translated_html="<h2>Глава 8</h2><p>Первый</p><p>Второй</p>"),
               dict(chapter_index=9,translated_text="",translated_html="<h2>Глава 9</h2><p>Первый<br>Второй</p>"),
               dict(chapter_index=10,translated_text="",translated_html=""),dict(chapter_index=0)]:
        try:expected=asdict(build_chapter_block(row,project_source_id=7))
        except ValueError:err("boosty_block",row=row,source=7)
        else:add("boosty_block",expected,row=row,source=7)
    for limit,max_parts in [(90000,None),(50,None),(80,2),(90000,1),(1,None),(0,None),(90000,0)]:
        settings=dict(project_id=5,account_id=1,project_source_id=7,book_title="Книга 🐼",
            first_part_number=21,first_publish_at="2027-01-10T18:00",interval_days=2,
            access_mode="subscribers",subscription_level_id=3,char_limit=limit,max_chapters_per_part=max_parts)
        kw={**settings,"first_publish_at":datetime.fromisoformat(settings["first_publish_at"]),"chapter_rows":rows[::-1]}
        try:
            expected=[asdict(p) for p in build_post_plan(**kw)]
            for p in expected:p["scheduled_at"]=p["scheduled_at"].isoformat(timespec="minutes")
        except ValueError:err("boosty_plan",settings=settings,rows=rows[::-1])
        else:add("boosty_plan",expected,settings=settings,rows=rows[::-1])
    # Extract the pure original browser functions without importing Qt/Playwright.
    source=ROOT/"src/full_cycle_app/boosty/browser.py"
    names={"normalized_boosty_lines","boosty_tag_from_post_title","_utf16_units","_utf16_prefix","boosty_title_for_limit"}
    funcs=[n for n in ast.parse(source.read_text(encoding="utf-8")).body if isinstance(n,ast.FunctionDef) and n.name in names]
    browser={"re":re,"BoostyDomError":ValueError}
    exec(compile(ast.Module(body=funcs,type_ignores=[]),str(source),"exec"),browser)
    for title in ["Книга(12)","🐼🐼🐼(123)","Длинное название (4)","Без части",""]:
        for limit in [1,5,8,12,100]:
            try:expected=browser["boosty_title_for_limit"](title,limit)
            except ValueError:err("boosty_title",title=title,limit=limit)
            else:add("boosty_title",expected,title=title,limit=limit)
        try:expected=browser["boosty_tag_from_post_title"](title)
        except ValueError:err("boosty_tag",title=title)
        else:add("boosty_tag",expected,title=title)
    for text in ["","\nГлава\n\nДиалог\r\nКонец\n","a\u2028b\u2029c","  ","甲 🐼"]:
        add("boosty_lines",browser["normalized_boosty_lines"](text),text=text)
    from full_cycle_app.boosty.manager import canonical_boosty_post_url
    for url,slug in [("https://boosty.to/owner/posts/abcdef1234","owner"),("https://www.boosty.to/owner/posts/abcdef1234?x=1","OWNER"),
                     ("https://boosty.to/other/posts/abcdef1234","owner"),("http://boosty.to/owner/posts/abcdef1234","owner"),
                     ("https://boosty.to/owner/posts/new","owner"),("https://boosty.to:443/owner/posts/abcdef1234","owner")]:
        try:expected=canonical_boosty_post_url(url,creator_slug=slug)
        except ValueError:err("boosty_url",url=url,slug=slug)
        else:add("boosty_url",expected,url=url,slug=slug)
    titles=["Глава 301. Имя","Chapter 009","Chapter IX","Chapter Twenty One","第十二章","第302章","제5장","章12","卷 5","第七次","2024-01-12","12:34","https://example.com/12","50%","Chapter ４２","Пролог","001","第 一百二十 回","Глава четырнадцатая","Chapter １２: hi"]
    for title in titles:
        add("number",env["smart_extract_number_from_title"](title),title=title)
        for n in [1,401]:add("renumber",env["smart_replace_number_in_title"](title,n),title=title,number=n)
        for expected in [None,500]:add("normalize",normalize_translated_chapter_title(title,expected_number=expected),title=title,expected=expected)
    for titles in [
        [f"Глава {i}. Заголовок" for i in range(301,309)],
        [f"Chapter {i}. Title" for i in range(1,9)],
        [f"第{i}章 标题" for i in range(301,309)],
        ["第一章","第二章","第三章","第四章","第五章"],
        [str(i) for i in range(1,9)],
        ["第一次","第二次","第三次","第四次","第五次"],
        [f"Глава {i}. Заголовок" for i in [3,1,2,2,8,7]],
    ]:
        for indented in [False,True]:
            raw="\n".join(title+"\n"+("　" if indented else "")+("正文 текст "*90) for title in titles)
            expected=env["TxtChapterAnalyzer"](raw).analyze_potential_markers()
            # Python's candidates are a set, and ties have process-dependent order.
            expected=sorted(expected,key=lambda row:row["tuple"][1])
            add("discover",expected,text=raw)
    samples=[
        (301,"<h2>Глава 301. Имя</h2><p>Тело &amp; 中文</p>","Глава 301. Имя\nТело & 中文"),
        (4,"<html><head><title>Книга</title></head><body><h1>Chapter 4</h1><p><em>Привет</em><br/>Мир</p></body></html>","Chapter 4\nПривет Мир"),
        (8,"<p>Глава 8</p><p>Текст</p>","Глава 8\nТекст"),
        (2,"<p>Просто текст</p>","Просто текст"),
        (7,"","Глава семь. Имя\n\nТело\n\nКонец"),
        (9,"<div><h3>Глава <b>9</b></h3><p class='a b'>Тело</p></div>","Глава 9\nТело"),
        (5,"<h4>Глава 5</h4>","Глава 5"),
        (10,"<h6>Имя</h6><p>Body</p>","Имя\nBody"),
        (3,"<h2></h2><p>Глава 3</p><p>Текст</p>","Глава 3\nТекст"),
        (1,"<h2>Глава 1</h2>\n<!--comment--><p title='a &amp; b'>Текст</p>","Глава 1\nТекст"),
    ]
    for index,html,text in samples:
        add("extract",list(extract_title_and_body(index,html,text)),index=index,html=html,text=text)
        for source_title,remote in [("第301章",700),("Пролог",0),("Глава 9",-1)]:
            row=dict(chapter_index=index,chapter_title=source_title,translated_html=html,translated_text=text,rulate_chapter_id=remote)
            add("publish",prepare_chapter_for_publish(row),row=row)
    for html in ["", "<h2>Глава 301. Имя</h2><p>ГЛАВА 301: Имя!</p><p>Тело</p>",
                 "<h2>Глава 2</h2><p>Глава 2</p><p>Глава 2</p>", "<p>Тело</p>",
                 "<html><body><h1>Ёж</h1><blockquote>Еж!</blockquote><p>Конец</p></body></html>",
                 "<h1>Тема</h1><p>Разное</p><p>Тема</p>","<h2>Глава <b>2</b></h2><p></p><p>Глава 2</p><p>Текст</p>"]:
        add("deduplicate",list(remove_duplicate_leading_translated_title_html(html)),html=html)
    for text,title in [("\nГлава 1\n\nТекст","глава 1"),("  Другое\nТекст","Глава 1"),("a\r\nb",""),("Глава １\nТекст","Глава 1")]:
        add("strip",strip_leading_translated_title(text,title),text=text,title=title)
    with tempfile.TemporaryDirectory(prefix="fuul-text-publish-") as work:
        root=Path(work);out=root/"book.epub"
        text="Предисловие & текст\nГлава 301\nТекст < & >\nГлава 302\n正文"
        boundaries=[dict(line_idx=0,title="Начало / Предисловие"),dict(line_idx=1,title="Глава 301"),dict(line_idx=3,title="Глава 302")]
        add("generate",3,path=str(out),text=text,title="Книга",boundaries=boundaries,renumber=True,uuid="00000000-0000-4000-8000-000000000001")
        err("generate",path=str(root/"bad.epub"),text=text,title="Книга",boundaries=[],uuid="fixture")
        payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
        run=subprocess.run([str(a.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
        results=[json.loads(line) for line in run.stdout.splitlines()]
        failures=[]
        if len(results)!=len(cases):raise AssertionError((len(results),len(cases)))
        for (case,expected),actual in zip(cases,results):
            if case["op"]=="discover" and actual.get("ok"):actual["data"].sort(key=lambda row:row["tuple"][1])
            if actual==expected or (not expected["ok"] and not actual["ok"]):continue
            failures.append(dict(case=case,expected=expected,actual=actual))
        if out.exists():
            with zipfile.ZipFile(out) as z:
                ns={"h":"http://www.w3.org/1999/xhtml"}
                texts=[];headings=[]
                for i in [1,2,3]:
                    doc=ET.fromstring(z.read(f"OEBPS/chapter_{i}.xhtml"))
                    headings.append(doc.find(".//h:h1",ns).text)
                    texts.append([p.text for p in doc.findall(".//h:p",ns)])
                if headings!=["Начало / Предисловие","Глава 2","Глава 3"] or texts!=[["Предисловие & текст"],["Текст < & >"],["正文"]]:
                    failures.append(dict(case="TXT EPUB roundtrip",headings=headings,texts=texts))
        else:failures.append(dict(case="TXT EPUB missing"))
        report=dict(status="FAIL" if failures else "PASS",cases=len(cases)+1,expected_errors=1,failures=failures,scope="native TXT discovery without optional recognizers; publish payload and leading duplicate; escaped TXT EPUB")
        (a.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(report,ensure_ascii=True))
        if failures:raise SystemExit(1)

if __name__=="__main__":main()
