"""Run the original Gemini call_api response branches against synthetic chunks."""
import argparse
import ast
import asyncio
import codecs
import json
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[3]
API=ROOT/"src/full_cycle_app/translation/gemini/api"
HANDLER=API/"handlers/gemini.py"
STATS=("frames","bytes","json_objects","candidates","parts","text_parts","answer_chars",
       "thought_chars","collected_chars","tseg_count","finish_reason","usage")

class ClientError(Exception):pass
class ServerTimeoutError(ClientError):pass

def load():
    env=dict(asyncio=asyncio,codecs=codecs,json=json,re=re,time=time,
             aiohttp=SimpleNamespace(ClientError=ClientError,ServerTimeoutError=ServerTimeoutError),
             traceback=SimpleNamespace(print_exc=lambda:None))
    exec(compile(ast.parse((API/"errors.py").read_text(encoding="utf-8")),str(API/"errors.py"),"exec"),env)
    tree=ast.parse(HANDLER.read_text(encoding="utf-8"),filename=str(HANDLER))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="GeminiApiHandler")
    original=next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="call_api")
    outer=next(n for n in original.body if isinstance(n,ast.Try) and isinstance(n.body[0],ast.AsyncWith))
    branch=next(n for n in outer.body[0].body if isinstance(n,ast.If) and ast.unparse(n.test)=="use_stream")
    wrapper=ast.parse("async def consume(self,response,use_stream,diagnostics):\n"
        "    debug=False\n    log_prefix='synthetic'\n    transport_trace={'last_stage':'RESPONSE_HEADERS'}\n"
        "    stream_idle_timeout=120.0\n    stream_log_interval=1.0\n").body[0]
    wrapper.body.append(ast.Try(body=[branch],handlers=outer.handlers,orelse=[],finalbody=[]))
    keep={"_provider_error_reasons","_decode_json_string_prefix","_extract_partial_answer_from_json_prefix",
          "_read_nonstream_response","_iter_stream_chunks_with_idle_timeout"}
    cls.bases=[];cls.body=[n for n in cls.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in keep]
    cls.body.append(wrapper)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),str(HANDLER),"exec"),env)
    Handler=env["GeminiApiHandler"]
    Handler._post_task_stage=lambda *a,**kw:None
    Handler._record_transport_stage=lambda self,state,prefix,stage,detail="":state.update(last_stage=stage)
    Handler._format_stream_progress=lambda *a,**kw:"progress"
    Handler._transport_stall_detail=lambda *a,**kw:"stall"
    Handler._transport_failure_stage=lambda *a,**kw:"RESPONSE_BODY"
    async def heartbeat(self,prefix,stats,stop):await stop.wait()
    Handler._stream_progress_heartbeat=heartbeat
    return env,Handler

class Content:
    def __init__(self,v):self.v=v
    async def iter_any(self):
        for chunk in self.v["chunks"]:yield bytes(chunk)
        if self.v.get("end")=="stall":raise asyncio.TimeoutError()
        if self.v.get("end")=="network":raise ClientError("synthetic transport")

class Diagnostics:
    def __init__(self):self.progress=None
    def record_provider_response(self,raw,usage=None,transport_meta=None):
        if transport_meta and all(k in transport_meta for k in STATS):
            self.progress={k:transport_meta[k] for k in STATS}
    def record_text_artifact(self,*a):pass

def expected(v,env,Handler):
    h=Handler();h.worker=SimpleNamespace(model_id=v.get("model","model"))
    diagnostics=Diagnostics()
    response=SimpleNamespace(content=Content(v),content_length=v.get("content_length"))
    try:
        text=asyncio.run(h.consume(response,v.get("stream",False),diagnostics))
        outcome=dict(status="ok",text=text)
    except Exception as exc:
        names={"PartialGenerationError":"PARTIAL_GENERATION","NetworkError":"NETWORK",
               "TransportStalledError":"NETWORK","ContentFilterError":"CONTENT_FILTER",
               "ValidationFailedError":"VALIDATION","ProviderUnavailableError":"PROVIDER_UNAVAILABLE"}
        outcome=dict(status="error",kind=names.get(type(exc).__name__,"API_ERROR"),
            **{k:getattr(exc,k,None) for k in ("partial_text","reason","delay_seconds","transport_stage",
                "http_status","provider_status","provider_reason","failure_stage","model_id")},
            network_partial=bool(getattr(exc,"is_network_partial",False)))
    return dict(ok=True,data=dict(outcome=outcome,progress=diagnostics.progress))

def frame(text="",reason=None,thought=False,usage=None,extra=None):
    parts=[dict(text=text,thought=thought)]
    cand=dict(content=dict(parts=parts))
    if reason is not None:cand["finishReason"]=reason
    v=dict(candidates=[cand])
    if usage is not None:v["usageMetadata"]=usage
    if extra is not None:v["candidates"].append(extra)
    return v

def wire(v):
    return json.dumps(v,ensure_ascii=False,separators=(",",":")).encode("utf-8")

def chunks(raw,size):
    return [list(raw[i:i+size]) for i in range(0,len(raw),size)]

def case(raw,stream=True,size=7,end="eof",length=None):
    return dict(stream=stream,chunks=chunks(raw,size),end=end,content_length=length,model="gemini-test")

def fixtures():
    normal=[frame("hidden",thought=True),frame("Текст TSE"),frame("G_000001 中文 😀",extra={"content":{"parts":[{"text":"ignore candidate 2"}]}}),
            frame("!",reason="STOP",usage={"promptTokenCount":50,"candidatesTokenCount":10})]
    for size in (1,2,3,7,32,1000):
        yield case(wire(normal),size=size)
    for reason in ("STOP","MAX_TOKENS","SAFETY","PROHIBITED_CONTENT",None,"OTHER"):
        for text in ("","частичный перевод"):
            for stream in (True,False):
                raw=wire([frame(text,reason)] if stream else frame(text,reason))
                yield case(raw,stream=stream,size=3)
    for stream in (True,False):
        yield case(wire([{"promptFeedback":{"blockReason":"SAFETY"}}] if stream else {"promptFeedback":{"blockReason":"SAFETY"}}),stream=stream)
        yield case(wire([{"usageMetadata":{"totalTokenCount":11}}] if stream else {}),stream=stream)
    for error in (
        {"error":{"code":503,"status":"UNAVAILABLE","message":"busy","z":{"reason":"FIRST"},"a":{"reason":"SECOND"}}},
        {"error":{"code":503,"status":"INTERNAL","message":"high demand"}},
        {"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"quota"}},
        {"error":{"code":500,"status":"INTERNAL","message":"failure"}},
        {"error":{"message":"unknown"}},
    ):
        for prefix in ([],[frame("уже есть текст")]):
            yield case(wire(prefix+[error]),size=5)
    for end in ("stall","network"):
        for raw in (b"",wire([frame("thinking",thought=True)])[:-1],wire([frame("ответ")])[:-1]):
            yield case(raw,size=5,end=end)
        for raw in (b"",b'{"candidates":[{"content":{"parts":[{"text":"received answer',wire(frame("finished","STOP"))):
            yield case(raw,stream=False,end=end)
    # A complete answer frame followed by physically incomplete UTF-8.
    for prefix in (b"[",b"["+wire(frame("ответ"))+b","):
        yield case(prefix+b'{"text":"\xf0\x9f',size=1)
    for raw in (b'{"candidates":[{"content":{"parts":[{"text":"received\\nanswer',
                b'{"candidates":[{"content":{"parts":[{"text":"thought","thought":true}',
                b'{"not": broken}',b'{"text":"valid prefix\\u4e2d\\u6587\\',
                b'{"text":"prefix\\u12',b'{"text":"abc"} trailing',b'{"text":"unfinished'):
        for length in (None,len(raw)+10):
            yield case(raw,stream=False,length=length)
    yield case(b'\xef\xbb\xbf'+wire(frame("BOM","STOP")),stream=False)
    yield case(wire([frame("first"),frame("last","STOP")])[:-1],size=4)
    rng=random.Random(3107)
    for i in range(24):
        frames=[frame(rng.choice(["русский","中文","TSEG_","😀","\n",""]),thought=rng.choice([True,False])) for _ in range(10)]
        frames.append(frame("end",reason=rng.choice(["STOP","MAX_TOKENS",None])))
        raw=wire(frames)
        parts=[];pos=0
        while pos<len(raw):
            step=rng.randrange(1,35);parts.append(list(raw[pos:pos+step]));pos+=step
        yield dict(stream=True,chunks=parts,model="gemini-test")

def main():
    sys.stdout.reconfigure(encoding="utf-8");sys.stderr.reconfigure(encoding="utf-8")
    p=argparse.ArgumentParser();p.add_argument("--candidate",required=True,type=Path);p.add_argument("--out",required=True,type=Path)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    env,Handler=load();cases=list(fixtures())
    wanted=[expected(v,env,Handler) for v in cases]
    proc=subprocess.run([str(args.candidate.resolve())],input="".join(json.dumps(v)+"\n" for v in cases),
                        encoding="utf-8",capture_output=True,check=True,timeout=90)
    actual=[json.loads(line) for line in proc.stdout.splitlines()]
    assert len(actual)==len(cases)
    failures=[dict(index=i,case=v,expected=e,actual=a) for i,(v,e,a) in enumerate(zip(cases,wanted,actual)) if e!=a]
    report=dict(status="FAIL" if failures else "PASS",cases=len(cases),failures=failures,
                scope="original Gemini JSON streaming and non-stream response, partial recovery and progress")
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures:raise SystemExit(1)

if __name__=="__main__":main()
