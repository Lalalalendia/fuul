"""Actual Python source/target snapshot, markers, atoms and request budgets."""
import argparse
import ast
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
import re
from types import SimpleNamespace
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.utils import source_units as s
from full_cycle_app.translation.gemini.core import prepared_chapter as p
from full_cycle_app.translation.gemini.core import translation_units as t
from full_cycle_app.translation.gemini.core.worker_helpers import translation_completeness as c
from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError

def packing_oracle():
    path=ROOT/"src/full_cycle_app/translation/gemini/core/request_packing.py"
    tree=ast.parse(path.read_text(encoding="utf-8"))
    names={"WorkItem","RequestPack","PackingBudget","split_request_pack","fair_worker_claim_limit","debt_scope_hash","debt_work_item","work_value","pack_work_items"}
    env=dict(dataclass=dataclass,field=field,hashlib=hashlib,json=json,math=math,ProvenanceConflictError=ProvenanceConflictError)
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]+[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(path),"exec"),env)
    return env

def prompt_oracle():
    path=ROOT/"src/full_cycle_app/translation/gemini/core/worker_helpers/prompt_builder.py"
    tree=ast.parse(path.read_text(encoding="utf-8"))
    cls=next(node for node in tree.body if isinstance(node,ast.ClassDef)
             and any(isinstance(m,ast.FunctionDef) and m.name=="prepare_translation_units_for_api" for m in node.body))
    names={"_build_unit_style_guidance","_render_domain_rows","_serialize_render_domain_contract",
           "_inject_render_domain_contract","prepare_translation_units_for_api"}
    cls.body=[node for node in cls.body if isinstance(node,ast.FunctionDef) and node.name in names]
    cfg=json.loads((ROOT/"src/full_cycle_app/resources/translation/internal_prompts.json").read_text(encoding="utf-8"))
    env=dict(re=re,json=json,api_config=SimpleNamespace(internal_prompts=lambda:cfg),
        TokenCounter=lambda:SimpleNamespace(estimate_tokens=lambda _:0),
        build_source_atoms=t.build_source_atoms,build_semantic_groups=t.build_semantic_groups,
        expected_render_domain_rows=t.expected_render_domain_rows,
        serialize_source_atoms_for_prompt=t.serialize_source_atoms_for_prompt)
    module=ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0),cls],type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),str(path),"exec"),env)
    return env[cls.name]()

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    env=packing_oracle();cases=[]
    def add(op,expected,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=json.loads(json.dumps(expected,ensure_ascii=False)))))
    def err(op,**kw):cases.append((dict(op=op,**kw),dict(ok=False)))
    for text in ["","短句。","a"*481,"😀"*965,"甲。乙！丙？"*130,"abc def. xyz! "*130,"a"*250+"\n\n"+"b"*480," "*500+"正文"]:
        for cap in [1,17,480]:
            add("split",s.split_source_text_node(text,cap),text=text,cap=cap)
    err("split",text="x",cap=0)
    for text in ["本章完","（本章完）","１０１ｋａｎｓｈｕ．ｃｏｍ","101◆kanshu.com","记住本站，最新章节","他说这个网站是101kanshu.com，然后离开了。","温馨提示：","溫馨提示","下一章","下一章：第302章","next chapter: new","第302章 新章","第302章是一个普通标题","剧情中他说下一章","&nbsp;本章完","最新小说"+"x"*300,"普通正文",""]:
        add("classify",s.classify_source_text(text),text=text)
        add("hint",s.is_source_tail_boilerplate_text(text),text=text)
        for current,next_title in [(301,""),(None,"第302章 新章")]:
            add("next",s.is_source_next_chapter_tail_text(text,current,next_title),text=text,current=current,next=next_title)
    documents=[
        "",
        "<p>第一段</p><p>第二段 &amp; 中文</p>",
        "<html><head><title>第301章 名称</title><style>hidden</style></head><body><h1>第301章 名称</h1><p>正文 <em>强调</em> 后文。</p><!--comment--><p>101kanshu.com</p><p>本章完</p><p>温馨提示：</p></body></html>",
        "<body><h1>Глава 301</h1><p>故事</p><p>第302章 新章</p><p>不属于当前章节</p></body>",
        "<body><h2>第301章</h2><p>他提到101kanshu.com，然后走了。</p><script>hidden</script><p>温馨提示：</p><p>继续故事</p></body>",
        "<div><p>前文 <b>中</b> 后文</p><p>甲 &lt; 乙 &amp; 丙</p><p>Привет 😀</p></div>",
        "<h1>Глава 301</h1><p>正文"+("长句子。"*130)+"</p><p>下一章：第302章</p><p>tail</p>",
        "<p>Русский текст</p><p>Остаток 中文 𠀀</p><p><em>А</em><br/> Б</p>",
        "<p>正文</p><p>本章完</p>",
        "<h1>Глава 301</h1><p>正文</p><h2>Следующая сцена</h2><p>tail</p>",
    ]
    for html in documents:
        for path,next_title in [("chapter_301.xhtml",""),("part/chapter_301.xhtml","Следующая сцена")]:
            add("nodes",s.classify_source_text_nodes(html,path,None,next_title),html=html,path=path,next=next_title)
            snap=s.build_source_snapshot("doc",html,current_chapter_path=path,next_chapter_title=next_title)
            add("snapshot",snap,document="doc",html=html,path=path,next=next_title)
            add("strip",s.strip_nontranslatable_source_units(html,current_chapter_path=path,next_chapter_title=next_title,return_decisions=True),html=html,path=path,next=next_title)
        for doc in ["","fixed"]:
            p.clear_prepared_chapter_cache()
            add("prepare_source",asdict(p.prepare_source_chapter(html,document_id=doc or None,original_path="chapter_301.xhtml")),html=html,document=doc,path="chapter_301.xhtml")
        durable=s.build_source_units("durable",html,current_chapter_path="chapter_301.xhtml")
        p.clear_prepared_chapter_cache()
        with patch.object(p,"build_source_snapshot",side_effect=AssertionError("durable rebuild must not parse HTML")):
            expected=asdict(p.prepare_source_chapter(html,document_id="durable",original_path="chapter_301.xhtml",source_units=durable))
        add("prepare_source",expected,html=html,document="durable",path="chapter_301.xhtml",durable=durable)
        add("prepare_target",asdict(p.prepare_target_snapshot(html)),html=html)
        marked,units=c.build_translation_unit_source_bundle(html)
        add("provider",[marked,units],html=html)
        ids=[f"doc:{i:06d}" for i in range(len(units))]
        expected=t.build_source_atoms(units,job_id="j1",chapter_id="chapter_301.xhtml",source_unit_ids=ids)
        add("atoms",[asdict(a) for a in expected],units=units,job="j1",chapter="chapter_301.xhtml",ids=ids)
        atoms=[asdict(a) for a in expected]
        add("domains",t.expected_render_domain_rows(expected),atoms=atoms)
        for ma,mc in [(8,1400),(2,480),(1,30)]:
            groups=t.build_semantic_groups(expected,ma,mc)
            add("groups",[asdict(g) for g in groups],atoms=atoms,max_atoms=ma,max_chars=mc)
            for include_job in [True,False]:
                add("serialize",t.serialize_source_atoms_for_prompt(expected,groups,include_job_id=include_job),atoms=atoms,groups=[asdict(g) for g in groups],include_job=include_job)
    # Execute frozen Python text helpers directly, including exact raw slices.
    emergency_path=ROOT/"src/full_cycle_app/translation/gemini/utils/text.py"
    emergency_ast=ast.parse(emergency_path.read_text(encoding="utf-8"))
    emergency_names={"brute_force_split","_find_best_split_point","process_body_tag","_mask_non_body_markup_for_search"}
    emergency_env=dict(re=re,COMMENT_PATTERN=re.compile(r'<!--[\s\S]*?-->'))
    emergency_nodes=[node for node in emergency_ast.body if isinstance(node,ast.FunctionDef) and node.name in emergency_names]
    exec(compile(ast.Module(body=emergency_nodes,type_ignores=[]),str(emergency_path),"exec"),emergency_env)
    for html in ["", "甲", "甲😀乙丙", "<BODY class='x'>甲😀乙丙</BODY>", "<body>"+("甲"*499)+"</body>",
                 "<body>"+("甲"*500)+"</body>", "<body><p>"+("甲"*300)+"</p><p>"+("乙"*300)+"</p></body>",
                 "<body>"+("a"*280)+"<br /> <BR/>"+("b"*280)+"</body>",
                 "<body>"+("a"*280)+"</div>"+("b"*280)+"</body>",
                 "<body>"+("a"*280)+"<br>"+("b"*280)+"</body>",
                 "<body>"+("a"*280)+". "+("b"*280)+"</body>",
                 "<body>"+("a"*280)+" "+("b"*280)+"</body>"]:
        add("emergency_split",emergency_env["brute_force_split"](html),html=html)
    for html in ["", "<p>А</p>", "<BODY class='x'>  Привет  </BODY>",
                 "<!-- <body>fake</body> --><body>А</body>",
                 "<script>'<body>fake</body>'</script><body>Б</body>",
                 "<style>body:after{content:'<body>x</body>'}</style><body>В</body>",
                 "<body>А</body >tail", "<body>no closing", "<bodyguard>not a tag</body>"]:
        add("emergency_body",emergency_env["process_body_tag"](html),html=html)
    split_documents=[
        "<body><p>甲</p><p>乙</p><p>丙</p><p>丁</p></body>",
        "<div><section><p>前文。</p><p>第二句。</p><p>后文。</p></section></div>",
        "<body><div><p>"+("甲。"*360)+"</p></div></body>",
        "<body><p>甲 <em>乙</em> 丙</p><p>第二段</p></body>",
        "<body><p>短句</p></body>",
    ]
    for html in split_documents:
        for target in (1,2,4):
            expected=c.split_html_for_unit_target(html,target)
            add("dom_split_units",expected,html=html,target=target)
            if expected:
                left,right,path=expected
                add("dom_merge",c.merge_retry_translations(left,right,path),left=left,right=right,merge_path=path)
        for ratio in (0.25,0.5,0.75):
            expected=c.split_html_for_retry(html,ratio)
            add("dom_split_ratio",expected,html=html,ratio=ratio)
            if expected:
                left,right,path=expected
                add("dom_merge",c.merge_retry_translations(left,right,path),left=left,right=right,merge_path=path)
    builder=prompt_oracle()
    for html in documents[1:5]:
        _,units=c.build_translation_unit_source_bundle(html)
        atoms=t.build_source_atoms(units,job_id="j1",chapter_id="chapter_301.xhtml")
        for custom in ("", "# Style\nЛитературный стиль\nJSON output\n{source_atoms}\n# Формат",
                       "Длинная строка "+("😀"*5200), "# Цель\nТочная передача деталей"):
            builder.custom_prompt=custom
            builder._build_translation_context=lambda *_:"甲 = А\nГлоссарий"
            expected=builder.prepare_translation_units_for_api(html,units,["chapter_301.xhtml"],job_id="j1")[0]
            add("coverage_prompt",expected,atoms=[asdict(a) for a in atoms],job="j1",
                custom=custom,glossary="甲 = А\nГлоссарий")
    err("atoms",units=[{"unit_id":"000000","source_text":"甲"}],job="j",chapter="c",ids=[])
    multi=[t.SourceAtom("a","0","甲",0,render_domain_id="p:0"),t.SourceAtom("b","0","乙",0,render_domain_id=""),t.SourceAtom("b","1","丙",1,render_domain_id="")]
    groups=t.build_semantic_groups(multi[:1])+t.build_semantic_groups(multi[1:])
    add("serialize",t.serialize_source_atoms_for_prompt(multi,groups,include_job_id=True),atoms=[asdict(x) for x in multi],groups=[asdict(x) for x in groups],include_job=True)
    for src,dst in [("正文","— …"),("正文","Русский"),("",""),("……","!"),("文字","中文"),("A","123"),("A","😀"),("A","")]:
        add("meaningful",[t.has_meaningful_translation_text(dst),c.is_translation_unit_meaningful(src,dst)],text=src,target=dst)
    for hard,instances,active in [(1,1,1),(24,4,8),(24,4,1),(24,4,0),(0,0,-1),(2,6,40),(24,3,7)]:
        add("fair",env["fair_worker_claim_limit"](hard,instances,active),hard=hard,instances=instances,active=active)
    items=[]
    for i,kind in enumerate(["missing","alignment","missing","missing","alignment","other","missing"]):
        payload={"atom_ids":[str(n) for n in range(i+1)],"source_texts":["甲"*120]*(i+1),"current_translation":"Текст"*30,"missing_window_expanded":i==3}
        add("scope_hash",env["debt_scope_hash"]("p","j","c",payload),parent="p",job="j",chapter="c",payload=payload)
        row=dict(debt_id=f"d{i}",debt_kind=kind,job_id=f"j{i}",parent_task_id="p",chapter_path="c",payload=payload,closes_parent=i==2,created_at=100+i*30)
        if i%2:row["source_chars"]=500+i*10
        expected=env["debt_work_item"](row,1000.0)
        items.append(expected)
        add("debt",asdict(expected),row=row,now=1000.0)
        err("debt",row=dict(row,payload=dict(payload,scope_hash="corrupted")),now=1000.0)
    for budget in [env["PackingBudget"](),env["PackingBudget"](max_jobs=2,max_source_chars=1000,max_expected_output_chars=2500,max_atoms=6),env["PackingBudget"](max_jobs=1,max_atoms=0)]:
        packs=env["pack_work_items"](items,budget,pack_prefix="repair")
        add("pack",[asdict(x) for x in packs],items=[asdict(x) for x in items],budget=asdict(budget),prefix="repair")
        for pack in packs:
            add("split_pack",[asdict(x) for x in env["split_request_pack"](pack,left_suffix="left",right_suffix="right")],pack=asdict(pack),left="left",right="right")
    raw="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=raw,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"source/target slots and immutable IDs, noise/tail policy, provider markers, render-domain atoms and durable debt packing"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
