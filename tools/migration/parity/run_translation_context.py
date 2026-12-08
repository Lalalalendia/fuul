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
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if case["op"]=="compile" and received["ok"]:received["data"][1]=normalize_prompt(received["data"][1])
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original compiled matcher, chapter versions, snapshot and context authority; supplied visible nodes; JSON prompt order normalized"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
