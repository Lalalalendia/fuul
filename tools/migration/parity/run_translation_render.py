"""Original Python source-owned render, contamination and media recovery."""
import argparse
import ast
from dataclasses import asdict,replace
from difflib import SequenceMatcher
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import re
from bs4 import BeautifulSoup,Comment,NavigableString

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.core import translation_units as t
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import build_translation_unit_source_bundle

def methods(file,cls,names):
    path=ROOT/"src/full_cycle_app/translation/gemini/core/worker_helpers"/file
    tree=ast.parse(path.read_text(encoding="utf-8"))
    obj=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls)
    obj.body=[n for n in obj.body if isinstance(n,ast.FunctionDef) and n.name in names]
    env=dict(BeautifulSoup=BeautifulSoup,Comment=Comment,NavigableString=NavigableString,re=re)
    exec(compile(ast.Module(body=[obj],type_ignores=[]),str(path),"exec"),env)
    return env[cls]

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser()
    p.add_argument("--candidate",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    cases=[]
    def add(op,expected_result,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=json.loads(json.dumps(expected_result,ensure_ascii=False)))))
    def err(op,**kw):cases.append((dict(op=op,**kw),dict(ok=False)))
    for a,b in [("",""),("","abc"),("tide","diet"),("diet","tide"),("abcd","abdc"),("甲乙丙","乙甲丙"),("😀a","😀b"),("a"*210+"x","a"*210+"y"),("x"+"a"*210,"y"+"a"*210),("abc"*100,"bca"*100),("a"*200+"z","z"+"a"*200),("книга"*60,"книга"*30+"рассказ"),("one two three four","two one four three")]:
        add("ratio",SequenceMatcher(None,a,b).ratio(),left=a,right=b)
    # Use the historical Python regression fixture, including observed
    # paraphrased duplicate instead of only fabricated identical strings.
    fixture=ast.parse((ROOT/"tests/test_translation_contamination_guards.py").read_text(encoding="utf-8"))
    historical={}
    for node in fixture.body:
        if isinstance(node,ast.Assign) and isinstance(node.value,ast.Constant):
            for target in node.targets:
                if isinstance(target,ast.Name) and target.id in ("LEFT_TARGET","RIGHT_TARGET"):historical[target.id]=node.value.value
    left,right=historical["LEFT_TARGET"],historical["RIGHT_TARGET"]
    similar="Эндрю посмотрел на Наташу и спокойно объяснил, что новая технология поможет цивилизации исследовать далёкие планеты."
    different="Эндрю снова обратился к Наташе, но теперь разговор касался детей Барбары, их здоровья и лекарств для семьи."
    for a,b in [(left,right),(left,left),(left,different),(similar,different),("Да.","Да."),("Верю, конечно верю!","Верю, конечно верю!"),("кивнул Жирный монах","Жирный монах кивнул"),("Он тихо произнёс эти слова","Он тихо произнёс эти слова и отвернулся"),("a "*110+"z","a "*110+"b"),("",""),("Ёж подошёл к окну. "*5,"Еж подошел к окну. "*5)]:
        for sa,sb in [("独立源文本甲","完全不同的源文本乙"),("相同的源文本","相同的源文本"),("",""),("same source text repeated at length","same source text repeated at lengtx")]:
            for short in [True,False]:
                add("contamination",t.target_contamination_suspected(a,b,sa,sb,short_spillover=short),left=a,right=b,left_source=sa,right_source=sb,short=short)
    documents=[
        "<p>  第一段 &amp; 中文 </p><p><b>第二段</b> 后文</p>",
        "<html><head><title>原文</title></head><body><h1>第一章</h1><p>正文<img src='image.png'/>后文</p><!--keep--></body></html>",
        "<p>"+("原文甲。"*125)+"</p><p>不同内容</p>",
        "<p>重复原文</p><p>重复原文</p>",
        "<p>甲</p><p>乙</p>",
    ]
    for raw in documents:
        marked,units=build_translation_unit_source_bundle(raw)
        atoms=t.build_source_atoms(units,job_id="j0",chapter_id="fixture.xhtml")
        rows=t.expected_render_domain_covers(atoms)
        def coverage(segments,missing=None):
            covered={a for segment in segments for a in segment.covers}
            return t.CoverageMap("j0",atoms,segments,[a.atom_id for a in atoms if a.atom_id not in covered] if missing is None else missing)
        good=[t.TargetSegment("j0",f"s{i}",ids,f"Перевод части {i+1} & текст") for i,ids in enumerate(rows)]
        variants=[coverage(good),coverage(good[:-1]),coverage([t.TargetSegment("j0",f"single{i}",(a.atom_id,),f"Текст {i+1}") for i,a in enumerate(atoms)])]
        if len(atoms)>1:
            variants.append(coverage([t.TargetSegment("j0","merged",tuple(a.atom_id for a in atoms),"Объединённый текст")]))
            variants.append(coverage([t.TargetSegment("j0",f"d{i}",(a.atom_id,),left if i%2==0 else right,"debt_repair") for i,a in enumerate(atoms)]))
            variants.append(coverage([t.TargetSegment("j0",f"short{i}",(a.atom_id,),"Жирный монах кивнул","debt_repair") for i,a in enumerate(atoms)]))
        if good:variants.append(coverage([replace(good[0],translation="⟦X⟧"),*good[1:]]))
        for c in variants:
            add("duplicate_debts",[asdict(d) for d in t._recovery_duplicate_debts(c)],coverage=asdict(c))
            add("render",asdict(t.build_render_plan(marked,c)),marked=marked,coverage=asdict(c))
        if good:
            err("render",marked="<p>missing marker</p>",coverage=asdict(coverage(good)))
            err("render",marked="<!-- TSEG_000000 --><p>not a text sibling</p>",coverage=asdict(coverage([])))
    Builder=methods("prompt_builder.py","PromptBuilder",{"_replace_media_with_placeholders"})
    Builder.MEDIA_PLACEHOLDER="<!-- MEDIA_{index} -->"
    builder=Builder()
    Parser=methods("response_parser.py","ResponseParser",{"_get_text_length_before","_restore_missing_media","_restore_media_from_placeholders"})
    parser=Parser();parser.prompt_builder=builder;parser.log=lambda *args:None
    media_docs=[
        "",
        "<body><p><img src='Images/a.png' alt='图'/>正文</p><p>结尾<img src='Images/b.png'/></p></body>",
        "<body><p>前文<img src='a.png'/>后文</p><div><img src='b.png'/></div></body>",
        "<p><a href='https://example.test/books/long-reference' title='原文'>链接</a> <a href='x'>短</a></p>",
        "<body><p>第一段<a href='https://example.test/very/long/reference'><b>链接</b></a></p><p><img src='one.png'/><a href='https://example.test/second/reference'>第二</a></p></body>",
        "<body><picture><source srcset='large.png'/><img src='small.png'/></picture><p>原文</p></body>",
        "<body><p><svg viewbox='0 0 10 10'><path d='M0 0'></path></svg>原文</p></body>",
    ]
    for raw in media_docs:
        content=builder._replace_media_with_placeholders(raw)
        m,l=builder._replace_media_with_placeholders(raw,return_maps=True)
        if raw:
            # Mutating mode keeps exact maps from its own pass; map-only mode
            # deliberately differs when media are nested or inside a link.
            expected={"content_with_placeholders":content,"media_map":builder.media_map,"link_map":builder.link_map}
        else:expected={"content_with_placeholders":"","media_map":{},"link_map":{}}
        add("prepare_media",expected,html=raw,maps_only=False)
        add("prepare_media",dict(content_with_placeholders=raw,media_map=m,link_map=l),html=raw,maps_only=True)
        prepared=SimpleNamespace(**expected)
        translated=content.replace("正文","Текст").replace("后文","Продолжение").replace("前文","Начало").replace("链接","Ссылка").replace("原文","Перевод").replace("第二","Вторая").replace("结尾","Конец").replace("第一段","Первый абзац")
        all_lost=re.sub(r"<!-- MEDIA_\d+ -->","",translated)
        missing_links=re.sub(r'<a id="link_\d+">(.*?)</a>',r'\1',translated,flags=re.S)
        for out in [translated,all_lost,missing_links]:
            add("restore_media",parser._restore_media_from_placeholders(out,raw,prepared_provider=prepared),html=out,prepared=expected)
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original source-owned render, difflib ratios, adjacent contamination and exact placeholder maps/restoration; no provider calls"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
