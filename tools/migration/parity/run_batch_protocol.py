"""Original HTML batch boundary and PromptBuilder comparison (no API calls)."""
import argparse
import ast
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from bs4 import BeautifulSoup
from run_queue_snapshot import load_methods

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.utils import text as text_utils
from full_cycle_app.translation.gemini.core.worker_helpers import translation_completeness as comp
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk

HELPERS = ROOT/"src/full_cycle_app/translation/gemini/core/worker_helpers"
CONFIG = json.loads((ROOT/"src/full_cycle_app/resources/translation/internal_prompts.json").read_text(encoding="utf-8"))
# Match the original _load_internal_prompts: only top-level line lists are joined.
CONFIG = {key: "\n".join(value) if isinstance(value, list) else value for key, value in CONFIG.items()}

def oracle():
    env=dict(re=re)
    cls=load_methods(HELPERS/"response_parser.py","ResponseParser",
        {"_validate_boundary_sequence","_find_boundary_markers"},env)
    return cls()

def prompt_oracle():
    env=dict(re=re,BeautifulSoup=BeautifulSoup,api_config=SimpleNamespace(internal_prompts=lambda:CONFIG),
        safe_format=text_utils.safe_format,TokenCounter=lambda:SimpleNamespace(estimate_tokens=lambda _:0),
        zipfile=zipfile,process_body_tag=text_utils.process_body_tag,
        strip_source_boilerplate=comp.strip_source_boilerplate,prepare_provider_chunk=prepare_provider_chunk,
        NavigableString=__import__("bs4").NavigableString)
    cls=load_methods(HELPERS/"prompt_builder.py","PromptBuilder",
        {"_build_with_placeholders","_example_preserves_tseg_boundaries","prepare_batch_for_api","_replace_media_with_placeholders"},env)
    cls.BOUNDARY_MARKER="<!-- {chapter_id} -->"
    cls.MEDIA_PLACEHOLDER="<!-- MEDIA_{index} -->"
    p=cls()
    p.use_system_instruction=True
    p._detect_prompt_context_warnings=lambda *_:[]
    p._build_batch_translation_context=lambda *_:""
    p.media_map={}
    p.link_map={}
    return p

def extract(parser,raw,last):
    text=text_utils.clean_html_content(raw,is_html=False)
    valid,_=parser._validate_boundary_sequence(text,last)
    if not valid:
        return None
    markers=parser._find_boundary_markers(text)
    result=[]
    for i in range(last):
        if i not in markers or i+1 not in markers:
            result.append(None)
            continue
        body=text_utils.clean_html_content(text[markers[i][1]:markers[i+1][0]].strip(),is_html=True)
        result.append(body or None)
    return result


def completeness_cases(add):
    """Call the original Python completeness validator, not a local oracle."""
    def marked(ids, hashes, texts):
        return "<body>" + "".join(
            f"<p><!-- TSEG_{i:06d} -->"
            + (f"<!-- TSRC_{h} -->" if h else "")
            + t + "</p>"
            for i, h, t in zip(ids, hashes, texts)
        ) + "</body>"

    hashes = [f"{i + 1:012x}" for i in range(4)]
    ids = list(range(4))
    source = marked(ids, hashes, ["他走进房间。"] * 4)
    texts = ["Он вошёл в комнату.", "Она открыла окно.", "Идёт дождь.", "Они уснули."]
    variants = [
        (ids, hashes, texts),
        (ids, [None] * 4, texts),
        (ids, ["ffffffffffff"] * 4, texts),
        (ids, [hashes[1], hashes[0], *hashes[2:]], texts),
        ([0, 0, 2, 3], [None] * 4, texts),
        ([0, 0, 0, 3], [None] * 4, texts),
        ([0, 77, 2, 3], hashes, texts),
        ([9, 10, 11, 12], hashes, texts),
        ([0, 2, 1, 3], [hashes[0], hashes[2], hashes[1], hashes[3]], texts),
        ([0, 11, 12, 13], [None] * 4, texts),
        ([0, 2, 3, 4], [None] * 4, texts),
        ([0, 11, 12], [None] * 3, texts[:3]),
        ([0, 1, 2], hashes[:3], texts[:3]),
        ([0, 2, 3], [hashes[0], hashes[2], hashes[3]], texts[:3]),
        ([0, 99, 2, 3], [None, hashes[2], None, None], texts),
        (ids, hashes, [texts[0], "…", *texts[2:]]),
        (ids, hashes, [texts[0], "", *texts[2:]]),
        (ids, hashes, [texts[0], "原文", *texts[2:]]),
    ]
    cases = [(source, marked(*v)) for v in variants]
    cases += [
        (source, "<body><p>Без маркеров</p></body>"),
        (source, marked(ids, hashes, texts).replace("<!-- TSEG_", "tseg_").replace(" -->", " -->", 1)),
        (source, marked(ids, hashes, texts).replace("<!-- TSRC_", "TSRC_")),
        ("<body>...</body>", ""),
        (marked([0], hashes, ["中" * 160]), marked([0], hashes, ["а" * 23])),
        (marked([0], hashes, ["中" * 160]), marked([0], hashes, ["а" * 24])),
        (marked(ids, hashes, ["中" * 125] * 4), marked(ids, hashes, ["а" * 43] * 4)),
        (marked(ids, hashes, ["中" * 125] * 4), marked(ids, hashes, ["а" * 44] * 4)),
        (marked([0], hashes, ["Hello <i>world</i>"]), marked([0], hashes, ["Привет <i>мир</i>"])),
        (marked([0], hashes, ["…"]), marked([0], hashes, ["—"])),
    ]
    for original, translated in cases:
        add("completeness", list(comp.validate_translation_completeness(original, translated)),
            source=original, raw=translated)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    cases=[]
    def add(op,expected,**kw):
        cases.append((dict(op=op,**kw),dict(ok=True,data=expected)))
    completeness_cases(add)
    o=oracle()
    for raw,last in [
        ("",3),("<!-- 0 -->a<!-- 1 -->b<!-- 2 -->",2),
        ("<!-- 0 -->a<!-- 1 -->b<!-- 3 -->",3),
        ("<!-- 0 -->a<!-- 2 -->b<!-- 3 -->",3),
        ("<!-- 1 -->b<!-- 2 -->",3),("<!-- 00 -->a<!-- 0 -->",2),
        ("<!-- 2 -->a<!-- 1 -->",2),("<!-- 0 -->a<!-- 9 -->",2),
        ("<!-- 0 -->a<!-- 1 -->   <!-- 2 -->",2),
        ("<!-- 0 --><html><body>А</body></html><!-- 1 -->",1),
        ("```html\n<!-- 0 -->А<!-- 1 -->\n```",1),
        ("```html\n<!-- 0 -->А<!-- 1 -->",2),
        ("<!-- 0 --><body><p>```literal```</p></body><!-- 1 -->",1),
        ("<!--\n0\t-->甲<!-- 1 -->",1),
    ]:
        add("sequence",list(o._validate_boundary_sequence(raw,last)),raw=raw,last=last)
        expected=extract(o,raw,last)
        if expected is None:cases.append((dict(op="extract",raw=raw,last=last),dict(ok=False)))
        else:add("extract",expected,raw=raw,last=last)
    p=prompt_oracle()
    for text in [
        "<body><p>第一章：他走进房间，看到桌上放着一本书。</p></body>",
        "<body><p>彼女は静かに本を読み続けた。</p></body>",
        "<body><p>친구들이 함께 길을 걸으며 이야기를 나눴다.</p></body>",
        "<body><p>The quiet village lay beneath the distant mountains.</p></body>",
    ]:
        for marked in (False,True):
            source=comp.build_translation_unit_source_bundle(text)[0] if marked else text
            combined="<!-- 0 -->\n"+source+"\n<!-- 1 -->"
            batch=text_utils.safe_format(CONFIG["batch_instruction"],full_text_for_api=combined)
            for custom,glossary in [
                ("Translate:\n{text}\n{glossary}\n{format_examples}","甲 = А"),
                ("{text}\n**Свобода тега `<p>`:** менять\n{format_examples}","Глоссарий пуст"),
            ]:
                p.custom_prompt=custom
                expected=p._build_with_placeholders(batch,glossary,"system",batch_mode=True)[0]
                add("prompt",expected,raw=combined,custom=custom,glossary=glossary)
    # Exact original combined content, exercised through the frozen builder.
    chapters=[("one.xhtml","<html><head><title>标题</title></head><body><p>第一章</p></body></html>"),
              ("two.xhtml","<body><p>第二章</p></body>")]
    book=args.out/"batch.epub"
    with zipfile.ZipFile(book,"w") as archive:
        for path,source in chapters:archive.writestr(path,source)
    captured=[]
    def capture(text,*_args,**_kwargs):
        captured.append(text)
        return ("","","")
    p._build_with_placeholders=capture
    p.prepare_batch_for_api(str(book),[path for path,_ in chapters],"system")
    # Compare combined content directly to the original batch instruction.
    pre=text_utils.safe_format(CONFIG["batch_instruction"],full_text_for_api="__FUUL_BATCH_SENTINEL__")
    prefix,suffix=pre.split("__FUUL_BATCH_SENTINEL__")
    assert captured[0].startswith(prefix) and captured[0].endswith(suffix)
    combined=captured[0][len(prefix):len(captured[0])-len(suffix) if suffix else None]
    add("prepare",combined,chapters=chapters)
    raw="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=raw,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    assert len(actual)==len(cases),(len(actual),len(cases))
    failures=[dict(case=case,expected=expected,actual=received) for (case,expected),received in zip(cases,actual)
        if received!=expected and (expected["ok"] or received["ok"])]
    report=dict(total=len(cases),passed=len(cases)-len(failures),failed=len(failures),failures=failures)
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("BATCH_PROTOCOL",json.dumps({k:v for k,v in report.items() if k!="failures"}))
    if failures:raise SystemExit(1)

if __name__=="__main__":
    main()
