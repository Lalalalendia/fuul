"""Compare exact immutable ErrorAnalyzer decisions with the Rust worker policy.
Only task-manager history/event and scheduler effects are isolated test doubles.
"""
import argparse
import ast
import copy
import itertools
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
GEMINI = ROOT / "src/full_cycle_app/translation/gemini"

def load_original():
    env = {}
    errors = GEMINI / "api/errors.py"
    exec(compile(errors.read_text(encoding="utf-8"), str(errors), "exec"), env)
    helpers = GEMINI / "core/queue/helpers.py"
    parsed = ast.parse(helpers.read_text(encoding="utf-8"))
    helper = next(n for n in parsed.body if isinstance(n, ast.FunctionDef)
                  and n.name == "_fresh_retry_used")
    exec(compile(ast.Module(body=[helper], type_ignores=[]), str(helpers), "exec"), env)
    analyzer = GEMINI / "core/worker_helpers/error_analyzer.py"
    parsed = ast.parse(analyzer.read_text(encoding="utf-8"))
    cls = next(n for n in parsed.body if isinstance(n, ast.ClassDef)
               and n.name == "ErrorAnalyzer")
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(analyzer), "exec"), env)
    return env

def exception(env, error):
    kind = error["kind"]
    classes = {
        "GEOBLOCK": "LocationBlockedError", "QUOTA_EXCEEDED": "RateLimitExceededError",
        "AUTHENTICATION": "ApiKeyAuthenticationError", "TEMPORARY_LIMIT": "TemporaryRateLimitError",
        "MODEL_NOT_FOUND": "ModelNotFoundError", "PROVIDER_UNAVAILABLE": "ProviderUnavailableError",
        "NETWORK": "NetworkError", "TRANSPORT_STALLED": "TransportStalledError",
        "VALIDATION": "ValidationFailedError", "PROVIDER_REQUEST": "ProviderRequestError",
        "INTERNAL_INVARIANT": "ProvenanceConflictError", "CANCEL": "OperationCancelledError",
        "CONTENT_FILTER": "ContentFilterError",
    }
    if kind == "REQUEST_BUDGET":
        exc = env["RequestBudgetExceededError"]("synthetic", remaining=error.get("remaining"), required=3)
    elif kind == "PARTIAL_GENERATION":
        exc = env["PartialGenerationError"]("synthetic", error.get("partial_text", ""), error.get("reason", "OTHER"))
    elif error.get("recovery_exhausted"):
        exc = env["TranslationValidationRecoveryExhaustedError"]("synthetic")
    else:
        cls = env.get(classes.get(kind, ""), Exception)
        exc = cls("terminal debt results" if error.get("terminal_debt_results") else "synthetic")
    if "recovery_checkpoint" in error:
        exc.recovery_checkpoint = error["recovery_checkpoint"]
    return exc

def expected(env, case):
    recorded, events, exhausted, failover = [], [], [], []
    history = copy.deepcopy(case["history"])
    manager = SimpleNamespace(
        _get_task_display_name=lambda payload: "synthetic",
        record_failure=lambda info, kind: recorded.append(kind),
        get_failure_history=lambda info: {"total_count": len(recorded)},
    )
    scheduler = SimpleNamespace(get_rpm=lambda: 60, decrease_rpm=lambda **kw: None,
                                update_last_request_time=lambda delay: None)
    worker = SimpleNamespace(
        task_manager=manager, model_id="gemini-test", api_key="synthetic-key", worker_id="worker-key",
        chunk_on_error=case["chunk_on_error"], rpm_limiter=scheduler,
        _post_event=lambda name, *args: events.append(name),
        api_key_manager=SimpleNamespace(mark_key_exhausted=lambda key: exhausted.append(key)),
        initiate_graceful_shutdown=lambda: None,
        _fresh_translation_retry_budget_status=lambda: (case["fresh_budget_ok"], 5, 3),
        api_handler_instance=SimpleNamespace(note_provider_transient=lambda exc: failover.append(True) or {}),
    )
    analyzer = env["ErrorAnalyzer"](worker)
    analyzer.network_warnings = case["network_warnings"]
    action, kind, _ = analyzer.analyze_and_act(
        exception(env, case["error"]), ("synthetic", case["payload"]), history)
    assert len(recorded) <= 1
    return dict(action=action.name, kind=kind.name, recorded=recorded[0] if recorded else None,
                network_warnings=analyzer.network_warnings,
                healthy="api_connection_healthy" in events, exhausted=bool(exhausted),
                failover=bool(failover))

def cases():
    errors = [{"kind": k} for k in (
        "GEOBLOCK", "QUOTA_EXCEEDED", "AUTHENTICATION", "TEMPORARY_LIMIT", "MODEL_NOT_FOUND",
        "PROVIDER_UNAVAILABLE", "NETWORK", "TRANSPORT_STALLED", "VALIDATION", "PROVIDER_REQUEST",
        "INTERNAL_INVARIANT", "API_ERROR", "CANCEL", "CONTENT_FILTER")]
    errors += [{"kind": "REQUEST_BUDGET", "remaining": n} for n in (None, 0, 1, 2)]
    errors += [{"kind": "PARTIAL_GENERATION", "partial_text": text, "reason": reason}
               for text, reason in itertools.product(("", "partial"),
                   ("OTHER", "SAFETY", "PROHIBITED_CONTENT", "TRANSPORT_STALLED", "NETWORK_ERROR"))]
    errors += [{"kind": "PARTIAL_GENERATION", "partial_text": "partial", "reason": "OTHER",
                "recovery_checkpoint": {"mode": "coverage_v2"}},
               {"kind": "VALIDATION", "recovery_exhausted": True},
               {"kind": "VALIDATION", "terminal_debt_results": True}]
    payloads = [["epub", "book", "chapter"],
                ["epub_chunk", 1, 2, 3, 4, 5, 6, 7],
                ["epub_chunk", 1, 2, 3, 4, 5, 6, 7, {}],
                ["raw_text", "synthetic"],
                ["epub", "book", "chapter", {"fresh_retry_used": True}],
                ["epub", "book", "chapter", {"recovery_checkpoint": {"mode": "local_repair"}}],
                ["epub", "book", "chapter", {"recovery_checkpoint": {
                    "mode": "coverage_v2", "deferred_recovery": True, "finalize_only": True}}],
                ["epub", "book", "chapter", {"fresh_retry_used": True, "recovery_checkpoint": {
                    "mode": "coverage_v2", "deferred_recovery": True, "finalize_only": True}}]]
    histories = [{}, {"errors": {"VALIDATION": 2}, "total_count": 2},
                 {"errors": {"PARTIAL_GENERATION": 1, "CONTENT_FILTER": 1}, "total_count": 2},
                 {"errors": {"API_ERROR": 1, "CONTENT_FILTER": 2}, "total_count": 3},
                 {"errors": {"VALIDATION": 2}, "total_count": 3, "force_chunked": True}]
    for error, payload, history, chunk, budget in itertools.product(
            errors, payloads, histories, (False, True), (False, True)):
        yield dict(error=error, payload=payload, history=history, chunk_on_error=chunk,
                   fresh_budget_ok=budget, network_warnings=3)


def dispatch_cases():
    """Execute the actual original worker router and task factory with a
    recorded processor class in place of each network implementation."""
    import asyncio
    factory = GEMINI / "core/worker_helpers/task_factory.py"
    tree = ast.parse(factory.read_text(encoding="utf-8"))
    mapping = next(n for n in tree.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "_TASK_PROCESSOR_STRATEGY_MAP" for t in n.targets))
    factory_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                      and n.name == "get_task_processor_class")
    class Recorded:
        def __init__(self, worker):
            self.worker = worker
        async def execute(self, task_info, use_stream):
            assert task_info == ("fixture", (self.worker.task,))
            return dict(processor=type(self).__name__, stream=use_stream)
    env = {node.id: type(node.id, (Recorded,), {}) for node in mapping.value.values}
    exec(compile(ast.Module(body=[mapping, factory_fn], type_ignores=[]), str(factory), "exec"), env)
    workers = GEMINI / "core/workers.py"
    tree = ast.parse(workers.read_text(encoding="utf-8"))
    method = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == "_execute_task")
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(workers), "exec"), env)
    tasks = list(env["_TASK_PROCESSOR_STRATEGY_MAP"]) + ["unknown"]
    for task, failures in itertools.product(tasks, range(9)):
        events = []
        manager = SimpleNamespace(
            get_failure_history=lambda info: {"total_count": failures},
            _get_task_display_name=lambda payload: "fixture",
        )
        worker = SimpleNamespace(task=task, task_manager=manager,
                                 _post_event=lambda *a: events.append(a))
        case = dict(op="dispatch_strategy", task=task, failures=failures)
        try:
            expected = asyncio.run(env["_execute_task"](worker, ("fixture", (task,))))
            expected.update(attempt=failures+1, log_strategy=bool(events))
            if events:
                assert len(events) == 1
                assert f"#{failures+1}" in events[0][1]["message"]
        except TypeError:
            if task != "unknown":
                raise
            expected = {"error":"unknown task type"}
        yield case, expected


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    env = load_original()
    inputs = list(cases())
    oracle = [expected(env, case) for case in inputs]
    for case, want in dispatch_cases():
        inputs.append(case)
        oracle.append(want)
    result = subprocess.run([str(args.candidate.resolve())],
                            input="".join(json.dumps(case) + "\n" for case in inputs),
                            text=True, encoding="utf-8", capture_output=True, check=True)
    actual = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(actual) == len(inputs)
    failures = [dict(index=i, input=case, expected=want, actual=got)
                for i, (case, want, got) in enumerate(zip(inputs, oracle, actual)) if want != got]
    summary = dict(total=len(inputs), passed=len(inputs) - len(failures), failed=len(failures))
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (args.out / "failures.json").write_text(json.dumps(failures, indent=2), encoding="utf-8")
    print("WORKER_POLICY", json.dumps(summary), flush=True)
    if failures:
        print(json.dumps(failures[:5], indent=2))
        raise SystemExit(1)

if __name__ == "__main__":
    main()
