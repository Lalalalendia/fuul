"""Original quality store vs Rust; both sides use actual SQLite project files."""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"src"))
from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore

def normalize(value):
    if isinstance(value,list):
        return [normalize(v) for v in value]
    if isinstance(value,tuple):
        return [normalize(v) for v in value]
    if isinstance(value,dict):
        result={}
        for key,item in value.items():
            if key=="created_at":
                continue
            if key=="resolved_at":
                result[key]=item is not None
            elif key in ("evidence_json","metadata_json") and isinstance(item,str):
                result[key]=json.loads(item)
            else:
                result[key]=normalize(item)
        return result
    return value

def execute(store,op):
    action=op["op"]
    rev=op.get("revision")
    if action=="source":
        return store.get_or_register_source_snapshot(op["path"],op["source"])
    if action=="units":
        return store.list_source_units(op["document"])
    if action=="record":
        return store.record_translation_with_provenance(op["path"],op["source"],op["translated"],
            op["suffix"],provider_id=op.get("provider"),document_id=op.get("document"),
            provenance=op.get("provenance"),quality_status=op["status"])
    if action=="revision":
        return store.get_revision(rev)
    if action=="revisions":
        return store.list_revisions(op["path"])
    if action=="provenance":
        return store.list_translation_provenance(rev)
    if action=="validate":
        return store.validate_translation_provenance(op["document"],op["provenance"])
    if action=="status":
        return store.set_quality_status(rev,op["status"])
    if action=="semantic_audit":
        from full_cycle_app.translation.gemini.utils.semantic_auditor import persist_semantic_audit
        return persist_semantic_audit(store,rev,op["audit"])
    if action=="add_findings":
        return store.add_findings(rev,op["findings"])
    if action=="findings":
        return (store.get_unresolved_findings if op.get("unresolved") else store.get_findings)(rev)
    if action=="resolve":
        return store.resolve_findings(op["ids"])
    raise AssertionError(action)

def scenario(store):
    operations=[]; expected=[]
    def run(action,**kw):
        op=dict(op=action,**kw)
        operations.append(op)
        try:
            value=execute(store,op)
        except (ValueError,KeyError,sqlite3.Error,RuntimeError) as error:
            expected.append({"ok":False})
            return None
        expected.append({"ok":True,"data":normalize(value)})
        return value
    source="<html><body><h1>第一章</h1><p>原文第一段。</p><p>原文第二段。</p></body></html>"
    path="book/chapter_1.xhtml"
    document,units=run("source",path="/book\\chapter_1.xhtml",source=source)
    run("source",path=path,source=source)
    other,_=run("source",path="book/chapter_2.xhtml",source=source)
    run("units",document=document)
    visible=[unit for unit in units if unit["translation_order"] is not None]
    assert len(visible)>=2
    edges=[]
    for i,unit in enumerate(visible):
        slot="merge" if i<2 else f"s{i}"
        edges.append(dict(source_unit_id=unit["source_unit_id"],source_text=unit["source_text"],
            target_slot_id=slot,target_fragment_id="f-"+slot,translated_text="Общий текст" if i<2 else "Последняя часть",
            alignment_kind="MERGED" if i<2 else "EXACT",part_index=i,part_count=2 if i<2 else 1))
    base=dict(path=path,source=source,translated="<p>Перевод</p>",suffix="_ru.xhtml",provider="Gemini",document=document,
        provenance=edges,status="review_required")
    run("validate",document=document,provenance=edges)
    revision=run("record",**base)
    assert isinstance(revision,int)
    run("record",**dict(base,status="accepted"))
    run("revision",revision=revision)
    run("provenance",revision=revision)
    run("validate",document=other,provenance=edges)
    # Rollback a newly inserted revision and a replacement of an existing graph.
    run("record",**dict(base,translated="bad",provenance=edges[:-1]))
    wrong=[dict(edge) for edge in edges]
    wrong[1]["translated_text"]="Другое"
    run("record",**dict(base,provenance=wrong))
    run("record",**dict(base,document=other))
    run("provenance",revision=revision)
    run("revisions",path=path)
    finding=dict(code="TERM",severity="warning",message="Проверка",source_unit_id=visible[0]["source_unit_id"],evidence={"z":1,"a":"文"})
    ids=run("add_findings",revision=revision,findings=[finding,finding])
    assert ids[0]==ids[1]
    run("add_findings",revision=revision,findings=[dict(finding,code="NEW"),dict(finding,source_unit_id=other+":000000")])
    run("findings",revision=revision,unresolved=True)
    run("resolve",ids=ids)
    run("findings",revision=revision,unresolved=False)
    run("add_findings",revision=revision,findings=[finding])
    run("status",revision=revision,status="accepted")
    run("record",**base)
    run("revision",revision=revision)
    audit_warning=dict(completed=False,findings=[dict(code="SEMANTIC_AUDIT_UNAVAILABLE",severity="warning",
        message="Аудит недоступен",source_unit_id=None,evidence={"uncertain":True})],auditor={"provider_id":"Gemini","model_id":"fixture"})
    audit_high=dict(completed=True,findings=[dict(code="SEMANTIC_NEGATION",severity="high",
        message="Потеряно отрицание",source_unit_id=visible[0]["source_unit_id"],evidence={"repair_allowed":True})],
        auditor={"provider_id":"Gemini","model_id":"fixture"})
    run("semantic_audit",revision=revision,audit=None)
    run("semantic_audit",revision=revision,audit=audit_warning)
    run("revision",revision=revision)
    run("semantic_audit",revision=revision,audit=audit_warning)
    run("semantic_audit",revision=revision,audit={"completed":True,"findings":[]})
    run("revision",revision=revision)
    run("semantic_audit",revision=revision,audit=audit_high)
    run("revision",revision=revision)
    run("semantic_audit",revision=revision,audit={"completed":True,"findings":[]})
    run("revision",revision=revision)
    unresolved=run("findings",revision=revision,unresolved=True)
    run("resolve",ids=[row["finding_id"] for row in unresolved])
    run("semantic_audit",revision=revision,audit={"completed":True,"findings":[]})
    run("revision",revision=revision)
    run("status",revision=revision,status="invalid")
    run("revisions",path=path)
    return operations,expected

def db_tables(path):
    with sqlite3.connect(path) as conn:
        return {name:conn.execute(f"PRAGMA table_info({name})").fetchall()
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    py_dir=args.out/"python";rs_dir=args.out/"rust"
    py=TranslationQualityStore(str(py_dir))
    try:
        ops,expected=scenario(py)
    finally:
        py.close()
    process=subprocess.run([str(args.candidate.resolve()),str(rs_dir.resolve())],
        input="".join(json.dumps(op,ensure_ascii=False)+"\n" for op in ops),
        text=True,encoding="utf-8",capture_output=True,check=True)
    actual=[normalize(json.loads(line)) for line in process.stdout.splitlines()]
    assert len(actual)==len(expected)
    failures=[dict(index=i,op=op,expected=want,actual=got) for i,(op,want,got) in enumerate(zip(ops,expected,actual)) if want!=got]
    assert db_tables(py_dir/"translation_quality.sqlite")==db_tables(rs_dir/"translation_quality.sqlite")
    # Exercise each implementation's reader against the other's final DB.
    revision=next(value["data"] for op,value in zip(ops,expected)
                  if op["op"]=="record" and value["ok"])
    path=next(op["path"] for op in ops if op["op"]=="record")
    document=next(op["document"] for op in ops if op["op"]=="record")
    checks=[dict(op="units",document=document),dict(op="revision",revision=revision),
            dict(op="revisions",path=path),dict(op="provenance",revision=revision),
            dict(op="findings",revision=revision,unresolved=False),
            dict(op="findings",revision=revision,unresolved=True)]
    original=TranslationQualityStore(str(py_dir))
    reopened=TranslationQualityStore(str(rs_dir))
    try:
        final=[{"ok":True,"data":normalize(execute(original,op))} for op in checks]
        from_rust=[{"ok":True,"data":normalize(execute(reopened,op))} for op in checks]
    finally:
        original.close()
        reopened.close()
    reverse=subprocess.run([str(args.candidate.resolve()),str(py_dir.resolve())],
        input="".join(json.dumps(op,ensure_ascii=False)+"\n" for op in checks),
        text=True,encoding="utf-8",capture_output=True,check=True)
    from_python=[normalize(json.loads(line)) for line in reverse.stdout.splitlines()]
    assert len(from_python)==len(checks)
    for direction,results in (("python_reads_rust",from_rust),("rust_reads_python",from_python)):
        for op,want,got in zip(checks,final,results):
            if want!=got:
                failures.append(dict(direction=direction,op=op,expected=want,actual=got))
    total=len(expected)+2*len(checks)
    summary=dict(total=total,passed=total-len(failures),failed=len(failures))
    (args.out/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    (args.out/"failures.json").write_text(json.dumps(failures,ensure_ascii=False,indent=2),encoding="utf-8")
    print("QUALITY_STORE",json.dumps(summary),flush=True)
    if failures:
        print(json.dumps(failures[:3],ensure_ascii=True))
        raise SystemExit(1)

if __name__=="__main__":
    main()
