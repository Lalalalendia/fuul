"""Original matcher, versioning, frozen chapter memory and context prompt parity."""
import argparse
import ast
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.utils import chapter_context as c, translation_context as t
from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService

def version_method():
    path=ROOT/"src/full_cycle_app/translation/gemini/utils/glossary_tools.py"
    tree=ast.parse(path.read_text(encoding="utf-8"))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="ContextManager")
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="_apply_versioning")
    env={}
    exec(compile(ast.Module(body=[method],type_ignores=[]),str(path),"exec"),env)
    return env["_apply_versioning"]

def normalize_prompt(s):
    # JSON key ordering is not part of this package's model-facing contract.
    # All prose, section ordering and JSON values are compared.
    return re.sub(r"\x60\x60\x60json\n(.*?)\n\x60\x60\x60",lambda m:json.dumps(json.loads(m.group(1)),ensure_ascii=False,sort_keys=True),s,flags=re.S)

def normalize_context_prompt(value):
    # Compare prose verbatim and the two public JSON blocks semantically.
    prefix, anchor_and_docs = value.split("PREDECESSOR_SOURCE_ANCHOR JSON:\n", 1)
    anchor, documents = anchor_and_docs.split("\n\nORDERED SOURCE DOCUMENTS JSON:\n", 1)
    return [prefix, json.loads(anchor), json.loads(documents)]

def add_context_wire_cases(add, err):
    from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_source_chapter
    from full_cycle_app.translation.gemini.utils.semantic_preflight import normalize_semantic_terms
    from full_cycle_app.translation.gemini.utils.text import clean_html_content
    from full_cycle_app.translation.gemini.api.errors import ValidationFailedError
    source_path=ROOT/"src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/chapter_context_processor.py"
    tree=ast.parse(source_path.read_text(encoding="utf-8"))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="ChapterContextProcessor")
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="_salvage_complete_entries")
    method.decorator_list=[]
    env=dict(json=json,ValidationFailedError=ValidationFailedError)
    exec(compile(ast.Module(body=[method],type_ignores=[]),str(source_path),"exec"),env)
    salvage=env["_salvage_complete_entries"]
    sources=[["a.xhtml","<body><p>林月走进北冥宗。</p><p>本章完</p></body>"],
             ["part\\b.xhtml","<p>北冥宗遇见甲。</p>"],
             ["c.xhtml","<p>乙</p><p>한글</p>"]]
    upstream={"part/b.xhtml":{"chapter_path":"a.xhtml","source_hash":"abc",
        "translation_tail_hash":"def","translation_tail":"  Конец главы.  "}}
    docs=[]
    for i,(path,html) in enumerate(sources):
        path=path.replace("\\","/")
        prepared=prepare_source_chapter(html,original_path=path)
        docs.append(dict(id=f"c{i}",chapter_path=path,source_hash=prepared.source_hash,
            text="\n".join(prepared.visible_text_nodes),
            predecessor=c.normalize_predecessor_dependency(upstream.get(path))))
    add("context_documents",docs,sources=sources,predecessor=upstream)
    err("context_documents",sources=[sources[0],sources[0]],predecessor={})
    anchor={"chapter_path":"a.xhtml","source":docs[0]["text"],"translation_tail":"Конец главы."}
    add("context_anchor",anchor,documents=docs,pending=docs[1:],anchor={})
    add("context_anchor",{},documents=docs,pending=docs[:1],anchor={})
    add("context_anchor",dict(anchor,source="saved"),documents=docs[1:],pending=docs[1:],
        anchor={"chapter_path":"a.xhtml","source":"saved"})
    config=json.loads((ROOT/"src/full_cycle_app/resources/translation/internal_prompts.json").read_text(encoding="utf-8"))
    template="\n".join(config["chapter_context_extraction_prompt"])
    with patch.object(c.api_config,"internal_prompts",return_value={"chapter_context_extraction_prompt":template}):
        for pending,glossary,prior in [(docs,"",{}),(docs[1:],"Линь Юэ",anchor),(docs[:1],"Канон",{})]:
            expected=c.build_chapter_context_prompt(pending,glossary,predecessor_anchor=prior)
            add("context_prompt",normalize_context_prompt(expected),documents=pending,glossary_text=glossary,anchor=prior)
    terms=[
        {"source":"林月","suggested_ru":"Линь Юэ","kind":"character","aliases":["北冥宗","伪","林月"],"confidence":"94"},
        {"original":"北冥宗","rus":"Секта Бэймин","type":"org","confidence":101},
        {"source":"林月","suggested_ru":"Линь Юэ","confidence":0.2},
        {"source":"林月","suggested_ru":"林月"},
        {"source":"林月","suggested_ru":"한글"},
        {"source":"伪","suggested_ru":"Фальшивый"},
        {"source":"한글","suggested_ru":"Хангыль","confidence":-1},
        {"source":"甲","target":"Цзя","kind":"unknown","confidence":"nan"},
        {"source":"乙","suggested_ru":"И","note":"н"*600},
    ]
    text="林月 北冥宗 甲 乙 한글"
    for raw,source in [(terms,text),(terms,""),({"candidates":terms},text),
        ({"林月":{"rus":"Линь Юэ","kind":"person"}},text),
        ({"北冥宗":"Секта"},text),(None,text),([{"source":"x"*121,"rus":"Нет"}],"")]:
        add("semantic_terms",normalize_semantic_terms(raw,source_text=source),terms=raw,text=source)
    row={"summary":" Кратко ","active_entities":{"source_name":"林月"},"semantic_terms":terms}
    for payload in [
        {"c0":row,"c2":{"summary":"Последняя"}},
        {"contexts":{"c1":{"context":row}}},
        [{"chapterPath":"part\\b.xhtml","chapter_context":row}],
        {"data":{"results":[{"documentId":"c2","chapterContext":row,"semantic_terms":terms}]}},
        [{"summary":"positional forbidden"}],
        {"c99":row},
        {"a.xhtml":row},
        {"c0":{"context":{},"semantic_terms":terms}},
        {"c0":42,"c1":{"setting":"город"}},
    ]:
        add("context_response",c.validate_context_response(payload,docs),payload=payload,documents=docs)
    err("context_response",payload=42,documents=docs)
    raw_cases=[
        ('{"c0":{"summary":"ok"}}',False),
        ('{"c0":{"summary":"ok"},"c1":{"summary":INVALID},"c2":{"summary":"later"}}',False),
        ('{"c0":{"summary":"ok"},"c1":{"summary":',True),
        ('[{"id":"c0","summary":"ok"}]',False),
        ('```json\n{"c0":{"summary":"ok"}}\n```',False),
    ]
    for raw,partial in raw_cases:
        clean=clean_html_content(raw)
        try:
            payload=json.loads(clean)
            salvaged=partial
        except json.JSONDecodeError:
            payload=salvage(clean)
            salvaged=True
        add("context_decode",[payload,salvaged],raw=raw,partial=partial,network=False)
    for raw in ['{"c0":', '42', '[]']:
        if raw=="[]":
            add("context_decode",[[],True],raw=raw,partial=True,network=False)
        else:
            err("context_decode",raw=raw,partial=True,network=False)
    err("context_decode",raw='{"c0":{"summary":"ok"}}',partial=True,network=True)

def add_semantic_ledger_cases(add):
    from full_cycle_app.translation.gemini.utils import semantic_preflight as sp
    existing = [
        {"original":"旧","rus":"Старый","note":"","authority":"required"},
        {"original":"北冥宗","rus":"Чужая секта","note":"","authority":"advisory","scope":"global"},
    ]
    def term(s,t,k,conf,**kwargs):
        return dict(source=s,suggested_ru=t,kind=k,confidence=conf,**kwargs)
    rows = [
        {"chapter_path":"a.xhtml","context_fingerprint":"aaa","semantic_terms":[
            term("旧","Не заменять","person",1),
            term("北冥宗","Секта Бэймин","organization",0.9,note="место",aliases=["北冥"]),
            term("林月","Линь Юэ","person",0.8),term("气","Ци","concept",0.8),
            term("한글","Хангыль","person",0.9,suspicious_source=True),
            term("甲","Цзя","other",0.1)]},
        {"chapter_path":"b.xhtml","context_fingerprint":"bbb","semantic_terms":[
            term("林月","Линь Юэ","person",0.9),term("北冥宗","Северная секта","organization",0.95),
            term("气","Ци","concept",0.8),term("剑","Меч","item",0.7),
            term("乙","Бета","person",0.9),term("乙","Альфа","person",0.9)]},
    ]
    base={row["original"]:row for row in existing}
    for selected in [[],["a.xhtml"],["a.xhtml","b.xhtml"],["missing.xhtml"]]:
        for minimum in [0.65,0.9]:
            with patch.object(sp.time,"time",return_value=1.0):
                ledger=sp.build_session_canonical_ledger(rows,base,chapter_paths=selected,minimum_confidence=minimum)
            add("session_ledger",ledger,rows=rows,glossary=existing,chapters=selected,minimum=minimum,generated_at=1.0)
            add("merge_session",sp.merge_session_ledger(base,ledger),glossary=existing,ledger=ledger)
            for limit in [0,1]:
                result=sp.promote_session_ledger_to_project_glossary(existing,ledger,new_terms_limit=limit)
                add("promote_session",list(result),glossary=existing,ledger=ledger,limit=limit)
    add("merge_session",sp.merge_session_ledger(base,{}),glossary=existing,ledger={})
    add("promote_session",list(sp.promote_session_ledger_to_project_glossary(existing,{})),glossary=existing,ledger={})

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
    compact=lambda v:json.dumps(v,ensure_ascii=False,separators=(",",":"))
    for keys,nodes in [
        (["Batman","Mr. Wayne!","系统","白-手","ＡＢＣ"],["BATMAN met Mr. Wayne!","系统正常","白-手","ABC"]),
        (["Batman","白-手","cat","A+B"],["SuperBatman 白手","Cat_Cat cat!","a+b"]),
        (["北冥","北冥宗","宗","北冥宗主"],["北冥宗主 北冥宗 北冥"]),
        (["new york","York","New","new york city"],["New York City; New York and YORK"]),
        (["ＡＩ","AI","ai","猫","𠀀"],["ＡＩ AI 猫𠀀","", "猫"]),
        (["!go","go!","!go!","go"],["!go! go! !go"]),
        (["Straße","strasse","Ёж","𐐀"],["STRASSE Straße ёж 𐐨"]),
        (["Alpha Beta","Alpha"],["Alpha","Beta","Alpha Beta"]),
    ]:
        expected=sorted(GlossaryRegexService(dict.fromkeys(keys)).find_exact_matches_with_spans_in_nodes(nodes))
        add("spans",expected,keys=keys,nodes=nodes)
    base={"林月":{"rus":"Линь Юэ","note":"персонаж; мужчина","authority":"required","scope":"project"},
          "林":{"rus":"Линь","note":"type=person"},"北冥宗":{"rus":"Секта Бэймин","authority":"advisory","scope":"global"},
          "Master":"Мастер","旧名":{"rus":"Старое имя","authority":"session_canonical"},"HiddenTerm":{"rus":"Скрытый"}}
    versions={"林月":[{"scope":["a.xhtml","b.xhtml"],"override":{"rus":"Линь Юэ","note":"персонаж; женщина"}},
                    {"scope":["c.xhtml"],"override":{"rus":"Юэ","note":"персонаж; женщина"}}],
              "Master":[{"scope":["b.xhtml"],"override":{"rus":"Наставник"}}],
              "新区":[{"scope":["a.xhtml"],"override":{"rus":"Новый район","note":"локация"}}]}
    method=version_method()
    folder="fixture-output"
    for b in [base,[dict(v,original=k) if isinstance(v,dict) else {"original":k,"rus":v} for k,v in base.items()]]:
        for ch in [[],["a.xhtml"],["b.xhtml"],["a.xhtml","b.xhtml"],["a.xhtml","c.xhtml"],["a.xhtml","z.xhtml"],["z.xhtml"],["a.xhtml","a.xhtml"]]:
            ctx=SimpleNamespace(version_map=versions,output_folder=folder)
            add("version",method(ctx,b,ch),glossary=compact(b) if isinstance(b,dict) else b,versions=compact(versions),chapters=ch,folder=folder)
        add("glossary_hash",c.glossary_fingerprint(b),glossary=compact(b) if isinstance(b,dict) else b)
    for ch,limit,ordered in [(["a","b","c","d"],5000,[]),(["a","c"],30000,["a","b","c"]),(["a","b","c","d"],2500,["a","b","c","d"]),(["a","unknown","d"],0,["a","b","c","d"]),(["x\\a","x\\b"],3000,["x/a","x/b"]),([],0,[])]:
        sizes={"a":1500,"b":2300,"c":6000,"d":1,"x/a":2000,"x\\b":1500}
        add("batches",c.batch_chapter_paths_by_size(ch,sizes,limit,ordered_paths=ordered),chapters=ch,sizes=sizes,limit=limit,ordered=ordered)
    for text,limit in [(" short ",0),("😀"*300,200),("x"*100+"a"*40+"\n\n"+"Т"*180,200),("a"*300+". "+"b"*170,220),("x"*600,5),("",200)]:
        add("tail",c.bounded_translation_tail(text,limit),text=text,limit=limit)
    context={"summary":" Кратко ","pov":" третье лицо ","tone_and_register":"нейтральный","setting":"город","active_entities":[{"source_name":"林月","gender_or_grammar":"женщина","aliases":["林","林月"]}],"relationships":{"kind":"friend"},"important_events":["Событие"],"continuity_in":[],"reveal_constraints":["Не раскрывать"]}
    predecessor={"chapter_path":"part\\prior.xhtml","source_hash":"abc","translation_tail_hash":"def","translation_tail":"  Конец предыдущей главы.  "}
    glossary_hash=c.glossary_fingerprint(base)
    add("normalize",c.normalize_model_context(context),context=context)
    err("normalize",context=[])
    with patch.object(c.time,"time",return_value=1234.5):
        snapshot=c.make_snapshot(chapter_path="a.xhtml",source_hash="source",glossary_hash=glossary_hash,context=context,predecessor=predecessor,semantic_terms=[{"original":"林月","type":"person"},"drop"])
    add("snapshot",snapshot,chapter="a.xhtml",source_hash="source",glossary_hash=glossary_hash,context=context,predecessor=predecessor,semantic_terms=[{"original":"林月","type":"person"},"drop"],generated_at=1234.5)
    for snap,source,gh,pred in [(snapshot,"source",glossary_hash,predecessor),(snapshot,"changed",glossary_hash,predecessor),(snapshot,"source","changed",predecessor),(snapshot,"source",glossary_hash,dict(predecessor,translation_tail_hash="changed")),(dict(snapshot,summary="tampered"),"source",glossary_hash,predecessor),(dict(snapshot,prompt_version=4),"source",glossary_hash,predecessor),({},"source",glossary_hash,predecessor)]:
        add("current",[c.context_policy_is_current(snap,glossary_hash=gh),c.context_is_current(snap,source_hash=source,glossary_hash=gh,predecessor=pred)],snapshot=snap,source_hash=source,glossary_hash=gh,predecessor=pred)
    add("model",c.model_facing_context(snapshot),snapshot=snapshot)
    for b in [base,{"林月":{"rus":"Линь","note":"персонаж; мужчина","authority":"advisory"}},{"林月":{"rus":"Линь","note":"локация; мужчина"}},{"林月":{"rus":"Линь","note":"персонаж; женщина и мужчина"}}]:
        conflicts=c.detect_glossary_context_conflicts(context,b,chapter_path="part\\a.xhtml")
        add("conflicts",[conflicts,c.context_conflict_fingerprint(conflicts)],context=context,glossary=compact(b),chapter="part\\a.xhtml")
    snapshots={"a.xhtml":snapshot,"c.xhtml":dict(snapshot,chapter_path="c.xhtml")}
    for auth in [{"status":"READY"},{"status":"READY_WITH_WARNINGS","unresolved_target_keys":["Master"]},{"status":"FAILED"},{"status":"EMPTY_EXPECTED"},None]:
        for ch in [[],["a.xhtml"],["c.xhtml"],["a.xhtml","c.xhtml"]]:
            nodes=["林月 林 新区 北冥宗 Master 旧名","Masterful","隐藏"]
            for enabled in [True,False]:
                ctx=SimpleNamespace(global_glossary=base,glossary_authority=auth,version_map=versions,output_folder=folder,chapter_context_enabled=enabled,chapter_context_data=snapshots,regex_service=GlossaryRegexService(base))
                ctx._apply_versioning=lambda b,ch,ctx=ctx:method(ctx,b,ch)
                with patch.object(t,"_visible_text_nodes",return_value=nodes):
                    compiled=t._compile_translation_context_uncached(ctx,"unused prepared nodes",ch,advisory_limit=1)
                formatted=t.format_translation_context(compiled)
                add("compile",[compiled,normalize_prompt(formatted)],glossary=compact(base),versions=compact(versions),folder=folder,authority=auth,snapshots=snapshots,enabled=enabled,chapters=ch,nodes=nodes,cached_keys=list(base),advisory_limit=1)
    # Conflict must survive when versioning does not resolve it, and source
    # context remains read-only. Check advisory-only and no visible matches.
    for nodes,limit in [(["林月 林 北冥宗"],24),(["北冥宗"],0),(["unrelated"],-1)]:
        ctx=SimpleNamespace(global_glossary=base,glossary_authority={"status":"READY"},chapter_context_enabled=True,chapter_context_data=snapshots)
        with patch.object(t,"_visible_text_nodes",return_value=nodes):
            compiled=t._compile_translation_context_uncached(ctx,"unused",["a.xhtml"],advisory_limit=limit)
        add("compile",[compiled,normalize_prompt(t.format_translation_context(compiled))],glossary=compact(base),authority={"status":"READY"},snapshots=snapshots,enabled=True,chapters=["a.xhtml"],nodes=nodes,advisory_limit=limit)
    add_context_wire_cases(add,err)
    add_semantic_ledger_cases(add)
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if case["op"]=="compile" and received["ok"]:received["data"][1]=normalize_prompt(received["data"][1])
        if case["op"]=="context_prompt" and received["ok"]:received["data"]=normalize_context_prompt(received["data"])
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original compiled matcher, chapter versions, snapshot and context authority; supplied visible nodes; JSON prompt order normalized"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
