"""Original repair prompt/response, salvage and quota-runway comparison."""
import argparse
import ast
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from full_cycle_app.translation.gemini.core import translation_units as units
from full_cycle_app.translation.gemini.core.translation_text_salvage import detect_markup_leak, salvage_translation_text
from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError

def oracle():
    path = ROOT / "src/full_cycle_app/translation/gemini/core/request_packing.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"WorkItem","RequestPack","PackingBudget","debt_scope_hash","debt_work_item",
             "work_value","pack_work_items","build_debt_pack_prompt","_decode_json_line",
             "_decode_json_sequence","_normalized_repair_guard_text","_repair_candidate_fingerprint",
             "repair_error_reason","_decorate_repair_error","_repair_copies_neighbor_target",
             "_accepted_debt_text","_reject_cross_debt_contamination","parse_debt_pack_response",
             "estimated_repair_runway"}
    env = dict(dataclass=dataclass,field=field,hashlib=hashlib,json=json,math=math,re=re,
               SequenceMatcher=SequenceMatcher,ProvenanceConflictError=ProvenanceConflictError,
               detect_markup_leak=detect_markup_leak,salvage_translation_text=salvage_translation_text,
               has_meaningful_translation_text=units.has_meaningful_translation_text,
               target_contamination_suspected=units.target_contamination_suspected)
    nodes = [ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]
    nodes += [n for n in tree.body if
        (isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in names) or
        (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="_REPAIR_CANDIDATE_FP_RE" for t in n.targets))]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(path),"exec"),env)
    return env

def cases(env):
    def row(id,kind,expanded=False,same=False):
        source = ["甲说话", "乙继续"] if id=="a" or same else ["不同的原文", "另一句话"]
        payload = dict(atom_ids=["000001","000002"],source_texts=source,
                       render_domain_ids=["d1","d2"],current_translation="Старый текст",
                       left_context="邻居来源",left_target_context="Жирный монах кивнул")
        if expanded: payload["missing_window_expanded"]=True
        return dict(debt_id=id,debt_kind=kind,parent_task_id=id,job_id=id,
                    chapter_path=id,payload=payload,created_at=1)
    def item(id, segments):
        return dict(debt_id=id,segments=segments)
    def seg(covers,text):
        return dict(covers=covers,translation=text)
    a = item("a",[seg("000001","Первый текст"),seg(["000002"],"Второй текст")])
    b = item("b",[seg(["000001"],"Другой текст"),seg(["000002"],"Следующее предложение")])
    repeated = "Герой долго смотрел в окно и размышлял о будущем своего города и близких друзей."
    for kind in ("missing","alignment","completeness"):
        for expanded in (False,True):
            for same in (False,True):
                work = [env["debt_work_item"](row(id,kind,expanded,same),100) for id in ("a","b")]
                pack = env["pack_work_items"](work,env["PackingBudget"]())[0]
                data=asdict(pack)
                yield dict(op="prompt",pack=data,style="Стиль\nкниги",glossary="甲 = А"), env["build_debt_pack_prompt"](pack,"甲 = А","Стиль\nкниги")
                dump=lambda v:json.dumps(v,ensure_ascii=False,separators=(",",":"))
                variants=[dump([a,b]),dump({"repairs":[a,b]}),dump(a)+"\n"+dump(b),
                          dump(a)+dump(b),"\x60\x60\x60jsonl\n"+dump(a)+"\n\x60\x60\x60",
                          "noise\n"+dump(a)+'{"debt_id":"b","segments":[',
                          dump([a,a,b]),dump([item("foreign",a["segments"]),b]),"",
                          dump([item("a",[]),b]),
                          dump([item("a",[None]),b]),
                          dump([item("a",[seg([], "Текст")]),b]),
                          dump([item("a",[seg(["other"],"Текст")]),b]),
                          dump([item("a",[seg(["000001"]," ")]),b]),
                          dump([item("a",[seg(["000001","000002"],"Текст")]),b]),
                          dump([item("a",[seg(["000001"],"Текст")]),b]),
                          dump([item("a",[seg(["000001"],"Текст"),seg(["000001"],"Ещё")]),b]),
                          dump([item("a",[seg(["000001"],"..."),a["segments"][1]]),b]),
                          dump([item("a",[seg(["000001"],"<b>Текст</b>"),a["segments"][1]]),b]),
                          dump([item("a",[seg(["000001"],"Жирный монах кивнул"),a["segments"][1]]),b]),
                          dump([item("a",[seg(["000001"],repeated),a["segments"][1]]),
                                item("b",[seg(["000001"],repeated),a["segments"][1]])])]
                for raw in variants:
                    accepted,errors=env["parse_debt_pack_response"](raw,pack)
                    yield dict(op="parse",pack=data,raw=raw),dict(accepted=accepted,errors=errors)
    for count,chars in ((0,0),(1,1),(24,12000),(25,12001),(100,30000)):
        for kinds,costs in (({},{}),({"missing":1,"alignment":1},{"missing":10,"alignment":10}),
                           ({"missing":25,"completeness":1},{"missing":24001})):
            budget=env["PackingBudget"]()
            yield dict(op="runway",count=count,chars=chars,budget=asdict(budget),kinds=kinds,costs=costs), env["estimated_repair_runway"](count,chars,budget,by_kind=kinds,source_chars_by_kind=costs)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    records=list(cases(oracle()))
    run=subprocess.run([str(args.candidate.resolve())],
        input="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in records),
        text=True,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    assert len(actual)==len(records)
    failures=[dict(index=i,input=case,expected=want,actual=got) for i,((case,want),got) in enumerate(zip(records,actual)) if want!=got]
    summary=dict(total=len(records),passed=len(records)-len(failures),failed=len(failures))
    (args.out/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    (args.out/"failures.json").write_text(json.dumps(failures,ensure_ascii=False,indent=2),encoding="utf-8")
    print("DEBT_WIRE",json.dumps(summary),flush=True)
    if failures:
        print(json.dumps(failures[:3],ensure_ascii=True))
        raise SystemExit(1)

if __name__=="__main__":
    main()
