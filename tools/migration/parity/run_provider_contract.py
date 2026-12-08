"""Original Python model registry, request envelope, HTTP taxonomy and sticky failover."""
import argparse
import ast
import asyncio
import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
API = ROOT / "src/full_cycle_app/translation/gemini/api"
PACKAGED = ROOT / "src/full_cycle_app/resources/translation/api_providers.json"
KEY = "synthetic-key-0000"

def tree(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

def load_functions(path, env, names):
    nodes = [n for n in tree(path).body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), env)

def registry():
    env = {"_API_PROVIDERS": json.loads(PACKAGED.read_text(encoding="utf-8"))}
    path = API / "config.py"
    original = next(n for n in tree(path).body if isinstance(n, ast.FunctionDef) and n.name == "initialize_configs")
    assignments = [n for n in original.body if isinstance(n, ast.Assign)
                   and (ast.unparse(n.targets[0]) in ("_API_PROVIDERS['dry_run']", "_ALL_MODELS"))]
    assert len(assignments) == 2
    exec(compile(ast.Module(body=assignments, type_ignores=[]), str(path), "exec"), env)
    load_functions(path, env, {"register_discovered_gemini_models", "default_model_name"})
    return env

def handler(env):
    path = API / "handlers/gemini.py"
    cls = next(n for n in tree(path).body if isinstance(n, ast.ClassDef) and n.name == "GeminiApiHandler")
    names = {"_model_failover_policy", "_model_config_by_id", "_failover_state",
             "_apply_runtime_model", "prepare_request_model", "note_provider_success",
             "note_provider_transient", "_provider_error_reasons", "_is_explicit_api_key_error",
             "_handle_error_response", "_extract_retry_delay"}
    original = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "call_api")
    # Execute the actual request-building AST, not a second hand-written algorithm.
    start = next(i for i, n in enumerate(original.body) if isinstance(n, ast.Assign)
                 and ast.unparse(n.targets[0]) == "url")
    end = next(i for i, n in enumerate(original.body) if isinstance(n, ast.Assign)
               and ast.unparse(n.targets[0]) == "stream_idle_timeout")
    system = next(n for n in original.body if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "self.worker.prompt_builder.system_instruction")
    envelope = ast.FunctionDef(name="envelope", args=original.args,
        body=original.body[start:end] + [system, ast.parse(
            "return dict(url=url, headers=headers, payload=payload, timeout_seconds=api_timeout)").body[0]],
        decorator_list=[], returns=None, type_comment=None, type_params=[])
    cls.bases = []
    cls.body = [n for n in cls.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    cls.body += [ast.parse("_MODEL_FAILOVER_LOCK = threading.RLock()").body[0], envelope]
    module = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
    exec(compile(module, str(path), "exec"), env)
    return env["GeminiApiHandler"]

def classification(exc, env):
    names = {
        "LocationBlockedError":"GEOBLOCK","ApiKeyAuthenticationError":"AUTHENTICATION",
        "ModelNotFoundError":"MODEL_NOT_FOUND","ProviderRequestError":"PROVIDER_REQUEST",
        "RateLimitExceededError":"QUOTA_EXCEEDED","TemporaryRateLimitError":"TEMPORARY_LIMIT",
        "ProviderUnavailableError":"PROVIDER_UNAVAILABLE",
    }
    return dict(kind=names.get(type(exc).__name__,"API_ERROR"),
                **{k:getattr(exc,k,None) for k in ("http_status","provider_status","provider_reason",
                    "delay_seconds","failure_stage","model_id")})

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    env=registry()
    exec(compile(tree(API/"errors.py"),str(API/"errors.py"),"exec"),env)
    env.update(threading=threading,re=re,json=json)
    env["api_config"]=SimpleNamespace(api_providers=lambda:env["_API_PROVIDERS"],
                                      all_models=lambda:env["_ALL_MODELS"])
    Handler=handler(env)
    cases=[]
    def add(op,expected,**kwargs):
        cases.append((dict(op=op,**kwargs),dict(ok=True,data=copy.deepcopy(expected))))
    add("catalog",dict(providers=env["_API_PROVIDERS"],models=env["_ALL_MODELS"],
                       default=env["default_model_name"]()))
    builtin=copy.deepcopy(env["_API_PROVIDERS"])
    records=[
        {"name":"models/gemini-3.8-flash","displayName":"Not authoritative","inputTokenLimit":1},
        {"name":"models/gemini-new","displayName":"Gemini 3.8 Flash","inputTokenLimit":"12345","outputTokenLimit":456},
        {"baseModelId":"gemini-3-test","displayName":"Gemini 3.8 Flash","outputTokenLimit":0},
        {"id":"gemini-3-test","displayName":"duplicate"},
        {"name":"models/gemini-other","displayName":"New model","inputTokenLimit":"bad"},
        None, {},
    ]
    pages=[
        {"models":[{"name":"models/gemini-new","supportedGenerationMethods":["generateContent"]},
                   {"name":"models/image","supportedGenerationMethods":["predict"]},
                   {"name":"models/ignored","supportedGenerationMethods":[],"supportedActions":["generateContent"]},
                   {"baseModelId":"gemini-b","name":"models/alias","supportedActions":[" GenerateContent "]}],
         "nextPageToken":" p2 "},
        {"models":[{"name":"models/gemini-new","supportedGenerationMethods":["generateContent"]},
                   {"name":"models/third","supportedActions":["generatecontent"]},None]},
    ]
    tokens=[];calls=[]
    def fake_get(url, *, headers, params, timeout):
        assert url=="https://generativelanguage.googleapis.com/v1beta/models"
        assert headers=={"Accept":"application/json","x-goog-api-key":KEY}
        assert params["pageSize"]==1000
        if calls: assert params["pageToken"]=="p2"
        page=pages[len(calls)];calls.append(page)
        tokens.append(str(page.get("nextPageToken") or "").strip())
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:page)
    discovery_env=dict(Any=object,requests=SimpleNamespace(get=fake_get),
                       MODELS_LIST_URL="https://generativelanguage.googleapis.com/v1beta/models")
    load_functions(API/"model_discovery.py",discovery_env,
                   {"_model_id","_supports_generate_content","discover_gemini_models"})
    discovered=discovery_env["discover_gemini_models"](KEY)
    add("discovery",dict(records=discovered,tokens=tokens),pages=pages)
    added=env["register_discovered_gemini_models"](records)
    add("register",dict(added=added,models=env["_ALL_MODELS"],gemini=env["_API_PROVIDERS"]["gemini"]),records=records)
    provider=builtin["gemini"]
    def make_worker(model,owner=None,policy=None,**kwargs):
        worker=SimpleNamespace(model_config=model,model_id=model["id"],provider_config=provider if policy is None else {"model_failover":policy},
            api_key=KEY,api_key_manager=owner,session_id="session",temperature=0.7,
            thinking_enabled=False,thinking_level=None,thinking_budget=0,
            prompt_builder=SimpleNamespace(system_instruction=""))
        worker.__dict__.update(kwargs)
        h=Handler();h.worker=worker
        h.default_url=f"https://generativelanguage.googleapis.com/v1beta/models/{model['id']}:generateContent"
        return h
    for model in list(provider["models"].values()) + [{"id":"custom","min_thinking_budget":1024}]:
        for stream, enabled, level, budget, override, output, incomplete in [
            (True,False,None,0,None,None,False),(False,True,"HIGH",0,0.2,2048,True),
            (False,False,None,0,0.3,None,True),(True,True," low ",-1,None,None,False),
            (True,True,None,10,0.1,None,False),(False,True,None,200,None,None,False),
        ]:
            settings=dict(prompt="原文",system_instruction="Системная инструкция" if enabled else "",
                stream=stream,thinking_enabled=enabled,thinking_level=level,thinking_budget=budget,
                temperature=0.7,temperature_override=override,max_output_tokens=output,allow_incomplete=incomplete)
            h=make_worker(model,thinking_enabled=enabled,thinking_level=level,thinking_budget=budget)
            h.worker.prompt_builder.system_instruction=settings["system_instruction"]
            actual=h.envelope(settings["prompt"],"",allow_incomplete=incomplete,use_stream=stream,
                              max_output_tokens=output,temperature_override=override)
            add("request",actual,model=model,provider=provider,settings=settings)
    errors=[
        (400,{"error":{"message":"User location is not supported"}}),
        (400,{"error":{"message":"API key not valid","status":"INVALID_ARGUMENT","details":[{"reason":"API_KEY_INVALID"}]}}),
        (400,{"error":{"message":"Invalid sampling parameter for api key project","status":"INVALID_ARGUMENT"}}),
        (400,{"error":{"message":"model not supported"}}),
        (400,{"error":{"message":"Bad request","status":"invalid_argument","z":{"reason":"FIRST"},"a":{"reason":"API_KEY_INVALID"}}}),
        (401,{"error":{"message":"AQ access token type unsupported","status":"UNAUTHENTICATED"}}),
        (403,{"error":{"message":"Permission denied","status":"PERMISSION_DENIED"}}),
        (403,{"error":{"message":"Model unavailable"}}),
        (404,{"error":{"message":"Model not found"}}),
        (404,{"error":{"message":"Resource not found"}}),
        (429,{"error":{"message":"Quota exceeded perDay"}}),
        (429,{"error":{"message":"retry in 13.9s"}}),
        (429,{"error":{"message":"retry later","details":[{"retryDelay":"7.4s"}]}}),
        (429,{"error":{"message":"retry later","details":[{"metadata":{"retryInfo":{"retryDelay":{"seconds":"12"}}}}]}}),
        (429,{"error":{"message":"retry later","z":{"retryDelay":"19s"},"a":{"retryDelay":"3s"}}}),
        (429,{"error":{"message":"retry later"}}),
        (500,{"error":{"message":"Internal","status":"internal","details":[{"reason":"BACKEND"}]}}),
        (503,[{"error":{"message":"Unavailable","status":"UNAVAILABLE","details":[{"reason":"MODEL_OVERLOADED"}]}}]),
        (502,{"error":{"message":"Bad gateway"}}),(418,{"error":{"message":"Unknown"}}),
        (503,"not json"),
    ]
    for status,payload in errors:
        raw=json.dumps(payload,ensure_ascii=False) if not isinstance(payload,str) else payload
        async def response_text(): return raw
        h=make_worker(provider["models"]["Gemini 3.8 Flash"])
        try: asyncio.run(h._handle_error_response(SimpleNamespace(status=status,text=response_text),None))
        except Exception as exc: result=classification(exc,env)
        else: raise AssertionError("error path returned normally")
        add("failure",result,status=status,raw=raw,model=h.worker.model_id)
    policy=provider["model_failover"];initial=policy["chain"][0]
    for policy_variant in [policy,dict(policy,enabled=False),dict(policy,provider_error_threshold=1)]:
        actions=[]
        def action(model,kind):
            if kind in ("prepare","success"): return dict(kind=kind,worker=model)
            return dict(kind="error",worker=model,error=dict(kind=kind,model_id=model,http_status=503,
                provider_status="UNAVAILABLE",provider_reason="MODEL_OVERLOADED",failure_stage="STREAM_ERROR",message="test outage"))
        a,b,c=policy["chain"]
        actions=[action(a,"prepare"),action(a,"PROVIDER_UNAVAILABLE"),action(a,"NETWORK"),
                 action(a,"PROVIDER_UNAVAILABLE"),action(a,"PROVIDER_UNAVAILABLE"),action(b,"prepare"),
                 action(b,"PROVIDER_UNAVAILABLE"),action(b,"success"),action(b,"PROVIDER_UNAVAILABLE"),
                 action(b,"PROVIDER_UNAVAILABLE"),action(c,"prepare"),action(c,"success"),action(a,"success")]
        owner=SimpleNamespace()
        initial_handler=make_worker(next(m for m in provider["models"].values() if m["id"]==initial),owner,policy_variant)
        initial_handler._failover_state()
        output=[]
        for act in actions:
            model=next(m for m in provider["models"].values() if m["id"]==act["worker"])
            h=make_worker(model,owner,policy_variant)
            if act["kind"]=="prepare": output.append(h.prepare_request_model())
            elif act["kind"]=="success": output.append(h.note_provider_success())
            else:
                e=act["error"]
                exc=env["ProviderUnavailableError"](e["message"],http_status=e["http_status"],
                    provider_status=e["provider_status"],provider_reason=e["provider_reason"],
                    failure_stage=e["failure_stage"],model_id=e["model_id"]) if e["kind"]=="PROVIDER_UNAVAILABLE" else env["NetworkError"]("network")
                output.append(h.note_provider_transient(exc))
        add("failover",dict(output=output,state=initial_handler._failover_state()),policy=policy_variant,initial=initial,actions=actions)
    data="".join(json.dumps(case,ensure_ascii=False)+"\n" for case,_ in cases)
    run=subprocess.run([str(args.candidate.resolve())],input=data,encoding="utf-8",capture_output=True,check=True)
    actual=[json.loads(line) for line in run.stdout.splitlines()]
    assert len(actual)==len(cases)
    failures=[dict(case=case,expected=expected,actual=got) for (case,expected),got in zip(cases,actual) if expected!=got]
    report=dict(status="FAIL" if failures else "PASS",cases=len(cases),failures=failures,scope="original provider registry, discovery, REST envelope, HTTP taxonomy, sticky failover")
    (args.out/"result.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=True))
    if failures: raise SystemExit(1)

if __name__=="__main__":main()
