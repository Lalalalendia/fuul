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



def lexical_cases(add):
    from full_cycle_app.translation.gemini.utils import translation_gates as gates
    # Compare the real original helpers, including the complete generated
    # form sets (not only a few hand-picked accepted strings).
    words = ["люди", "замок", "синяя", "красная", "большой", "чёрное",
             "синее", "великий", "адамантий", "последний", "окно", "поле",
             "весы", "деньги", "герой", "конь", "дворец", "река", "земля",
             "мутант", "невидимость", "бесконечность", "HP", "ＡＢＣ", "я"]
    for word in words:
        for plural in (False, True):
            add("lexical", sorted(gates._russian_inflection_forms(word, plural)),
                method="inflections", raw="", target=word, plural=plural)
    for word in ("мутант", "вибраниум", "невидимость", "бесконечность", "адамантий", "HP", "меч"):
        add("lexical", sorted(gates._canonical_family_bases(word)),
            method="family_bases", raw="", target=word)
    for text, target in [
        ("У Божественного Дворца", "Божественный Дворец"),
        ("с древними замками", "древний замок"),
        ("это невидимая сила", "невидимость"),
        ("антимутантский закон", "мутант"),
        ("вибраниумовым щитом", "вибраниум"),
        ("с адамантиевым клинком", "адамантий"),
        ("там есть дворец", "Небесный Дворец"),
        ("он нашел древнее поле", "древнее поле"),
        ("Котопёс", "кот"),
        ("a B-C", "B C"),
        ("рядом с героем", "герой"),
        ("Людьми управляют", "люди"),
    ]:
        for plural in (False, True):
            add("lexical", gates._find_canonical_target_surface(text, target, allow_plural=plural),
                method="canonical", raw=text, target=target, plural=plural)
        for method, func in [("core_tokens", gates._canonical_core_tokens),
                             ("short", gates._find_canonical_short_surface),
                             ("family", gates._find_canonical_family_surface)]:
            result = func(target) if method == "core_tokens" else func(text, target)
            add("lexical", result, method=method, raw=text, target=target)
    def binding(original, target, enforcement="strict", note=""):
        return dict(s=original, t=target, i=note, enforcement=enforcement)
    scenarios = [
        ("<p>宫殿</p>", "<p>Дворец</p>", [binding("宫殿", "Дворец")], None, {}),
        ("<p>宫殿</p>", "<p>Башня</p>", [binding("宫殿", "Дворец")], None, {}),
        ("<p>宫殿</p>", "<p>Башня</p>", [binding("宫殿", "Дворец")], False, {}),
        ("<p>宫殿</p>", "<p>Башня</p><p>Дверь</p>", [binding("宫殿", "Дворец")], None, {}),
        ("<p>宫殿</p><p>宫殿</p>", "<p>Дворец</p><p>Башня</p>", [binding("宫殿", "Дворец")], None, {}),
        ("<p>宫殿</p><p>宫殿</p>", "<p>Божественный дворец</p><p>Дворца</p>",
            [binding("宫殿", "Божественный Дворец")], None, {}),
        ("<p>城市</p><p>城市</p>", "<p>Лос-Анджелес</p><p>Там спокойно</p>",
            [binding("城市", "Лос-Анджелес", note="город")], None, {}),
        ("<p>变种人</p>", "<p>Антимутантский закон</p>", [binding("变种人", "мутант", "lexical_family")], None, {}),
        ("<p>宫殿</p>", "<p>Башня</p>", [binding("宫殿", "Дворец/Храм")], None, {}),
        ("<p>宫殿</p>", "<p>Башня</p>", [binding("宫殿", "Дворец", "flexible")], None, {}),
        ("<p>宫殿</p><p>宫殿</p>", "<p>Башня</p><p>Дворец</p>",
            [binding("宫殿", "Дворец")], None, {"宫殿": [1]}),
        ("<p>甲</p>", "<p>Слова 甲𠀀</p>", [], None, {}),
        ("<body><p>甲</p><script>乙</script><img alt='丙'/></body>",
            "<body><p>Перевод</p><script>乙</script><img alt='丙'/></body>", [], None, {}),
    ]
    original_compile = gates.compile_translation_context
    try:
        for source, target, required, alignment, exact in scenarios:
            compiled = dict(required=required, entity_catalog=[])
            gates.compile_translation_context = lambda *_a, **_kw: compiled
            spans = [(index, 0, 1, term) for term, indexes in exact.items() for index in indexes]
            service = SimpleNamespace(find_exact_matches_with_spans_in_nodes=lambda _nodes: spans)
            context = SimpleNamespace(regex_service=service)
            expected = gates.run_translation_gates(source, target, context, ["chapter.xhtml"],
                                                   alignment_proven=alignment)
            add("lexical_gates", dict(findings=expected, pending_entity_terms=[]),
                source=source, raw=target, compiled=compiled, exact=exact, alignment=alignment)
    finally:
        gates.compile_translation_context = original_compile



def entity_cases(add):
    from full_cycle_app.translation.gemini.utils import translation_gates as gates

    def person(s, t, note="type=person", enforcement="strict"):
        return dict(s=s, t=t, i=note, enforcement=enforcement)

    hero = person("李明", "Ли Мин", "type=person; Красный Дьявол")
    other = person("张三", "Чжан Сань")
    short = person("王", "Ван")
    long = person("龙王", "Владыка Драконов")
    prefix = person("赵", "Красный")
    longer = person("赵明", "Красный Дьявол")
    catalog = [hero, other, short, long, prefix, longer]

    def html(*nodes):
        return "<body>" + "".join(f"<p>{x}</p>" for x in nodes) + "</body>"

    scenarios = [
        (html("李明来了"), html("Ли Мин пришёл"), [hero], catalog, None, {}),
        (html("李明"), html("Чжан Сань"), [hero], catalog, None, {}),
        (html("李明"), html("Чжан Саню"), [hero], catalog, None, {}),
        (html("李明"), html("Красного Дьявола"), [hero], catalog, None, {}),
        (html("李明"), html("Красного Дьявола"), [hero], [hero, other], None, {}),
        (html("李明"), html("Он пришёл"), [hero], catalog, None, {}),
        (html("李明", "李明"), html("Ли Мин", "Он"), [hero], catalog, None, {}),
        (html("李明", "李明"), html("Ли Мин", "Чжан Сань"), [hero], catalog, None, {}),
        (html("李明张三"), html("Чжан Сань"), [hero], catalog, None, {}),
        (html("李明"), html("Чжан Сань"), [hero], catalog, False, {}),
        (html("李明"), html("Чжан Сань", "Другой текст"), [hero], catalog, None, {}),
        (html("王说道"), html("Чжан Сань сказал"), [short], catalog, None, {}),
        (html("「王」"), html("Чжан Сань"), [short], catalog, None, {}),
        (html("龙王"), html("Владыка Драконов"), [short, long], catalog, None, {}),
        (html("龙王", "王"), html("Владыка Драконов", "Чжан Сань"), [short, long], catalog, None, {}),
        (html("王说道 王"), html("Чжан Сань"), [short], catalog, None, {}),
        (html("李明", "李明"), html("Чжан Сань", "Ли Мин"), [hero], catalog, None, {"李明": [1]}),
        (html("李明", "李明"), html("Чжан Сань", "Он"), [hero], catalog, None, {"张三": [0]}),
        (html("李明"), html("Чжан Сань"), [hero], [other], None, {}),
        (html("李明"), html("Красный Дьявол"), [hero], [hero, prefix, longer], None, {}),
        (html("李明"), html("Ли Мин"), [person("李明", "Ли Мин/Мин")], catalog, None, {}),
        (html("李明"), html("Чжан Сань"), [person("李明", "Ли Мин", enforcement="flexible")], catalog, None, {}),
        (html("李明"), html("Красный Дьявол"), [person("李明", "Ли Мин", "type=person; красный дьявол")], [hero], None, {}),
        (html("李明"), html("Ли Мин и Красный Дьявол"), [hero], catalog, None, {}),
    ]
    original_compile = gates.compile_translation_context
    try:
        for source, target, required, entities, alignment, exact in scenarios:
            compiled = dict(required=required, entity_catalog=entities)
            gates.compile_translation_context = lambda *_a, **_kw: compiled
            spans = [(index, 0, 1, term) for term, indexes in exact.items() for index in indexes]
            service = SimpleNamespace(find_exact_matches_with_spans_in_nodes=lambda _nodes: spans)
            context = SimpleNamespace(regex_service=service)
            expected = gates.run_translation_gates(source, target, context, ["chapter.xhtml"],
                                                   alignment_proven=alignment)
            add("lexical_gates", dict(findings=expected, pending_entity_terms=[]),
                source=source, raw=target, compiled=compiled, exact=exact, alignment=alignment)
    finally:
        gates.compile_translation_context = original_compile



def scoped_context_cases(add):
    from full_cycle_app.translation.gemini.utils import translation_context as tc
    from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService
    from full_cycle_app.translation.gemini.core.prepared_chapter import clear_prepared_chapter_cache
    from run_translation_context import version_method, normalize_prompt

    # Execute the actual original semantic-authority adapter with the
    # original context compiler; no provider call or model approximation.
    import ast
    from pathlib import Path
    from full_cycle_app.translation.gemini.utils.translation_context import compile_translation_context
    from full_cycle_app.translation.gemini.utils import semantic_auditor as auditor
    tree = ast.parse(Path(auditor.__file__).read_text(encoding="utf-8"))
    fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_semantic_authority")
    env = {"compile_translation_context": compile_translation_context}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), auditor.__file__, "exec"), env)
    method = version_method()
    glossary = {
        "宫殿": {"rus":"Дворец","note":"локация","authority":"required","scope":"project"},
        "李明": {"rus":"Ли Мин","note":"type=person","authority":"required"},
        "龙": {"rus":"Дракон","authority":"advisory","scope":"global"},
    }
    versions = {"宫殿":[{"scope":["b.xhtml"],"override":{"rus":"Храм"}}]}
    chapters = [
        ("a.xhtml", "<html><head><title>HiddenTerm</title></head><body><p>李明走进宫殿。</p></body></html>"),
        ("b.xhtml", "<body><p>宫殿有龙。</p></body>"),
        ("c.xhtml", "<body><p>无相关词。</p></body>"),
    ]
    for selected, authority in [
        (chapters, {"status":"READY"}),
        (chapters[:2], {"status":"READY_WITH_WARNINGS","unresolved_target_keys":["李明"]}),
        (chapters, {"status":"FAILED"}),
        (chapters[2:], {"status":"READY"}),
        (list(reversed(chapters)), {"status":"READY"}),
        (chapters, None),
    ]:
        clear_prepared_chapter_cache()
        ctx = SimpleNamespace(global_glossary=glossary, glossary_authority=authority,
            version_map=versions, output_folder="fixture-output", chapter_context_enabled=False,
            chapter_context_data={}, regex_service=GlossaryRegexService(glossary))
        ctx._apply_versioning = lambda base, scope, ctx=ctx: method(ctx, base, scope)
        expected = tc.format_batch_translation_context(ctx,
            [dict(chapter=path,html=source) for path,source in selected])
        add("context_prompt", normalize_prompt(expected), chapters=selected,
            glossary=json.dumps(glossary,ensure_ascii=False), versions=json.dumps(versions,ensure_ascii=False),
            authority=authority, folder="fixture-output", snapshots={}, enabled=False)
        for path, source in selected:
            expected_authority = env["_semantic_authority"](ctx, source, [path])
            add("context_authority", expected_authority, chapters=[(path,source)],
                glossary=json.dumps(glossary,ensure_ascii=False), versions=json.dumps(versions,ensure_ascii=False),
                authority=authority, folder="fixture-output", snapshots={}, enabled=False)



def structure_cases(add):
    """Compare the original structural validator, including repaired output."""
    s = "<body><p>原文</p></body>"
    cases = [
        (s, ""), (s, " \n "), (s, "<p>Перевод</p>"),
        (s, "<body><p>Перевод</p></body>"),
        (s, "<body><p>Перевод</body>"),
        (s, "<body>Перевод</p></body>"),
        (s, "<body><p>Один<p>Два</p></body>"),
        (s, "<body><h1>Заголовок</h1><p>Перевод</p></body>"),
        (s, "<body><h1>Один</h1><h1>Два</h1><p>Перевод</p></body>"),
        ("<body><h2>原文</h2></body>", "<body><p>Перевод</p></body>"),
        ("<body><h2>原文<br/>第二行</h2></body>", "<body><h2>Один</h2><h2>Два</h2></body>"),
        ("<body><h2>原文<br/>第二行</h2></body>", "<body><h2>Один</h2></body>"),
        ("<html><body><p>原文</p></body></html>", "<body><p>Перевод</p></body>"),
        ("<body><p><a href='x'>原文</a></p></body>", "<body><p>Перевод</p></body>"),
        ("<body><p><a href='x'>原文</a></p></body>", "<body><p><a href='y'>Перевод</a></p></body>"),
        ("<body><ul><li>原文</li></ul></body>", "<body><p>Перевод</p></body>"),
        ("<body><ul><li>原文</li></ul></body>", "<body><ol><li>Перевод</li></ol></body>"),
        ("<body><p>" + "原文"*300 + "</p></body>", "<body><p>Короткий ответ.</p></body>"),
        (s, "<body><p>" + "Latin text. "*11 + "</p></body>"),
        (s, "<body><p>" + "Повторяющийся текст. "*150 + "</p></body>"),
        ("<body><p>原文<!-- <h1>fake</h1> --></p></body>", "<body><p>Перевод</p></body>"),
        ("<body><p>原文</p></body>", "<body><p><!-- TSEG_000000 -->Перевод</p></body>"),
    ]
    def canonical(result):
        ok, reason, html = result
        # Both zlib implementations enforce the same threshold; the exact
        # compressed byte count is not a portable observable across backends.
        if reason.startswith("Аномально высокая степень сжатия"):
            reason = "Аномально высокая степень сжатия"
        return [ok, reason, html]
    for original, target in cases:
        add("structure", canonical(text_utils.validate_html_structure(original, target)),
            source=original, raw=target)

    for original, target in [
        ("<html><head><title>原文</title></head><body><p>原文</p></body></html>",
         "<body><p>Перевод</p></body>"),
        ("<html><head><title>原文</title></head><body class='old'><p>原文</p></body></html>",
         "<body class='new'><p>Перевод</p></body>"),
        ("<p>原文</p>", "<p>Перевод</p>"),
        ("<html><!-- <body>fake</body> --><body>原文</body></html>", "<body>Перевод</body>"),
    ]:
        original_dom = BeautifulSoup(original, "html.parser")
        if original_dom.body:
            original_dom.body.replace_with(BeautifulSoup(target, "html.parser").body)
            expected = str(original_dom)
        else:
            expected = target
        add("restore_document", str(BeautifulSoup(expected, "html.parser")), source=original, raw=target)



def provenance_cases(add):
    import hashlib
    document = "canonical-document"
    def source(texts):
        return "<body>" + "".join(
            f"<p><!-- TSEG_{i:06d} --><!-- TSRC_{hashlib.sha256(text.encode()).hexdigest()[:12]} -->{text}</p>"
            for i, text in enumerate(texts)
        ) + "</body>"
    def target(ids, texts, hashes=None):
        hashes = hashes or [None] * len(ids)
        return "<body>" + "".join(
            f"<p><!-- TSEG_{i:06d} -->"
            + (f"<!-- TSRC_{h} -->" if h else "")
            + t + "</p>"
            for i, t, h in zip(ids, texts, hashes)
        ) + "</body>"
    texts = ["甲原文", "乙原文", "丙原文", "丁原文"]
    translated = ["Первая часть.", "Вторая часть.", "Третья часть.", "Четвёртая часть."]
    hashes = [hashlib.sha256(text.encode()).hexdigest()[:12] for text in texts]
    ids = list(range(4))
    units = [dict(source_unit_id=f"{document}:{i+1:06d}",document_id=document,
        translation_order=i,source_text=text,source_text_hash=hashlib.sha256(text.encode()).hexdigest())
        for i,text in enumerate(texts)]
    # Canonical IDs intentionally differ from local zero-based marker IDs.
    source_ids = [u["source_unit_id"] for u in units]
    original = source(texts)
    cases = [
        target(ids, translated, hashes),
        target(ids, translated),
        target([0,77,2,3], translated),
        target([0,11,12,13], translated),
        target([7,8,9,10], translated, hashes),
        target([0,2,1,3], translated, [hashes[0],hashes[2],hashes[1],hashes[3]]),
        target([0,0,0,3], translated),
        target([0,1,2], translated[:3], hashes[:3]),
        target(ids, ["Первый <em>выделенный</em> фрагмент.", *translated[1:]], hashes),
        "<html><head><title>原文</title></head>" + target(ids,translated,hashes) + "</html>",
        target(ids, ["Первый<script>hidden</script> фрагмент.",*translated[1:]], hashes),
        target(ids, ["", *translated[1:]], hashes),
    ]
    for html in cases:
        expected = comp.build_translation_provenance(original, html, document, source_unit_ids=source_ids)
        add("provenance", expected, source=original, raw=html, document=document, units=units)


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
    lexical_cases(add)
    entity_cases(add)
    scoped_context_cases(add)
    structure_cases(add)
    provenance_cases(add)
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
    from run_translation_context import normalize_prompt
    for (case, _), received in zip(cases, actual):
        if case["op"] == "context_prompt" and received["ok"]:
            received["data"] = normalize_prompt(received["data"])
        elif case["op"] == "structure" and received["ok"]:
            if received["data"][1].startswith("Аномально высокая степень сжатия"):
                received["data"][1] = "Аномально высокая степень сжатия"
        elif case["op"] == "restore_document" and received["ok"]:
            received["data"] = str(BeautifulSoup(received["data"], "html.parser"))
    failures=[dict(case=case,expected=expected,actual=received) for (case,expected),received in zip(cases,actual)
        if received!=expected and (expected["ok"] or received["ok"])]
    report=dict(total=len(cases),passed=len(cases)-len(failures),failed=len(failures),failures=failures)
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("BATCH_PROTOCOL",json.dumps({k:v for k,v in report.items() if k!="failures"}))
    if failures:raise SystemExit(1)

if __name__=="__main__":
    main()
