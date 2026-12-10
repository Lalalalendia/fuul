"""QC and a connected offline chapter workflow, compared to original Python."""
import argparse
import ast
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from bs4 import BeautifulSoup,Comment,NavigableString

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.quality.service import QcService
from full_cycle_app.quality import fingerprint as f
from full_cycle_app.translation.gemini.core import translation_units as t,prepared_chapter as p
from full_cycle_app.translation.gemini.core.worker_helpers import translation_completeness as c
from full_cycle_app.translation.gemini.utils.source_units import get_source_document_title

def methods(file,cls,names):
    path=ROOT/"src/full_cycle_app/translation/gemini/core/worker_helpers"/file
    tree=ast.parse(path.read_text(encoding="utf-8"))
    obj=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls)
    obj.body=[n for n in obj.body if isinstance(n,ast.FunctionDef) and n.name in names]
    env=dict(BeautifulSoup=BeautifulSoup,Comment=Comment,NavigableString=NavigableString,re=re)
    exec(compile(ast.Module(body=[obj],type_ignores=[]),str(path),"exec"),env)
    return env[cls]


def semantic_cases(add, err):
    from full_cycle_app.translation.gemini.utils import semantic_auditor as sem
    source = "<body><p>李明没有开门。</p><p>她离开了。</p></body>"
    html = "<body><p>Ли Мин открыл дверь.</p><p>Она ушла.</p></body>"
    doc = "audit-fixture"
    base = sem.build_semantic_audit_payload(source, html, doc)
    units = base["source_units"]
    edges = [dict(source_unit_id=u["source_unit_id"],source_text=u["source_text"],
                  target_slot_id=f"S{i}",target_fragment_id=f"F{i}",translated_text=t)
             for i,(u,t) in enumerate(zip(units,["Ли Мин открыл дверь.","Она ушла."]))]
    split = [dict(edges[0],target_slot_id="S0a",target_fragment_id="F0a",translated_text="Ли Мин"),
             dict(edges[0],target_slot_id="S0b",target_fragment_id="F0b",translated_text="открыл дверь."),
             edges[1]]
    merged = [dict(e,target_slot_id="M",target_fragment_id="FM",translated_text="Общий текст") for e in edges]
    authority = dict(status="HAS_CANONICAL_BINDINGS",required=[{"s":"李明","t":"Ли Мин"}],
                     book_confirmed=[{"source_key":"她","fact":"женщина"}])
    for original,target,document,provenance,auth in [
        (source,html,doc,[],None),(source,html,"",[],None),
        (source,"<p>Одна строка.</p>",doc,[],{}),
        (source,html,doc,edges,authority),(source,html,doc,split,authority),
        (source,html,doc,merged,None),
        ("<body><p>"+"甲"*520+"</p></body>","<body><p>Перевод.</p></body>",doc,[],None),
        ("<body><img src='a'/></body>","<body><img src='a'/></body>",doc,[],None),
    ]:
        expected = sem.build_semantic_audit_payload(original,target,document or None,provenance,auth)
        add("semantic_payload",expected,source=original,html=target,document=document,provenance=provenance,authority=auth)
    for bad in [edges[:-1], edges+[edges[0]], [dict(edges[0],source_text="wrong"),edges[1]],
                [dict(edges[0],source_unit_id="foreign"),edges[1]],
                [edges[0],dict(edges[1],target_slot_id="S0")],
                [edges[0],dict(edges[1],target_fragment_id="F0")],
                [dict(edges[0],translated_text=" "),edges[1]]]:
        err("semantic_payload",source=source,html=html,document=doc,provenance=bad,authority=authority)
    payload = sem.build_semantic_audit_payload(source,html,doc,edges,authority)
    prompt,_ = sem.build_semantic_audit_prompt(source,html,doc,edges,authority)
    add("semantic_prompt",normalize_semantic_prompt(prompt),payload=payload)
    payload = sem.build_semantic_audit_payload(source,html,doc,edges)
    finding = dict(source_unit_id=units[0]["source_unit_id"],target_slot_id="S0",
        category="NEGATION",severity="high",confidence=0.98,uncertain=False,
        evidence_basis="SOURCE_EXPLICIT",source_excerpt="没有",translation_excerpt="открыл дверь",
        message="Потеряно отрицание.")
    variants = [
        {},dict(category="negation",severity="HIGH"),dict(confidence="0.98"),dict(confidence=True),
        dict(confidence=0.75),dict(confidence=0.749),dict(confidence=1.01),dict(confidence=-0.1),
        dict(confidence="invalid"),dict(confidence=None),dict(uncertain=True),
        dict(source_unit_id="foreign"),dict(target_slot_id="S1"),dict(target_slot_id=None),
        dict(category="STYLE"),dict(severity="low"),dict(source_excerpt="не исходник"),
        dict(translation_excerpt="не перевод"),dict(translation_excerpt=""),
        dict(category="OMISSION",translation_excerpt=""),dict(message=" "),
        dict(evidence_basis="INVALID"),dict(evidence_basis="GLOSSARY_BINDING"),
        dict(evidence_basis="BOOK_CONFIRMED"),dict(evidence_basis="INFERENCE"),
        dict(evidence_basis="EXTERNAL_KNOWLEDGE"),
        dict(message="Возможно, отрицание потеряно."),
        dict(message="Это канон произведения."),
        dict(message="Пол персонажа передан неверно."),
        dict(message="Это отсылка к JoJo."),
        dict(message="This might be a role swap."),
        dict(source_excerpt="李明",message="Это отсылка к JoJo."),
        dict(source_excerpt="李明",message="Это отсылка к JoJo.",evidence_basis="GLOSSARY_BINDING"),
        dict(source_excerpt="李明",message="Канон указывает на ошибку.",evidence_basis="GLOSSARY_BINDING"),
    ]
    for patch in variants:
        for auth in [None,authority]:
            scoped = dict(payload,authority=auth or {"required":[]})
            raw = json.dumps({"findings":[dict(finding,**patch)]},ensure_ascii=False)
            add("semantic_parse",sem.parse_semantic_audit_response(raw,scoped),raw=raw,payload=scoped)
    split_payload = sem.build_semantic_audit_payload(source,html,doc,split,authority)
    for slot in ["S0a","S0b",None,"S1"]:
        row=dict(finding,target_slot_id=slot,translation_excerpt="открыл",source_excerpt="李明")
        raw=json.dumps({"findings":[row]},ensure_ascii=False)
        add("semantic_parse",sem.parse_semantic_audit_response(raw,split_payload),raw=raw,payload=split_payload)
    for raw in ["{\"findings\":[]}", " \n"+chr(96)*3+"JSON\n"+json.dumps({"findings":[finding]},ensure_ascii=False)+"\n"+chr(96)*3,
                json.dumps({"findings":[finding,None,[],42]},ensure_ascii=False)]:
        add("semantic_parse",sem.parse_semantic_audit_response(raw,payload),raw=raw,payload=payload)
    for raw in ["", "{", "[]", "{}", '{"findings":{}}', '{"findings":[']:
        err("semantic_parse",raw=raw,payload=payload)
    for error in [ValueError("bad audit JSON"), RuntimeError("provider unavailable")]:
        add("semantic_unavailable",sem._unavailable_audit(error),error_type=type(error).__name__,error=str(error))

def normalize_semantic_prompt(prompt):
    # Object order is not authority; retain all prompt prose and values.
    sections = ["CANON_AUTHORITY:\n", "\n\nSOURCE_UNITS:\n", "\n\nTARGET_SLOTS:\n"]
    prefix, data = prompt.split(sections[0],1)
    authority, data = data.split(sections[1],1)
    source, target = data.split(sections[2],1)
    return [prefix,json.loads(authority),json.loads(source),json.loads(target)]



def targeted_cases(add, err):
    from full_cycle_app.translation.gemini.utils import targeted_repair as tr
    from full_cycle_app.translation.gemini.utils import semantic_auditor as sem
    source = "<body><p>李明没有开门。</p><p>她离开了。</p><p>他站了起来。</p></body>"
    html = "<body><p>Ли Мин открыл дверь.</p><p>Она осталась.</p><p>Он встал.</p></body>"
    doc = "repair-fixture"
    base = sem.build_semantic_audit_payload(source,html,doc)
    texts = ["Ли Мин открыл дверь.","Она осталась.","Он встал."]
    provenance = [dict(source_unit_id=u["source_unit_id"],source_text=u["source_text"],
        target_slot_id=f"S{i}",target_fragment_id=f"F{i}",translated_text=texts[i],
        target_dom_path=f"/body/p[{i}]/text()[0]") for i,u in enumerate(base["source_units"])]
    def finding(i, **kwargs):
        evidence = dict(target_slot_id=f"S{i}", confidence=0.99, uncertain=False,
            repair_allowed=True, source_excerpt=base["source_units"][i]["source_text"],
            translation_excerpt=texts[i], effective_evidence_basis="SOURCE_EXPLICIT")
        row = dict(code="SEMANTIC_NEGATION" if i==0 else "SEMANTIC_MEANING",
            severity="high", source_unit_id=base["source_units"][i]["source_unit_id"],
            message="Ошибка смысла.", evidence=evidence)
        return dict(row,**kwargs)
    first, second = finding(0),finding(1)
    audit = dict(completed=True,findings=[second,first])
    variants = [
        audit, None, dict(completed=False,findings=[first]),
        dict(completed=True,findings=[finding(0,severity="critical")]),
        dict(completed=True,findings=[finding(0,severity="medium")]),
        dict(completed=True,findings=[finding(0,severity="medium",evidence=dict(first["evidence"],confidence=0.95))]),
        dict(completed=True,findings=[finding(0,severity="medium",evidence=dict(first["evidence"],confidence=0.949))]),
        dict(completed=True,findings=[finding(0,severity="medium",evidence=dict(first["evidence"],uncertain=True))]),
        dict(completed=True,findings=[finding(0,severity="warning")]),
        dict(completed=True,findings=[finding(0,repair_allowed=False)]),
        dict(completed=True,findings=[finding(0,evidence=dict(first["evidence"],repair_allowed=False))]),
        dict(completed=True,findings=[finding(0,evidence=dict(first["evidence"],target_slot_id="foreign"))]),
        dict(completed=True,findings=[finding(0,finding_key="legacy-key"),second]),
        dict(completed=True,findings=[first,finding(0,code="SEMANTIC_ADDITION",message="Другая ошибка.")]),
    ]
    for result in variants:
        _,payload = tr.build_targeted_repair_prompt(source,html,result,doc,provenance)
        add("repair_plan",payload,source=source,html=html,audit=result,document=doc,provenance=provenance)
    prompt,payload = tr.build_targeted_repair_prompt(source,html,audit,doc,provenance)
    add("repair_prompt",normalize_repair_prompt(prompt,"REPAIR_TARGETS:\n"),payload=payload)
    replacements = {"S0":"Ли Мин не открыл дверь.","S1":"Она ушла."}
    rows = [dict(target_slot_id=k,replacement=v) for k,v in replacements.items()]
    encode=lambda v:json.dumps(v,ensure_ascii=False)
    for raw in [encode({"repairs":rows}),encode({"repairs":list(reversed(rows))}),
                chr(96)*3+"json\n"+encode({"repairs":rows})+"\n"+chr(96)*3]:
        add("repair_parse",tr.parse_targeted_repair_response(raw,payload),raw=raw,payload=payload)
    for value in [None,{},{"repairs":{}},{"repairs":[]},{"repairs":rows[:1]},
                  {"repairs":rows+[rows[0]]},{"repairs":[dict(rows[0],target_slot_id="S2"),rows[1]]},
                  {"repairs":[dict(rows[0],replacement="<b>Текст</b>"),rows[1]]},
                  {"repairs":[dict(rows[0],replacement=" "),rows[1]]},
                  {"repairs":[dict(rows[0],replacement=42),rows[1]]},
                  {"repairs":[rows[0],None]}]:
        err("repair_parse",raw=encode(value),payload=payload)
    err("repair_parse",raw='{"repairs":[',payload=payload)
    prompt,verification = tr.build_scoped_repair_verification_prompt(payload,replacements)
    add("repair_verification",verification,payload=payload,replacements=replacements)
    err("repair_verification",payload=payload,replacements={"S0":replacements["S0"]})
    add("repair_verify_prompt",normalize_repair_prompt(prompt,"VERIFICATION_TARGETS:\n"),payload=verification)
    good = [dict(finding_key=t["finding_key"],target_slot_id=t["target_slot_id"],status="RESOLVED",
        repaired_excerpt=t["repaired_translation"],reason="Исправлено.") for t in verification["verification_targets"]]
    for statuses in [("RESOLVED","RESOLVED"),("resolved","UNCERTAIN"),("RESOLVED","NOT_RESOLVED"),
                     ("NEW_LOCAL_REGRESSION","UNCERTAIN"),("UNCERTAIN","UNCERTAIN")]:
        verdicts = [dict(row,status=status,repaired_excerpt="" if status=="UNCERTAIN" else row["repaired_excerpt"]) for row,status in zip(good,statuses)]
        raw = encode({"verdicts":list(reversed(verdicts))})
        parsed = tr.parse_scoped_repair_verification_response(raw,verification)
        add("repair_verify_parse",parsed,raw=raw,payload=verification)
        add("repair_audit_after",tr._audit_after_scoped_verification(audit,parsed),audit=audit,verification=parsed)
    for row in [dict(good[0],finding_key="foreign"),dict(good[0],target_slot_id="S1"),
                dict(good[0],status="PASS"),dict(good[0],repaired_excerpt="не в тексте"),
                dict(good[0],repaired_excerpt=""),dict(good[0],reason=" ")]:
        err("repair_verify_parse",raw=encode({"verdicts":[row,good[1]]}),payload=verification)
    for invalid in [None,{},{"verdicts":[]},{"verdicts":good[:1]},{"verdicts":good+[good[0]]}]:
        err("repair_verify_parse",raw=encode(invalid),payload=verification)
    for markup, changes, edges in [
        (html,replacements,provenance),(html,{"S0":replacements["S0"]},provenance),
        (html,{"TGT_000001":"Она ушла."},[]),(html,{},[]),
        ("<body><p>Да.</p><p>Да.</p></body>",{"S":"Нет."},[dict(target_slot_id="S",translated_text="Да.",target_dom_path="/body/p[1]/text()[0]")]),
        ("<body><p>Первый второй.</p></body>",{"S":"третий"},[dict(target_slot_id="S",translated_text="второй")]),
        ("<body><p>Он <em>пришёл</em>.</p></body>",{"TGT_000001":"ушёл"},[]),
        ("<body><p>Слова &amp; текст.</p><script>hidden</script></body>",{"TGT_000000":"Слова & числа."},[]),
    ]:
        result = tr.apply_targeted_replacements(markup,changes,edges)
        add("repair_apply",str(BeautifulSoup(result,"html.parser")),html=markup,replacements=changes,provenance=edges)
        add("repair_provenance",tr._updated_provenance(edges,changes),provenance=edges,replacements=changes)
    for markup, changes, edges in [
        (html,{"S2":"Иное."},provenance[:2]),
        (html,{"TGT_000009":"Иное."},[]),
        ("<body><p>Да.</p><p>Да.</p></body>",{"S":"Нет."},[dict(target_slot_id="S",translated_text="Да.")]),
        ("<body><p>Да.</p><p>Нет.</p></body>",{"S":"Иное."},[dict(target_slot_id="S",translated_text="Нет.",target_dom_path="/body/p[0]/text()[0]")]),
        (html,{"S0":"Иное."},provenance+[dict(provenance[0],translated_text="конфликт")]),
    ]:
        err("repair_apply",html=markup,replacements=changes,provenance=edges)

def normalize_repair_prompt(prompt, marker):
    prefix,data=prompt.split(marker,1)
    return [prefix,json.loads(data)]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    qc=QcService();cases=[]
    def add(op,expected_result,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=json.loads(json.dumps(expected_result,ensure_ascii=False)))))
    def err(op,**kw):cases.append((dict(op=op,**kw),dict(ok=False)))
    compact=lambda v:json.dumps(v,ensure_ascii=False,separators=(",",":"))
    samples=[
        ("Глава 301",""),
        ("Глава 301","Коротко."),
        ("Глава 301","😀 中文 English Текст."),
        ("Глава 301","Глава 301\n"+("История развивается. "*15)),
        ("Глава 301","Глава 302\nТекст"),
        ("Глава четырнадцатая","Глава 14\nТекст"),
        ("# Глава 301 ⟦TSPLIT⟧ Имя","Обычный текст"),
        ("Имя","От автора: подпишитесь.\nТекст\nСпасибо за поддержку"),
        ("Имя","Глава 302. Читатели\nСледующая глава\nTelegram"),
        ("Имя","А / N: примечание\nПереводчик: текст\n作者有话说"),
        ("Имя","В главе 301 случилось событие. Хотите узнать, что дальше?"),
        ("Имя","Предложение.\n\nКак языковой модель я не могу помочь."),
        ("Имя","😀 <<<X>>> @@ [[X]] <p>текст</p> &amp; &lt; **текст** ⟦XX⟧"),
        ("Имя","Внутри текста есть HTML &amp; без второй сущности."),
        ("Имя","Очень длинный абзац "+"а"*12000),
        ("Имя","\n".join(f"Короткая {i}" for i in range(20))),
        ("Имя","\n".join(["Повторяющаяся строка текста"]*5+["Другая строка текста"]*4)),
        ("Имя","а"*2000),
        ("Имя",("Полноценное предложение. "*100)),
        ("Имя","\r\nОт автора: тест\r\nОбычный текст\r\nПримечание переводчика"),
        ("Имя","\n".join(f"Обычная строка номер {i}." for i in range(100))+"\nОт автора: тест"),
    ]
    for i,(title,body) in enumerate(samples,1):
        for no in [0,301]:
            ch=dict(id=i,title=title,body=body,chapter_no=no)
            add("chapter",qc.run_chapter_checks(ch),chapter=ch)
    chapters=[dict(id=i,chapter_no=no,title=title,body=body) for i,(no,title,body) in enumerate([
        (301,"Глава 301","Содержательная глава. "*20),
        (302,"Глава 302","Содержательная глава. "*20),
        (302,"Глава 302","Развитие сюжета. "*25),
        (304,"Глава 304","Уникальный сюжет. "*26),
        (303,"Глава 303","Сцена развивается. "*22),
        (305,"Глава 305","Коротко."),
        (306,"Глава 306","Длинный фрагмент. "*250),
        (307,"Глава 307","Снова события. "*24),
    ],1)]
    common="Это повторяющееся навигационное сообщение сайта"
    for ch in chapters[:4]:ch["body"]+="\n"+common
    local={ch["id"]:qc.run_chapter_checks(ch) for ch in chapters}
    for rows in [[],chapters,chapters[:3],chapters[::-1],chapters+[dict(id=0,chapter_no=1,title="skip",body="skip")]]:
        add("numbering",qc.run_numbering_fast(rows),chapters=rows)
        add("structure",qc.run_structure_checks(rows),chapters=rows)
        add("project",qc.run_project_checks(rows),chapters=rows)
        add("project",qc.run_project_checks(rows,chapter_qc_map=local),chapters=rows,cached=local)
        add("run_project",qc.run_for_project(rows),chapters=rows)
        add("run_project",qc.run_for_project_incremental(rows,stale_ids={2,4},cached_qc=local),chapters=rows,stale=[2,4],cached=local)
    project=qc.run_project_checks(chapters,chapter_qc_map=local)
    for ch in chapters:
        cid=ch["id"];patch=project.get(cid,{})
        add("merge",qc.merge_qc(None,local[cid],patch),local=local[cid],patch=patch)
        add("merge_structure",qc.merge_structure_patch(local[cid],patch),old=local[cid],patch=patch)
    glossary=[{"original":"ＡＩ","rus":"ИИ","note":"type=other","ignored":1},{"original":"林月","rus":"Линь Юэ","note":"персонаж"},{"original":"Straße","rus":"Улица","note":""},{"original":"strasse","rus":"улица","note":"2"}]
    for g in [[],glossary,glossary[::-1],glossary+[None,{"rus":"Отдельное"}]]:
        gh=f.glossary_revision(g);add("glossary_revision",gh,glossary=g)
        for text in ["","Текст главы.\n","Текст главы.","原文😀"]:
            fp=f.build_qc_fingerprint(text,glossary_revision_value=gh)
            add("fingerprint",fp,text=text,glossary_hash=gh)
            attached=f.attach_qc_fingerprint({"flags":["en"]},fp)
            add("attach",attached,qc={"flags":["en"]},fingerprint=fp)
            for record in [attached,{},dict(attached,_fingerprint=dict(fp,qc_version=2))]:
                add("current",f.qc_is_current(record,fp),qc=record,fingerprint=fp)
    source="<h1>第301章</h1><p>正文</p>"
    for html in [
        "", "<p>Русский текст</p>",
        "<p><!-- TSEG_000001 --><!-- TSRC_0123456789ab -->Текст</p>",
        "<p>TSEG_12 TSRC_aBc123</p>",
        "<p>prefix-TSEG_123 xTSEG_42 TSEG_1234567890123</p>",
        "<h1>Глава 301</h1><p>Тело</p><p>101kanshu.com</p><p>本章完</p>",
        "<h1>Глава 301</h1><p>Тело</p><p>Глава 302</p><p>tail</p>",
        "<p>Он назвал это «тайной.»</p>\n<p>и ушёл.</p>",
        "<p>Он назвал это <em>«тайной.»</em></p><p>и ушёл.</p>",
        "<p>«Тайна.»</p><p>Началось утро.</p>",
        "<p>«Тайна.»</p><hr/><p>и ушёл.</p>",
        "<p>«Первое.»</p><p>и затем «второе.»</p><p>и третье.</p>",
    ]:
        add("strip_markers",c.strip_translation_unit_markers(html),html=html)
        add("quoted",c._repair_impossible_quoted_period_boundaries(html),html=html)
        add("validate",list(c.validate_publication_policy(source,html,"chapter_301.xhtml")),source=source,html=html,path="chapter_301.xhtml")
        try:expected=c.finalize_publication_html(source,html,"chapter_301.xhtml")
        except ValueError:err("finalize",source=source,html=html,path="chapter_301.xhtml")
        else:add("finalize",expected,source=source,html=html,path="chapter_301.xhtml")
    Builder=methods("prompt_builder.py","PromptBuilder",{"_replace_media_with_placeholders"})
    Builder.MEDIA_PLACEHOLDER="<!-- MEDIA_{index} -->"
    Parser=methods("response_parser.py","ResponseParser",{"_get_text_length_before","_restore_missing_media","_restore_media_from_placeholders"})
    for source in [
        "<body><h1>第301章</h1><p>甲乙丙。</p><p>另一段文字。</p><p>本章完</p></body>",
        "<html><head><title>第301章</title></head><body><h1>第301章</h1><p>原文<img src='image.png'/>后文。</p><p><a href='https://example.test/long/reference/to/book'>链接</a></p></body></html>",
    ]:
        path="chapter_301.xhtml";job="j0";document="doc"
        source_hash=sha256(source.encode()).hexdigest()
        cleaned=c.strip_source_boilerplate(source,current_chapter_path=path)
        marked,units=c.build_translation_unit_source_bundle(cleaned)
        builder=Builder()
        placeholders=builder._replace_media_with_placeholders(marked)
        prepared=dict(content_with_placeholders=placeholders,media_map=builder.media_map,link_map=builder.link_map)
        atoms=t.build_source_atoms(units,job_id=job,chapter_id=path)
        groups=t.build_semantic_groups(atoms,8,1400)
        expected=dict(source_hash=source_hash,chapter_path=path,job_id=job,cleaned_source=cleaned,marked_source_html=marked,provider_units=units,prepared=prepared,atoms=[asdict(a) for a in atoms],groups=[asdict(g) for g in groups],source_atoms_json=t.serialize_source_atoms_for_prompt(atoms,groups,include_job_id=False))
        add("prepare",expected,source=source,path=path,job=job)
        rows=t.expected_render_domain_covers(atoms)
        response=[dict(covers=ids,translation=("Глава 301" if i==0 else f"Перевод фрагмента {i+1}. Действие продолжается.")) for i,ids in enumerate(rows)]
        def finish(raw,cp=None,repairs=None):
            cov=t.coverage_from_json(cp,atoms) if cp is not None else t.reconcile_coverage_response(raw,atoms,default_job_id=job,enforce_render_domain_contract=True)
            t.assert_coverage_scope(cov,atoms)
            if repairs:cov=t.apply_debt_segments(cov,repairs)
            plan=t.build_render_plan(placeholders,cov)
            debts=[asdict(d) for d in t.build_missing_debts(cov)]+[asdict(d) for d in plan.debts]
            checkpoint=t.coverage_to_json(cov)
            base=dict(checkpoint=checkpoint,debts=debts,coverage=asdict(cov))
            if plan.rendered_html is None or debts:return dict(base,status="NEEDS_REPAIR",html=None)
            parser=Parser();parser.prompt_builder=builder;parser.log=lambda *args:None
            restored=parser._restore_media_from_placeholders(plan.rendered_html,cleaned,prepared_provider=SimpleNamespace(**prepared))
            html=c.finalize_publication_html(source,restored,path)
            target=p.prepare_target_snapshot(html);body=target.combined_text
            title=get_source_document_title(html)
            report=qc.run_chapter_checks(dict(title=title,body=body,chapter_no=301))
            report=f.attach_qc_fingerprint(report,f.build_qc_fingerprint(body,glossary_revision_value=f.glossary_revision(glossary)))
            return dict(base,status="READY_FOR_REVIEW",html=html,title=title,body=body,qc=report,provenance=t.build_coverage_provenance(cov,document))
        kw=dict(source=source,path=path,job=job,source_hash=source_hash,chapter_no=301,document=document,glossary=glossary)
        raw=compact(response)
        add("finish",finish(raw),raw=raw,**kw)
        partial=compact(response[:-1]);state=finish(partial)
        add("finish",state,raw=partial,**kw)
        repair=dict(atom_ids=rows[-1],segments=[dict(response[-1],segment_id="repair")])
        add("finish",finish("",state["checkpoint"],[repair]),raw="",checkpoint=state["checkpoint"],repairs=[repair],**kw)
        err("finish",raw=raw,**dict(kw,source_hash="changed"))
    semantic_cases(add,err)
    targeted_cases(add,err)
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if case["op"]=="semantic_prompt" and received["ok"]:
            received["data"]=normalize_semantic_prompt(received["data"])
        if case["op"] in ("repair_prompt","repair_verify_prompt") and received["ok"]:
            marker="REPAIR_TARGETS:\n" if case["op"]=="repair_prompt" else "VERIFICATION_TARGETS:\n"
            received["data"]=normalize_repair_prompt(received["data"],marker)
        if case["op"]=="repair_apply" and received["ok"]:
            received["data"]=str(BeautifulSoup(received["data"],"html.parser"))
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original chapter/project QC and fingerprints, publication gate, connected recorded-provider chapter prepare/repair/render/finalize/QC"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
