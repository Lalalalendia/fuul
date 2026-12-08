"""Actual Python SQLite RpdLedger versus Rust, including cross-runtime file reuse."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[3]
SOURCE=ROOT/"src/full_cycle_app/translation/gemini/utils/rpd_ledger.py"

def load():
    module=ast.parse(SOURCE.read_text(encoding="utf-8"),filename=str(SOURCE))
    module.body=[n for n in module.body if not (isinstance(n,ast.ImportFrom) and n.module=="full_cycle_app.common.performance")]
    def connect(*args,profile_label=None,**kwargs):return sqlite3.connect(*args,**kwargs)
    env={"profiled_sqlite_connect":connect}
    exec(compile(module,str(SOURCE),"exec"),env)
    return env["RpdLedger"]

def close(ledger):
    # The original close_thread_connection intentionally does not close pooled handles.
    while not ledger._pool.empty():
        ledger._pool.get_nowait().close()

def scope(a):
    return dict(model_id=a.get("model",""),provider=a.get("provider",""),since=a.get("since",0.0),
                shared_request_counter=a.get("shared",False),provider_model_ids=a.get("models",[]))

def execute(ledger,a):
    key=a.get("key","");model=a.get("model","");provider=a.get("provider","")
    op=a["op"]
    if op=="count":return ledger.count_requests(key,**scope(a))
    if op=="consume":return list(ledger.try_consume(key,**scope(a),limit=a.get("limit",0),
                                                   required=a.get("required",0),now=a["now"]))
    if op=="timestamps":return ledger.get_timestamps(key,model)
    if op=="import":return ledger.import_legacy_records(key,provider=provider,model_id=model,records=a["records"])
    raise AssertionError(op)

def run_python(cls,path,actions):
    ledger=cls(path);output=[]
    try:
        for a in actions:
            if a["op"]=="reopen":
                close(ledger);ledger=cls(path);output.append(None)
            else:output.append(execute(ledger,a))
    finally:close(ledger)
    return output

def logical(path):
    conn=sqlite3.connect(path)
    try:
        schema=conn.execute("PRAGMA table_info(request_ledger)").fetchall()
        indexes=sorted(r[1] for r in conn.execute("PRAGMA index_list(request_ledger)"))
        rows=conn.execute("SELECT request_id,key_hash,provider,model_id,started_at FROM request_ledger").fetchall()
        normalized=[]
        ids=set()
        for rid,key,provider,model,ts in rows:
            assert rid not in ids;ids.add(rid)
            assert re.fullmatch(r"[a-f0-9]{64}",key),key
            if re.fullmatch(r"[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}",rid):rid="<generated-v4>"
            normalized.append((rid,key,provider,model,ts))
        return dict(schema=schema,indexes=indexes,rows=sorted(normalized))
    finally:conn.close()

def cases():
    key="synthetic-key-a"
    def a(op,**kwargs):return dict({"op":op,"key":key,"provider":"gemini","model":"m1","since":100.0},**kwargs)
    # Pruning, strict boundary, reserve (required != charged), persistence and
    # sharing across model cards without sharing other providers or keys.
    legacy=[90,100,101.125,101.125,{"ts":"102.5","id":"legacy-explicit"},None,{"ts":"bad"}, {"ts":-9000}]
    seed=[a("import",records=legacy),a("import",records=legacy),a("import",model="m2",records=[103]),
          a("import",provider="other",model="m3",records=[104])]
    yield seed,[
        a("import",records=legacy),a("import",model="m4",records=[103.125,103.125,{"ts":"104.25","id":"new-legacy-id"}]),
        a("count"),a("timestamps"),a("consume",limit=4,required=2,now=110),
        a("consume",limit=5,required=2,now=111),a("count"),a("timestamps"),
        a("consume",limit=5,required=2,now=112),a("reopen"),a("count"),
        a("count",shared=True,models=["m1","m2","m2",""]),a("count",shared=True,models=[]),
        a("consume",model="m2",shared=True,models=["m1","m2"],limit=6,required=1,now=113),
        a("consume",model="m1",shared=True,models=["m1","m2"],limit=6,required=1,now=114),
        a("consume",key="synthetic-key-b",limit=0,required=99,now=115),
        a("consume",model="m2",since=112,limit=1,required=1,now=120),a("timestamps",model="m2")
    ]
    yield [],[a("count"),a("import",records=[101.125,101.125,{"ts":102,"id":"fresh-legacy"}]),
              a("import",records=[101.125,101.125,{"ts":102,"id":"fresh-legacy"}]),
              a("consume",limit=5,required=1,now=110),a("reopen"),a("timestamps")]
    rng=random.Random(3107)
    for i in range(12):
        ops=[];now=10000
        for j in range(50):
            now+=rng.randint(0,600)
            action=a(rng.choice(["count","consume","consume","timestamps"]),
                key=rng.choice([key,"synthetic-key-b"]),model=rng.choice(["m1","m2","m3"]),
                provider=rng.choice(["gemini","other"]),since=float(now-rng.choice([60,3600,86400])),
                shared=rng.choice([True,False]),models=rng.choice([["m1","m2"],["m3"],[]]),
                limit=rng.choice([0,2,5,20]),required=rng.randint(1,4),now=float(now))
            ops.append(action)
            if j%13==0:ops.append(a("reopen"))
        yield seed,ops

def main():
    sys.stdout.reconfigure(encoding="utf-8");sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    cls=load();failures=[];total=0;actions_count=0
    with tempfile.TemporaryDirectory(prefix="fuul-rpd-parity-") as tmp:
        for index,(seed,actions) in enumerate(cases()):
            folder=Path(tmp)/str(index);folder.mkdir()
            ref=folder/"python.sqlite3";candidate=folder/"rust.sqlite3"
            # Both databases start from the original Python-created schema and legacy data.
            run_python(cls,ref,seed)
            if seed:run_python(cls,candidate,seed)
            expected=run_python(cls,ref,actions)
            proc=subprocess.run([str(args.candidate.resolve()),str(candidate)],input=json.dumps(actions),
                                encoding="utf-8",capture_output=True,check=True,timeout=60)
            actual=json.loads(proc.stdout)
            a,b=logical(ref),logical(candidate)
            if expected!=actual or a!=b:
                failures.append(dict(index=index,expected=expected,actual=actual,python_db=a,rust_db=b))
            # The original Python code must be able to reopen the Rust-written DB.
            check=[dict(op="timestamps",key="synthetic-key-a",model="m1"),dict(op="count",key="synthetic-key-a",model="m1",provider="gemini")]
            if run_python(cls,ref,check)!=run_python(cls,candidate,check):
                failures.append(dict(index=index,error="Python reopen mismatch"))
            # Explicitly compare no plaintext key in durable rows.
            assert all(row[1]!= "synthetic-key-a" for row in b["rows"])
            total+=1;actions_count+=len(actions)
    report=dict(status="FAIL" if failures else "PASS",cases=total,actions=actions_count,failures=failures,scope="original SQLite RPD ledger, shared/individual counting, reserve, pruning and interoperability")
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
