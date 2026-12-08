"""Replay original network-controller and RPD window methods with explicit clocks."""
import argparse
import ast
import asyncio
from collections import deque
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import subprocess
import sys
import threading
from types import SimpleNamespace
import pytz

ROOT=Path(__file__).resolve().parents[3]
API=ROOT/"src/full_cycle_app/translation/gemini/api"
STORE=ROOT/"src/full_cycle_app/translation/gemini/utils/settings_store"
from run_provider_scheduler import Clock, load, normalize

def network(v):
    clock=Clock(v.get("now",100.0));env=load(clock)
    c=env["ApiNetworkController"](**v["config"],clock=clock,sleep_func=clock.sleep,
        jitter_func=lambda delay:delay*v.get("jitter",1.0))
    permits={};tickets={};output=[]
    for a in v["actions"]:
        op=a["op"];name=a.get("name","");role=a.get("role","translation");result=None
        if op=="advance":clock.now+=a["seconds"]
        elif op=="limits":c.update_base_limits(a["max_inflight"],a["start_interval_seconds"])
        elif op=="snapshot":result=c.snapshot()
        elif op=="enqueue":
            with c.lock:
                ticket=c._next_ticket;c._next_ticket+=1
                c._waiters[ticket]=env["_SchedulerWaiter"](ticket,role,
                    env["REQUEST_ROLE_PRIORITIES"].get(role,5),clock(),len(c._waiters)+1)
            tickets[name]=ticket;result=ticket
        elif op=="winner":
            with c.lock:
                w=c._winner_locked(clock());result=w.ticket if w else None
        elif op=="cancel":
            with c.lock:c._waiters.pop(tickets[name],None)
        elif op in ("acquire","blocked"):
            calls=0
            def cancelled():
                nonlocal calls
                calls+=1
                return op=="blocked" and calls>1
            try:
                p=asyncio.run(c.acquire(role,is_cancelled=cancelled))
                permits[name]=p;result=asdict(p)
            except env["OperationCancelledError"]:result={"cancelled":True}
        elif op=="finish":result=c.finish(permits.get(name),a.get("outcome","neutral"),retry_after=a.get("retry_after",0.0))
        else:raise AssertionError(op)
        output.append(result)
    return dict(output=output,snapshot=c.snapshot(),now=clock.now)

def registry(v):
    clock=Clock(v.get("now",100.0));env=load(clock)
    cls=env["ApiNetworkController"]
    env["ApiNetworkController"]=lambda *a,**kw:cls(*a,clock=clock,sleep_func=clock.sleep,**kw)
    reg=env["ApiNetworkControllerRegistry"]();output=[]
    for a in v["actions"]:
        op=a["op"];result=None
        if op=="advance":clock.now+=a["seconds"]
        elif op=="clear":reg.clear()
        elif op=="snapshot":result=reg.snapshot()
        elif op=="get":result=reg.get_controller(a.get("identity",""),a["max_inflight"],a["start_interval_seconds"]).snapshot()
        else:raise AssertionError(op)
        output.append(result)
    return dict(output=output,snapshot=reg.snapshot())

def settings_methods(path,cls_name,names,env):
    tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls_name)
    cls.bases=[];cls.body=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names]
    assert len(cls.body)==len(names),(cls_name,len(cls.body),names)
    exec(compile(ast.Module(body=[cls],type_ignores=[]),str(path),"exec"),env)
    return env[cls_name]

def quota(v):
    now=v["now"];policy=v["policy"];available=v.get("timezone_available",True)
    # Actual Python methods, with datetime.now frozen and host-local display UTC.
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime.fromtimestamp(now,tz or timezone.utc)
    providers={"gemini":{"reset_policy":policy}}
    env=dict(datetime=FrozenDateTime,timedelta=timedelta,timezone=timezone,pytz=pytz,PYTZ_AVAILABLE=available,
        time=SimpleNamespace(time=lambda:now),api_config=SimpleNamespace(api_providers=lambda:providers,
            default_reset_policy=lambda:{"type":"rolling","duration_hours":24}))
    P=settings_methods(STORE/"persistence.py","PersistenceOperations",{"_request_window_start"},env)
    K=settings_methods(STORE/"keys.py","KeysOperations",{"_get_status_for_model","is_key_limit_active","get_key_reset_time_str"},env)
    start=P()._request_window_start(policy,now=now)
    info={"provider":"gemini","status_by_model":{"m":{"exhausted_at":v.get("exhausted_at"),"exhausted_level":v.get("level",0)}}}
    active=K().is_key_limit_active(info,"m")
    # Execute the original next-reset body with the presentation-only strftime
    # return replaced by epoch conversion, to compare seconds rather than host UI.
    tree=ast.parse((STORE/"keys.py").read_text(encoding="utf-8"))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="KeysOperations")
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="get_key_reset_time_str")
    class Epoch(ast.NodeTransformer):
        def visit_Return(self,node):
            src=ast.unparse(node.value)
            if "local_reset_time.strftime" in src:
                return ast.copy_location(ast.Return(value=ast.parse("reset_time_utc.timestamp()",mode="eval").body),node)
            if isinstance(node.value,ast.Constant) and isinstance(node.value.value,str):
                return ast.copy_location(ast.Return(value=ast.Constant(None)),node)
            return node
    method=Epoch().visit(method)
    # Preserve the original method's handling of invalid daily zones, but silence
    # diagnostic print (probe protocol is JSONL).
    env["print"]=lambda *a,**kw:None
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method],type_ignores=[])),"next_reset","exec"),env)
    reset=env["get_key_reset_time_str"](K(),info,"m")
    return dict(start=start,active=active,next=reset)

def budget(v):
    providers=v["providers"]
    env=dict(api_config=SimpleNamespace(api_providers=lambda:providers,default_reset_policy=lambda:{"type":"rolling","duration_hours":24}))
    P=settings_methods(STORE/"persistence.py","PersistenceOperations",{"_provider_budget_spec"},env)
    provider,config,policy,shared,ids=P()._provider_budget_spec(v["key_info"],v["model"])
    return dict(provider=provider,config=config,policy=policy,shared=shared,model_ids=sorted(ids))

def act(op,**kw):return dict(op=op,**kw)

def fixtures():
    base=dict(max_inflight=4,start_interval_seconds=0.2)
    for failure in ("network_error","provider_error"):
        for jitter in (0.85,1.0,1.15):
            actions=[]
            for i in range(3):
                actions.extend([act("acquire",name=str(i)),act("finish",name=str(i),outcome=failure,retry_after=5)])
            actions.extend([act("snapshot"),act("blocked",name="blocked"),act("advance",seconds=65),
                act("acquire",name="probe"),act("blocked",name="second-probe"),
                act("finish",name="probe",outcome="success"),act("finish",name="probe",outcome=failure)])
            for j in range(24):
                actions.extend([act("acquire",name="r"+str(j)),act("finish",name="r"+str(j),outcome="success")])
            actions.extend([act("limits",max_inflight=8,start_interval_seconds=0.1),act("snapshot")])
            yield dict(op="network",config=base,jitter=jitter,actions=actions)
    yield dict(op="network",config=dict(max_inflight=2,start_interval_seconds=0.1),actions=[
        act("acquire",name="a"),act("acquire",name="b"),act("blocked",name="c"),
        act("finish",name="a",outcome="neutral"),act("acquire",name="d"),act("snapshot"),
        act("finish",name="b",outcome="success"),act("finish",name="d",outcome="neutral"),
        act("finish",name="d",outcome="network_error"),
        act("enqueue",name="old",role="translation"),act("advance",seconds=0.5),
        act("enqueue",name="urgent",role="repair_verify"),act("winner"),act("advance",seconds=10),
        act("winner"),act("cancel",name="old"),act("winner"),act("cancel",name="urgent"),act("snapshot")])
    rng=random.Random(3107)
    for i in range(12):
        actions=[]
        for j in range(30):
            actions.extend([act("acquire",name=str(j),role=rng.choice(["translation","repair_verify","warmup"])),
                act("finish",name=str(j),outcome=rng.choice(["success","success","neutral","network_error","provider_error"]),
                    retry_after=rng.randint(0,10)),act("snapshot")])
            if j%7==0:actions.append(act("limits",max_inflight=rng.randint(1,8),start_interval_seconds=rng.choice([0,0.2,0.5])))
        yield dict(op="network",config=dict(base,circuit_threshold=2,rolling_window=8,health_min_samples=4,
            recovery_successes=2,circuit_base_delay=1.0,max_circuit_delay=10.0),actions=actions)
    yield dict(op="registry",actions=[act("get",identity="s1",max_inflight=5,start_interval_seconds=0.2),
        act("get",identity="s1",max_inflight=3,start_interval_seconds=0.1),
        act("get",identity="s2",max_inflight=9,start_interval_seconds=0),
        act("snapshot"),act("advance",seconds=5),act("clear"),act("snapshot")])
    # Before, at, and after midnight reset, including both US DST transitions.
    def epoch(s):return datetime.fromisoformat(s).timestamp()
    policies=[
        {"type":"rolling","duration_hours":24},{"type":"rolling","duration_hours":9999},
        {"type":"daily","timezone":"America/Los_Angeles","reset_hour":0,"reset_minute":1},
        {"type":"daily","timezone":"Europe/Amsterdam","reset_hour":3,"reset_minute":10},
        {"type":"daily","timezone":"UTC","reset_hour":0,"reset_minute":1},
        {"type":"daily","timezone":"No/Such_Zone","reset_hour":0,"reset_minute":1},
        {"type":"unknown"},
    ]
    for date in ["2026-03-08T07:59:59+00:00","2026-03-08T08:01:00+00:00",
                 "2026-03-08T10:01:00+00:00","2026-11-01T08:59:00+00:00",
                 "2026-11-01T09:00:00+00:00","2026-12-09T08:00:59+00:00",
                 "2026-12-09T08:01:00+00:00","2026-12-09T08:01:01+00:00"]:
        now=epoch(date)
        for policy in policies:
            for age,level,available in [(0,2,True),(3600,2,True),(90000,2,True),(0,1,True),(None,2,True),(3600,2,False)]:
                yield dict(op="quota",policy=policy,now=now,exhausted_at=None if age is None else now-age,
                           level=level,timezone_available=available)
    packaged=json.loads((ROOT/"src/full_cycle_app/resources/translation/api_providers.json").read_text(encoding="utf-8"))
    for name in [*packaged,"unknown",""]:
        yield dict(op="budget",providers=packaged,key_info={"provider":name},model="m")
    yield dict(op="budget",providers={},key_info={},model="")

def main():
    sys.stdout.reconfigure(encoding="utf-8");sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser();p.add_argument("--candidate",required=True,type=Path);p.add_argument("--out",required=True,type=Path)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    cases=list(fixtures())
    expected=[dict(ok=True,data=globals()[v["op"]](v)) for v in cases]
    proc=subprocess.run([str(args.candidate.resolve())],input="".join(json.dumps(v)+"\n" for v in cases),
                        encoding="utf-8",capture_output=True,check=True,timeout=120)
    actual=[json.loads(line) for line in proc.stdout.splitlines()]
    assert len(actual)==len(cases)
    failures=[dict(case=v,expected=e,actual=a) for v,e,a in zip(cases,expected,actual) if normalize(e)!=normalize(a)]
    report=dict(status="FAIL" if failures else "PASS",cases=len(cases),actions=sum(len(v.get("actions",[])) for v in cases),
                failures=failures,scope="original adaptive network controller, circuit breaker, daily and rolling RPD windows")
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
