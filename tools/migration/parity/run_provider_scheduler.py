"""Differential replay of the original key manager and request scheduler."""
import argparse
import ast
import asyncio
from collections import deque
from dataclasses import dataclass, asdict
import json
from pathlib import Path
import random
import subprocess
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[3]
API=ROOT/"src/full_cycle_app/translation/gemini/api"

class Clock:
    def __init__(self,now=100.0):
        self.now=now
    def __call__(self):
        return self.now
    async def sleep(self,delay):
        self.now+=delay

def original(path,env,keep):
    tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
    tree.body=[node for node in tree.body if keep(node)]
    exec(compile(tree,str(path),"exec"),env)

def load(clock):
    env=dict(asyncio=asyncio,random=random,threading=threading,
             time=type("Time",(),{"monotonic":staticmethod(clock)}),
             deque=deque,dataclass=dataclass,PatientLock=threading.RLock)
    original(API/"errors.py",env,lambda n:isinstance(n,(ast.ImportFrom,ast.ClassDef)))
    original(API/"request_scheduler.py",env,lambda n:not isinstance(n,(ast.Import,ast.ImportFrom)))
    original(API/"managers.py",env,lambda n:isinstance(n,ast.ClassDef) and n.name=="ApiKeyManager")
    cls=env["ApiRequestScheduler"]
    # Registry-created schedulers receive the same deterministic test clock.
    env["ApiRequestScheduler"]=lambda *a,**kw:cls(*a,clock=clock,sleep_func=clock.sleep,**kw)
    return env

def pool(v):
    env=load(Clock())
    p=env["ApiKeyManager"](v["keys"])
    methods={"next":"get_next_available_key","add":"add_keys","active":"update_active",
             "map":"update_map","get_map":"get_map","check":"check_key","usable":"get_usable_keys",
             "pause":"pause_key","resume":"resume_key","exhaust":"mark_key_exhausted",
             "release":"release_key","idle":"has_idle_keys","non_exhausted":"has_non_exhausted_keys",
             "counts":"get_status_counts"}
    output=[]
    for a in v["actions"]:
        op=a["op"]
        args=[a["keys"]] if op in ("add","active") else [a["map"]] if op=="map" else [a["key"]] if "key" in a else []
        output.append(getattr(p,methods[op])(*args))
    return dict(output=output,counts=p.get_status_counts())

def scheduler(v):
    clock=Clock(v.get("now",100.0));env=load(clock)
    s=env["ApiRequestScheduler"](v.get("rpm",0),tpm_limit=v.get("tpm",0),
        rps_limit=v.get("rps",0),aging_seconds=v.get("aging"))
    permits={};tickets={};output=[]
    for a in v["actions"]:
        op=a["op"];name=a.get("name","")
        result=None
        if op=="advance":clock.now+=a["seconds"]
        elif op in ("acquire","cancelled"):
            try:
                p=asyncio.run(s.acquire(a.get("role","translation"),token_cost=a.get("tokens",0),
                    is_cancelled=(lambda:True) if op=="cancelled" else None))
                permits[name]=p;result=asdict(p)
            except env["OperationCancelledError"]:result={"cancelled":True}
            except ValueError as exc:result={"error":str(exc)}
        elif op=="enqueue":
            with s.lock:
                ticket=s._register_waiter_locked(a["role"],clock(),a.get("tokens",0)).ticket
            tickets[name]=ticket;result=ticket
        elif op=="winner":
            with s.lock:
                w=s._winner_locked(clock());result=w.ticket if w else None
        elif op=="cancel":
            with s.lock:s._waiters.pop(tickets[name],None)
        elif op=="refund":result=s.refund(permits.get(name))
        elif op=="cooldown":result=s.apply_cooldown(a["seconds"])
        elif op=="reset":s.reset()
        elif op=="decrease":s.decrease_rpm(a["percentage"])
        elif op in ("rpm","tpm","rps"):getattr(s,"set_"+op)(a["value"])
        elif op=="delay":s.update_last_request_time(a["seconds"])
        elif op=="sync":s.sync_last_request_time(a["value"])
        elif op=="proceed":result=s.can_proceed()
        elif op=="snapshot":result=s.snapshot()
        else:raise AssertionError(op)
        output.append(result)
    return dict(output=output,snapshot=s.snapshot())

def registry(v):
    clock=Clock(v.get("now",100.0));env=load(clock)
    reg=env["ApiRequestSchedulerRegistry"]();output=[]
    for a in v["actions"]:
        op=a["op"];result=None
        if op=="advance":clock.now+=a["seconds"]
        elif op=="clear":reg.clear()
        elif op=="snapshot":result=reg.snapshot()
        else:
            s=reg.get_scheduler(a.get("provider",""),a.get("key",""),a.get("model",""),
                a.get("rpm",0),a.get("tpm",0),a.get("rps",0))
            if op=="get":result=s.snapshot()
            elif op=="decrease":s.decrease_rpm(a["percentage"])
            elif op=="acquire":result=asdict(asyncio.run(s.acquire(a.get("role","translation"),token_cost=a.get("tokens",0))))
            else:raise AssertionError(op)
        output.append(result)
    return dict(output=output,snapshot=reg.snapshot())

def act(op,**kw):return dict(op=op,**kw)

def fixtures():
    yield dict(op="pool",keys=["test-0001","test-0002","test-0001","test-0003"],actions=[
        act("counts"),act("next"),act("pause",key="test-0002"),act("next"),
        act("exhaust",key="test-0001"),act("idle"),act("usable"),act("counts"),
        act("resume",key="test-0002"),act("next"),act("next"),
        act("release",key="test-0003"),act("next"),act("add",keys=["","test-0003","test-0004"]),
        act("active",keys=["test-0004"]),act("map",map={"test-0004":"worker-4"}),
        act("get_map"),act("check",key="unknown"),act("counts"),act("non_exhausted"),
    ])
    yield dict(op="pool",keys=["test-only"],actions=[act("next"),act("exhaust",key="test-only"),act("pause",key="test-only"),act("counts"),act("idle"),act("non_exhausted"),act("release",key="test-only"),act("resume",key="test-only"),act("next")])
    for rpm,tpm,rps in [(60,100,0),(5,1000,0),(0,100,0),(0,0,2),(120,0,0.5),(0,0,0)]:
        cost=40 if tpm else 10
        yield dict(op="scheduler",now=100.0,rpm=rpm,tpm=tpm,rps=rps,actions=[
            act("snapshot"),act("acquire",name="a",tokens=cost),act("acquire",name="b",tokens=cost),
            act("refund",name="a"),act("snapshot"),act("refund",name="b"),act("refund",name="b"),
            act("acquire",name="c",tokens=cost),act("cooldown",seconds=3),act("decrease",percentage=25),
            act("acquire",name="d",role="repair_verify",tokens=cost),act("advance",seconds=61),
            act("snapshot"),act("delay",seconds=4),act("proceed"),act("advance",seconds=4),
            act("proceed"),act("reset"),act("snapshot"),act("cancelled",role="translation",tokens=cost),
            act("rpm",value=10),act("tpm",value=200),act("rps",value=1),act("sync",value=250),
            act("snapshot"),act("acquire",name="too-large",tokens=201),
        ])
    yield dict(op="scheduler",rpm=0,tpm=100,rps=0,now=100.0,actions=[
        act("acquire",name="a",tokens=60),act("acquire",name="b",tokens=60),act("snapshot"),
        act("refund",name="b"),act("snapshot"),act("acquire",name="c",tokens=100),act("snapshot"),
    ])
    yield dict(op="scheduler",rpm=60,tpm=100,rps=0,aging=2,now=100.0,actions=[
        act("enqueue",name="translation",role="translation"),act("advance",seconds=1),
        act("enqueue",name="verify",role="repair_verify"),act("winner"),act("snapshot"),
        act("advance",seconds=10),act("winner"),act("cancel",name="translation"),act("winner"),
        act("cancel",name="verify"),act("winner"),act("snapshot"),
    ])
    rng=random.Random(3107)
    for i in range(24):
        actions=[]
        for j in range(12):
            actions.extend([act("acquire",name=str(j),tokens=rng.randrange(1,80),role=rng.choice(["translation","glossary","repair_verify","warmup","missing_repair"])),
                            act("advance",seconds=rng.randrange(0,40)),act("snapshot")])
            if rng.randrange(3)==0:actions.append(act("refund",name=str(j)))
            if rng.randrange(5)==0:actions.append(act("cooldown",seconds=rng.randrange(0,20)))
        yield dict(op="scheduler",now=100.0,rpm=rng.choice([0,5,60,120]),tpm=rng.choice([100,200,500]),rps=rng.choice([0,0.1,2]),actions=actions)
    bucket=dict(provider="gemini",key="synthetic-key-0001",model="model-a")
    yield dict(op="registry",now=100.0,actions=[
        act("get",**bucket,rpm=10,tpm=100,rps=2),
        act("acquire",**bucket,rpm=20,tpm=200,rps=3,name="a",tokens=40),
        act("decrease",**bucket,rpm=20,tpm=200,rps=3,percentage=25),
        act("get",**bucket,rpm=30,tpm=500,rps=4),
        act("get",**dict(bucket,model="model-b"),rpm=20,tpm=500,rps=4),
        act("get",**dict(bucket,key="synthetic-key-0002"),rpm=3,tpm=80,rps=1),
        act("get",**bucket,rpm=2,tpm=50,rps=0.1),
        act("snapshot"),act("advance",seconds=70),act("snapshot"),act("clear"),act("snapshot"),
    ])

def normalize(v):
    if isinstance(v,float):return round(v,7)
    if isinstance(v,list):return [normalize(x) for x in v]
    if isinstance(v,tuple):return [normalize(x) for x in v]
    if isinstance(v,dict):return {k:normalize(x) for k,x in v.items()}
    return v

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    cases=list(fixtures())
    expected=[dict(ok=True,data=globals()[v["op"]](v)) for v in cases]
    proc=subprocess.run([str(args.candidate.resolve())],input="".join(json.dumps(v)+"\n" for v in cases),
                        encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in proc.stdout.splitlines()]
    assert len(actual)==len(cases)
    failures=[dict(case=v,expected=e,actual=a) for v,e,a in zip(cases,expected,actual) if normalize(e)!=normalize(a)]
    report=dict(status="FAIL" if failures else "PASS",cases=len(cases),actions=sum(len(v["actions"]) for v in cases),failures=failures,scope="original key pool, RPM/RPS/TPM scheduler, priority aging, refund and registry")
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
