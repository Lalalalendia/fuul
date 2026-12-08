"""Provider response salvage, coverage, scoped resume, repairs and provenance."""
import argparse
from dataclasses import asdict,replace
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.core import translation_units as t, translation_text_salvage as s

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    cases=[]
    def add(op,expected_result,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=json.loads(json.dumps(expected_result,ensure_ascii=False)))))
    def err(op,**kw):cases.append((dict(op=op,**kw),dict(ok=False)))
    compact=lambda v:json.dumps(v,ensure_ascii=False,separators=(",",":"))
    for source,text in [
        ("中文"," <p>Привет <b>мир</b>.</p> "),
        ("中文","**Жирный** и _курсив_"),
        ("中文","<p>А</p><p>Б</p>"),
        ("中文","&#1040; &amp; &nbsp;"),
        ("中文","<b></b>"),
        ("中文","TSEG_000123"),
        ("中文","⟦MEDIA_1⟧"),
        ("<literal>原文</literal>","<literal>Текст</literal>"),
        ("<b>原文","<b>Один</b><b>Два"),
        ("原文 &amp;","Текст &amp; &amp;"),
        ("a * b","*формула*"),
        ("[ссылка](x)","[ссылка](y)"),
        ("中文","[ссылка](https://example.test)"),
        ("中文","![картинка](file.png)Текст"),
        ("中文","\x60\x60\x60html\nТекст\n\x60\x60\x60"),
        ("中文","# Заголовок\n~~зачёркнуто~~"),
        ("中文","А\u200b  Б\n \n\nВ\ufeff"),
        ("……","…"),
        ("中文","&lt;script&gt;"),
        ("中文","<em>Текст</em> ⟦X⟧"),
        ("",""),
        ("原文","中文"),
        ("中文","А *Б* В __Г__ Д"),
    ]:
        add("salvage",asdict(s.salvage_translation_text(text,source)),text=text,source=source)
        add("leaks",s.detect_markup_leak(text,source),text=text,source=source)
    units=[
        {"unit_id":"000000","source_text":"甲的故事","render_domain_id":"p:1","source_unit_id":"doc:0"},
        {"unit_id":"000001","source_text":"乙的故事","render_domain_id":"p:1","source_unit_id":"doc:1"},
        {"unit_id":"000002","source_text":"丙的故事","render_domain_id":"p:2","source_unit_id":"doc:2"},
        {"unit_id":"000003","source_text":"……","render_domain_id":"","source_unit_id":"doc:3"},
        {"unit_id":"000004","source_text":"最后","render_domain_id":"p:3","source_unit_id":"doc:4"},
    ]
    atoms=t.build_source_atoms(units,job_id="local",chapter_id="chapter.xhtml")
    base=dict(atoms=[asdict(a) for a in atoms],job="local")
    def seg(covers,text,**kw):return dict(covers=covers,translation=text,**kw)
    complete=[seg(["000000","000001"],"Первая и вторая части."),seg(["000002"],"Третья часть."),seg(["000003"],"…"),seg(["000004"],"Конец.")]
    samples=[
        compact(complete),
        compact({"segments":complete}),
        compact({"translations":complete}),
        "\x60\x60\x60json\n"+compact(complete)+"\n\x60\x60\x60",
        "\n".join(compact(x) for x in complete),
        "".join(compact(x) for x in complete),
        "\n".join([compact(complete[0]),"broken line",compact(complete[2])+",",compact(complete[3])]),
        "",
        compact(complete[0]),
        compact([*reversed(complete)]),
        compact([seg("000002","Третий"),seg(["000000,000001"],"Первые"),seg(["000003"],"…")]),
        compact([seg(["000000","000002"],"Не подряд"),seg(["000001","000000"],"Неверный порядок"),seg(["000000","000000"],"Дубль"),seg(["000000","999999"],"Чужой блок")]),
        compact([complete[0],seg(["000001","000002"],"Перезапись"),complete[1]]),
        compact([seg(["000000"],"<p>Часть</p>"),seg(["000001"],"**Вторая**"),seg(["000002"],"中文"),seg(["000003"],"—"),seg(["000004"],"— …")]),
        compact([seg(["000000"],"TSEG_000000"),seg(["000001"],"⟦LINK_1⟧"),seg(["000002"],"&lt;b&gt;"),seg([], "Пусто"),42]),
        compact([{"unit_id":"000000","translation":""},{"unit_id":"000001","translation":"Вторая"},{"unit_id":"000002","translation":None}]),
        compact([seg(["000000"],"Один"),seg(["000001"],"Два"),seg(["000002","000003"],"Три"),complete[3]]),
        compact([seg(["000004"],"Последняя",job_id="wrong")]),
    ]
    for raw in samples:
        for enforce in [True,False]:
            c=t.reconcile_coverage_response(raw,atoms,default_job_id="local",enforce_render_domain_contract=enforce)
            kw=dict(base,raw=raw,enforce=enforce)
            add("reconcile",asdict(c),**kw)
            add("contract",[c.complete,t.coverage_matches_render_domain_contract(c)],**kw)
            add("missing",[asdict(d) for d in t.build_missing_debts(c)],**kw)
            cp=t.coverage_to_json(c)
            add("checkpoint",cp,**kw)
            add("restore",asdict(t.coverage_from_json(cp,atoms)),checkpoint=cp,atoms=base["atoms"])
            add("provenance",t.build_coverage_provenance(c,"doc"),document="doc",**kw)
    raw=compact(complete);kw=dict(base,raw=raw,enforce=True)
    c=t.reconcile_coverage_response(raw,atoms,default_job_id="local",enforce_render_domain_contract=True)
    add("assert_scope",True,expected=base["atoms"],**kw)
    local=[replace(a,job_id="new-local") for a in atoms]
    add("rebind",asdict(t.rebind_coverage_to_expected_scope(c,local)),expected=[asdict(a) for a in local],**kw)
    err("assert_scope",expected=[asdict(a) for a in local],**kw)
    changed=[replace(atoms[0],source_text="different"),*atoms[1:]]
    err("rebind",expected=[asdict(a) for a in changed],**kw)
    cp=t.coverage_to_json(c)
    err("restore",checkpoint=cp,atoms=[asdict(a) for a in changed])
    err("restore",checkpoint=cp,atoms=base["atoms"][:-1])
    err("restore",checkpoint=dict(cp,scope_hash="bad"),atoms=base["atoms"])
    err("restore",checkpoint=dict(cp,job_id="other"),atoms=base["atoms"])
    legacy={k:v for k,v in cp.items() if k not in ("atom_scope","scope_hash")}
    add("restore",asdict(t.coverage_from_json(legacy,atoms)),checkpoint=legacy,atoms=base["atoms"])
    err("restore",checkpoint=legacy,atoms=base["atoms"][:-1])
    # Explicit safety tightening over the legacy loader: corrupt overlapping
    # checkpoint/repair segments must not produce falsely complete coverage.
    duplicate=dict(cp,segments=cp["segments"]+[cp["segments"][0]])
    err("restore",checkpoint=duplicate,atoms=base["atoms"])
    for ids in [[],["000001"],["000002","000004"],["unknown"]]:
        add("mark",asdict(t.mark_coverage_atoms_for_repair(c,set(ids),"audit")),mark=ids,reason="audit",**kw)
    repairs=[
        {"atom_ids":["000000","000001"],"segments":[seg(["000000","000001"],"Новая первая часть.",segment_id="r1")]},
        {"atom_ids":["000001"],"segments":[seg(["000001"],"Нельзя частично",segment_id="r2")]},
        {"atom_ids":["000002"],"segments":[seg(["000004"],"Чужой scope")]},
        {"atom_ids":["000002"],"segments":[seg(["000002"],"<b>Новый третий</b>",segment_id="r3")]},
        {"segments":[seg(["000003"],"…",segment_id="r4")]},
        {"atom_ids":["999999"],"segments":[seg(["999999"],"Чужой блок")]},
        {"atom_ids":["000004"],"segments":[seg(["000004"],"⟦X⟧")]},
    ]
    for repair in [[r] for r in repairs]+[repairs]:
        out=t.apply_debt_segments(c,repair)
        add("repair",asdict(out),repairs=repair,**kw)
        add("provenance",t.build_coverage_provenance(out,"doc"),repairs=repair,document="doc",**kw)
    # Check repair truly fills missing coverage without rewriting accepted parts.
    partial=compact([complete[0],complete[2],complete[3]])
    cc=t.reconcile_coverage_response(partial,atoms,default_job_id="local",enforce_render_domain_contract=True)
    add("repair",asdict(t.apply_debt_segments(cc,[repairs[3]])),**dict(base,raw=partial,enforce=True,repairs=[repairs[3]]))
    duplicate_repair={"atom_ids":["000002"],"segments":[seg(["000002"],"А"),seg(["000002"],"Б")]}
    expected=asdict(c);expected["invalid_segments"].append({"reason":"invalid_debt_repair_result"})
    add("repair",expected,repairs=[duplicate_repair],**kw)
    custom=[f"custom:{i}" for i in range(len(atoms))]
    add("provenance",t.build_coverage_provenance(c,"newdoc",custom),document="newdoc",ids=custom,**kw)
    err("provenance",document="newdoc",ids=["x"],**kw)
    rows=t.build_coverage_provenance(c,"doc")
    add("normalize_provenance",t.normalize_coverage_provenance(rows,"otherdoc"),provenance=rows,document="otherdoc")
    legacy_rows=[dict(row,target_fragment_id="TFR_LEGACY_1",target_slot_id="old",target_dom_path="TFR_LEGACY_1:p:0") for row in rows]
    add("normalize_provenance",t.normalize_coverage_provenance(legacy_rows,"doc"),provenance=legacy_rows,document="doc")
    err("normalize_provenance",provenance=[dict(rows[0],source_unit_id="")],document="doc")
    for names in [("r000001",),("r000001","r000002"),("r000001","r000009")]:
        jobs={n:[replace(a,job_id=n) for a in atoms] for n in names}
        js={n:[asdict(a) for a in aa] for n,aa in jobs.items()}
        for raw in [
            compact([seg(["000000","000001"],"Первая",job_id=n) for n in names]),
            compact([seg(["000000","000001"],"Поправка",job_id="r00000X"),seg(["000002"],"Третий",job_id="r000001"),seg(["000004"],"Чужой",job_id="wrong"),42]),
            compact([seg(["000003"],"…"),seg(["000004"],"Конец",job_id=names[0])])+"\nbad",
            compact(complete),
        ]:
            for enforce in [True,False]:
                out=t.reconcile_multi_job_coverage(raw,jobs,enforce_render_domain_contract=enforce)
                add("multi",{n:asdict(c) for n,c in out.items()},jobs=js,raw=raw,enforce=enforce)
    err("reconcile",atoms=[base["atoms"][0]]*2,raw="[]",job="local")
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original provider response salvage, explicit coverage, job routing, checkpoint, debt replacement and document-scoped provenance; no final render"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
