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
    payload="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=payload,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    if len(actual)!=len(cases):raise AssertionError((len(actual),len(cases)))
    failures=[]
    for (case,expected),received in zip(cases,actual):
        if received==expected or (not expected["ok"] and not received["ok"]):continue
        failures.append({"case":case,"expected":expected,"actual":received})
    report={"status":"FAIL" if failures else "PASS","cases":len(cases),"expected_errors":sum(not r["ok"] for _,r in cases),"failures":failures,"scope":"original chapter/project QC and fingerprints, publication gate, connected recorded-provider chapter prepare/repair/render/finalize/QC"}
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
