"""Headless parity for actual glossary/discovery/prompt Python contracts."""
import argparse
import ast
import json
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.utils import glossary_discovery as g, glossary_enforcement as e

def source_tree(relative):
    path=ROOT/"src/full_cycle_app/translation/gemini"/relative
    return path,ast.parse(path.read_text(encoding="utf-8"))
def compile_nodes(path,nodes,env):
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),"exec"),env)
def oracle():
    env=dict(re=re,json=json)
    p,t=source_tree("utils/text.py")
    compile_nodes(p,[n for n in t.body if isinstance(n,ast.FunctionDef) and n.name=="safe_format"],env)
    p,t=source_tree("utils/glossary_tools.py")
    compile_nodes(p,[n for n in t.body if isinstance(n,ast.ClassDef) and n.name=="GlossaryAggregator"],env)
    config=json.loads((ROOT/"src/full_cycle_app/resources/translation/internal_prompts.json").read_text(encoding="utf-8"))
    default="MODE:{mode}\nGLOSSARY:{glossary}\n{text}\nEXAMPLES:{examples}"
    env.update(api_config=SimpleNamespace(internal_prompts=lambda:config,default_glossary_prompt=lambda:default),
               select_known_non_terms_for_source=g.select_known_non_terms_for_source,
               select_known_glossary_terms_for_source=g.select_known_glossary_terms_for_source)
    p,t=source_tree("core/worker_helpers/prompt_builder.py")
    cls=next(n for n in t.body if isinstance(n,ast.ClassDef) and n.name=="PromptBuilder")
    names={"__init__","_detect_prompt_context_warnings","_load_glossary_context","prepare_for_glossary_discovery","prepare_for_glossary_generation"}
    cls.body=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names]
    compile_nodes(p,[cls],env)
    return env,default

def add_raw_cases(add, err):
    # Execute the frozen RawTextProcessor with a recorded API response.
    import asyncio
    from full_cycle_app.translation.gemini.utils.text import clean_html_content, safe_format
    class Partial(Exception):
        def __init__(self, text, network):
            self.partial_text=text
            self.is_network_partial=network
            self.reason="fixture"
    path,tree=source_tree("core/worker_helpers/taskers/raw_text_processor.py")
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="RawTextProcessor")
    env=dict(BaseTaskProcessor=object,ValidationFailedError=ValueError,
             PartialGenerationError=Partial,clean_html_content=clean_html_content,safe_format=safe_format)
    compile_nodes(path,[cls],env)
    async def execute(raw,partial,network,source,custom):
        seen={}
        async def api(prompt,log,use_stream=True,allow_incomplete=False):
            seen["prompt"]=prompt
            assert allow_incomplete
            if partial:
                raise Partial(raw,network)
            return raw
        builder=SimpleNamespace(system_instruction="system")
        processor=env["RawTextProcessor"]()
        processor.worker=SimpleNamespace(api_key="fixture",prompt_builder=builder,
            api_handler_instance=SimpleNamespace(execute_api_call=api),_post_event=lambda *_:None)
        result=await processor.execute(("id",["raw_text_translation",source,custom]))
        assert result[1] and result[2]=="SUCCESS"
        assert builder.system_instruction is None
        return seen["prompt"],result[0][1]
    fence=chr(96)*3
    for raw,partial,network in [
        ("Простой текст",False,False),
        ("<html><body><p>Перевод</p></body></html>",False,False),
        (fence+"html\n<p>Перевод</p>\n"+fence,False,False),
        ("<p>Готово</p><p>Обрыв",True,False),
        ("<p>Готово</p>",True,True),
        ("Обрыв без абзаца",True,False),
        ("",False,False),("",True,False),
        (fence+"html\n<p>Готово</p><p>Обрыв",True,False),
        ("<p>Первый</p><p>Второй</p>хвост",True,False),
    ]:
        try:
            _,out=asyncio.run(execute(raw,partial,network,"林月","Переведи: {text}"))
        except (Partial,ValueError):
            err("raw_response",text=raw,partial=partial,network_partial=network)
        else:
            add("raw_response",out,text=raw,partial=partial,network_partial=network)
    for source,custom in [("林月","Переведи: {text}"),("<p>甲</p>","Только текст"),
        ("line 1\nline 2","{text}\n{text}"),("林月","<suppress_text_injection/>Инструкция")]:
        prompt,_=asyncio.run(execute("Ответ",False,False,source,custom))
        add("raw_prompt",prompt,text=source,task_prompt=custom,default_prompt="unused",glossary_text="unused")

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser()
    p.add_argument("--candidate",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    env,default=oracle()
    cases=[]
    def add(op,expected_result,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=json.loads(json.dumps(expected_result,ensure_ascii=False)))))
    def err(op,**kw):cases.append((dict(op=op,**kw),dict(ok=False)))
    compact=lambda v:json.dumps(v,ensure_ascii=False,separators=(",",":"))
    for s in ["  ＡＢＣ  ","Straße","МАСТЕР","Ёж","ΟΣ","𐐀","İ","北冥","　林　","ﬃ","Ⅳ","가","𝐀","𝑩",""]:
        add("key",g.normalize_source_key(s),original=s)
    for text,key in [("The Alchemy Master","master"),("The masterful one","master"),("ＡＩ and AI","AI"),("北冥宗 北冥","北冥"),("北，冥","北冥"),("Shannaro!","shannaro!"),("a-b","a"),("Cat_Cat","cat"),("Straße","STRASSE"),("École","école"),("A＋B","A+B"),("这是猫","猫"),("x123","123"),("123!","123")]:
        add("contains",g._contains_exact_source_key(text,key),text=text,original=key)
    documents=[{"chapter":"301.xhtml","text":"😀 林月走进北冥宗。 The Master met AI. 不要。"},
               {"chapter":"302.xhtml","text":"北冥宗和神剑。林月说：走。 MASTER. ＡＩ。"}]
    glossary=[{"original":"Master","rus":"Мастер","note":"type=person"},{"original":"林月","rus":"Линь Юэ","authority":"required"},{"original":"北冥宗","rus":"Секта Бэймин","authority":"advisory"},{"original":"ＡＩ","rus":"ИИ"},{"original":"AI","rus":"Искусственный интеллект"},{"original":"missing","rus":"Отсутствует"}]
    non_terms=["不要","masterful","MASTER","ＡＩ","AI","走","missing"]
    add("known_terms",g.select_known_glossary_terms_for_source(glossary,documents),glossary=glossary,documents=documents)
    add("known_non_terms",g.select_known_non_terms_for_source(non_terms,documents),non_terms=non_terms,documents=documents)
    payload={
        "神剑":{"type":"item","evidence":"北冥宗和神剑。"},
        "林月":{"entity_type":"person","evidence":"林月走进北冥宗。"},
        "北冥宗":{"type":"organization","evidence":"林月走进北冥宗。"},
        "Master":{"type":"title","evidence":"The Master met AI."},
        "不要":{"type":"other","evidence":"不要。"},
        " nonexistent":{"type":"item","evidence":"fake"},
        "no type":{"evidence":"no type"},
        "wrong":"x",
        "bad key":{"type":"item","evidence":"different"},
        "fake":{"type":"person","evidence":"fake"},
        "no evidence":{"type":"item"},
    }
    valid,rejected=g.validate_discovery_candidates(payload,documents)
    add("discover",(valid,rejected),payload=compact(payload),documents=documents)
    err("discover",payload="[]",documents=documents)
    err("discover",payload="{broken",documents=documents)
    valid[0]["additional_evidence"]=[{"type":"item","evidence":" 第一条 ","chapter_path":"a"},{"type":"item","evidence":"第二条","chapter_path":"b"},{"type":"item","evidence":"第三条","chapter_path":"c"}]
    add("target",g.build_canonization_target(valid),candidates=valid)
    add("partition",g.partition_canonization_candidates(valid,glossary,non_terms),candidates=valid,glossary=glossary,non_terms=non_terms)
    for mode in ["supplement","update","accumulate"]:
        for limit in [0,1,2,-1]:
            add("select",g.select_canonization_candidates(valid,glossary,mode,limit,non_terms),candidates=valid,glossary=glossary,mode=mode,limit=limit,non_terms=non_terms)
    decisions={"北冥宗":{"rus":"Секта Бэймин","note":"орден — клан"},"神剑":{"translation":"Божественный меч","note":None},"林月":{"rus":"Lin Yue","note":"персонаж"},"Master":{"rus":"Master"},"不要":{"rus":" ","note":"рус"},"unknown":{"rus":"Чужой"}}
    for force in [False,True]:
        add("canonize",g.validate_canonization_result(decisions,valid,force),payload=compact(decisions),candidates=valid,force=force)
    err("canonize",payload="null",candidates=valid)
    initial=[{"original":" A ","rus":"Первый"},{"original":"a","rus":"Повтор"},{"original":"北冥","rus":"Бэймин"},{"rus":"без ключа"}]
    db=[{"original":"a","rus":"Новый"},{"original":"Ｂ","rus":"Б"},{"original":"北冥","rus":"Старый"},{"original":"new","rus":"Новый"}]
    for mode in ["supplement","update","accumulate","unknown"]:
        add("merge",env["GlossaryAggregator"](initial,mode).merge(db),initial=initial,glossary=db,mode=mode)
    for s in ["strict"," HARD ","exact","required","family","morphological","morphology","soft","preferred","flexible","unknown",""]:
        add("normalize_enforcement",e.normalize_enforcement(s),text=s)
    for note in ["type=person","имя; Type = alias","type=rank","other","axtype=person","type=CONCEPT; x"]:
        add("note_kind",e.note_kind(note),text=note)
    bindings=[
        {"original":"林月","note":"type=person"},
        {"original":"剑","note":"type=technique"},
        {"original":"精铁","note":"редкий металл"},
        {"original":"天盟","note":""},
        {"original":"普通","provenance":{"source":"semantic_preflight","semantic_kind":"concept"}},
        {"original":"地名","note":"type=other","enforcement":"hard"},
        {"original":"名","note":"type=person","provenance":{"enforcement_class":"soft"}},
        {"original":"обычный","note":""},
    ]
    for binding in bindings:
        original=binding["original"];note=binding.get("note","");provenance=binding.get("provenance",{});explicit=binding.get("enforcement","")
        add("infer",e.infer_enforcement(original,"",note,provenance,explicit=explicit),original=original,note=note,provenance=provenance,explicit=explicit)
        for count,conf in [(0,.9),(1,.64),(1,.65),(1,.9),(2,.75),(2,.4)]:
            add("promotion",e.semantic_promotion_eligible(binding,evidence_count=count,confidence=conf),binding=binding,evidence_count=count,confidence=conf)
    for tpl,values in [
        ("Literal {json} and {text}",{"text":"原文","glossary":"词汇"}),
        ("{text} <suppress_glossary_injection/>",{"text":"正文","glossary":"不要"}),
        ("A\n",{"text":"Текст","empty":None}),
        ("{text}",{"text":"{glossary}","glossary":"terms"}),
        ("",{"text":"ignored"}),
        ("{text} {text}",{"text":"X","flag":True}),
        ("{text}<suppress_text_injection/>",{"text":"do not replace"}),
    ]:
        add("format",env["safe_format"](tpl,**values),template=tpl,args=compact(values))
    for status in ["","COMPLETED","NOT_APPLICABLE","UNAVAILABLE","FAILED"]:
        builder=env["PromptBuilder"]("林月 北冥宗 神剑",None,False,{"status":status})
        add("warnings",builder._detect_prompt_context_warnings("林月走。","神剑"),template=builder.custom_prompt,text="林月走。",glossary_text="神剑",status=status)
    for mode in ["supplement","update","accumulate"]:
        for system in [True,False]:
            settings={"glossary_merge_mode":mode,"reference_glossary_list":initial,"effective_non_terms":non_terms,"system_instruction":"system"}
            manager=SimpleNamespace(fetch_and_clean_glossary=lambda mode:glossary)
            context=SimpleNamespace(format_glossary_for_ai_generation=lambda **kw:('{"林月":"Линь Юэ"}',1))
            builder=env["PromptBuilder"]("",context,system)
            add("discovery_prompt",builder.prepare_for_glossary_discovery(documents,settings,manager),documents_json=compact(documents),settings=settings,glossary=glossary,system=system)
            for canon in [False,True]:
                gs=dict(settings,glossary_runtime_mode="canonization" if canon else "",send_notes_in_sequence=system)
                for text in ["中文 한국어 日本語","English text"]:
                    add("generation_prompt",builder.prepare_for_glossary_generation(text,gs,manager),text=text,settings=gs,glossary=glossary,default_prompt=default,formatted='{"林月":"Линь Юэ"}',filtered_count=1,system=system)
    err("discovery_prompt",documents_json="{}",settings={},glossary=[])

    # Direct comparison of the original processor's clean/salvage boundary.
    pth,tree=source_tree("core/worker_helpers/taskers/glossary_batch_processor.py")
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="GlossaryBatchProcessor")
    salvage=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="_salvage_complete_json_entries")
    actual_env={"json":json,"ValidationFailedError":ValueError,"re":re}
    compile_nodes(pth,[salvage],actual_env)
    pth,tree=source_tree("utils/text.py")
    compile_nodes(pth,[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="clean_html_content"],actual_env)
    for raw,partial,network in [
        ('{}',False,False), ('{}',True,False),
        ('{"林月":{"type":"person"},"神剑":{"evidence":"未完成',False,False),
        ('{"B":1,"A":[2,3],"B":4,"C":',True,False),
        ('{"A":{"x":[1,2]},"B":false,',False,False),
        ('{"A":"引号\\\"","B":',True,False),
        ('前言\n'+chr(96)*3+'json\n{"A":1}\n'+chr(96)*3,False,False),
        (chr(96)*3+'json\n{"A":1,"B":',True,False),
        ('{"A":1}',True,True), ('[]',False,False),
        ('{"A":',True,False), ('',True,False), ('text',False,False),
        ('{"A":1,"B":2}',True,False),
    ]:
        args_case=dict(text=raw,partial=partial,network_partial=network)
        try:
            if network: raise ValueError("network partial")
            clean=actual_env["clean_html_content"](raw)
            try:
                result=json.loads(clean)
            except json.JSONDecodeError:
                result=actual_env["_salvage_complete_json_entries"](None,clean,"fixture")
                partial=True
            if not isinstance(result,dict): raise ValueError("not object")
            add("decode_reply",(list(result.items()),partial),**args_case)
        except ValueError:
            err("decode_reply",**args_case)
    from bs4 import BeautifulSoup
    for html in ["<body><p> 林月 </p><p>神剑</p></body>","<body>A<b>B</b> C<!--hidden--><script>hidden</script></body>",
                 "<p>无 body</p>","<html><head><title>标题</title></head><body>天&amp;地</body></html>"]:
        soup=BeautifulSoup(html,"html.parser")
        add("visible_source",soup.body.get_text(separator="\n",strip=True) if soup.body else html,text=html)
    pth,tree=source_tree("core/queue/glossary.py")
    actual_env={"_MAX_CANONIZATION_EVIDENCE":3}
    compile_nodes(pth,[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="_merge_candidate_evidence"],actual_env)
    rows=[({"original":"林月","type":"person","chapter_path":"a","evidence":"林月说。"},False),
          ({"original":"林月","type":"person","chapter_path":"a","evidence":"林月走。"},True),
          ({"original":"林月","type":"person","chapter_path":"b","evidence":"林月来。"},False),
          ({"original":"林月","type":"person","chapter_path":"c","evidence":"林月去。"},False)]
    for occurrences in [rows[:1],rows[:2],rows[:3],rows,rows[:1]+rows[:1]+rows[2:],rows[:1]+[({"chapter_path":"b","evidence":""},True)]]:
        add("merge_occurrences",actual_env["_merge_candidate_evidence"](occurrences),occurrences=occurrences)

    # Execute the original fixed-profile filter and real formatter (not a stub).
    from full_cycle_app.translation.gemini.utils.language_tools import SmartGlossaryFilter
    pth,tree=source_tree("utils/glossary_tools.py")
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="ContextManager")
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="format_glossary_for_ai_generation")
    actual_env={"json":json,"re":re,"SmartGlossaryFilter":SmartGlossaryFilter}
    compile_nodes(pth,[method],actual_env)
    formatter=actual_env["format_glossary_for_ai_generation"]
    reference=[
        {"original":"北冥宗","rus":"Секта Бэймин","note":"место"},
        {"original":"北冥","rus":"Бэймин","authority":"advisory","scope":"other","note":"чужой проект"},
        {"original":"北，冥宗","rus":"Секта"},
        {"original":"林月","rus":"林月"},
        {"original":"神剑","rus":"Божественный меч"},
        {"original":"Shadow Master","rus":"Мастер тени"},
        {"original":"Master","rus":"Мастер"},
        {"original":"dragons","rus":"Драконы"},
        {"original":"Silver Knight","rus":"Рыцарь"},
        {"original":"Star Blade","rus":"Клинок"},
        {"original":"AI+","rus":"ИИ"},
        {"original":"Missing","rus":"Нет"},
    ]
    for text in ["北，冥宗见林月和神剑。","北冥宗 Shadow Master","Shadow Master and dragon",
                 "Knight Silver","Silver Knigth","Star Blad","ＡＩ+","nothing relevant",""]:
        for notes in [True,False]:
            for mode in ["supplement","update"]:
                settings={"send_notes_in_sequence":notes,"glossary_merge_mode":mode}
                result=formatter(None,reference,text,notes,settings)
                add("reference_format",result,text=text,settings=settings,glossary=reference)

    add_raw_cases(add,err)
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original evidence, ordered canonization, enforcement/semantic promotion, glossary merge and embedded original prompt builders; no API calls"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
