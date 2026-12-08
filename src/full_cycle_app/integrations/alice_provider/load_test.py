from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LoadTestConfig:
    base_url: str = "http://127.0.0.1:8765"
    conversations: int = 10
    concurrency: int = 10
    timeout_s: float = 60.0
    hold_s: float = 0.0
    cleanup_wait_s: float = 0.15
    seed: int = 20260829
    keep_open: bool = False
    allow_429: bool = False

    def __post_init__(self) -> None:
        if self.conversations <= 0:
            raise ValueError("conversations must be > 0")
        if self.concurrency <= 0:
            raise ValueError("concurrency must be > 0")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if self.hold_s < 0:
            raise ValueError("hold_s must be >= 0")
        if self.cleanup_wait_s < 0:
            raise ValueError("cleanup_wait_s must be >= 0")


@dataclass
class ConversationProbe:
    index: int
    code: str
    conversation_id: str | None = None
    create_status: int | None = None
    create_latency_ms: float | None = None
    create_error: str | None = None
    first_status: int | None = None
    first_latency_ms: float | None = None
    first_text: str | None = None
    first_error: str | None = None
    first_ack_ok: bool = False
    second_status: int | None = None
    second_latency_ms: float | None = None
    second_text: str | None = None
    second_error: str | None = None
    memory_ok: bool = False
    delete_status: int | None = None
    delete_error: str | None = None

    @property
    def created_ok(self) -> bool:
        return self.create_status == 200 and self.conversation_id is not None

    @property
    def first_ok(self) -> bool:
        return self.first_status == 200 and self.created_ok

    @property
    def second_ok(self) -> bool:
        return self.second_status == 200


@dataclass
class LoadTestReport:
    config: dict[str, Any]
    started_at_epoch_s: float
    duration_s: float
    summary: dict[str, Any]
    latency_ms: dict[str, Any]
    server_metrics: dict[str, Any]
    diagnostics: dict[str, Any] = field(default_factory=dict)
    probes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_CODE_RE = re.compile(r"[A-Z0-9]{4,}(?:-[A-Z0-9]+)*", re.IGNORECASE)


def _make_codes(count: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    codes: list[str] = []
    seen: set[str] = set()
    while len(codes) < count:
        suffix = "".join(rng.choice(alphabet) for _ in range(6))
        code = f"A{len(codes) + 1:04d}-{suffix}"
        if code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.strip().split())


def _ack_ok(text: str | None) -> bool:
    normalized = _normalize_text(text).casefold().strip(" .,!?:;\"'`«»")
    return normalized == "принято"


def _memory_ok(text: str | None, code: str) -> bool:
    if not text:
        return False
    compact = re.sub(r"\s+", "", text).upper()
    expected = code.upper()
    if expected in compact:
        return True
    tokens = [token.upper() for token in _CODE_RE.findall(text)]
    return expected in tokens


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return round(ordered[rank], 3)


def _latency_summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "mean": None, "p50": None, "p95": None, "p99": None, "max": None}
    return {
        "count": len(values),
        "mean": round(statistics.fmean(values), 3),
        "p50": _percentile(values, 0.50),
        "p95": _percentile(values, 0.95),
        "p99": _percentile(values, 0.99),
        "max": round(max(values), 3),
    }


def _status_counts(probes: list[ConversationProbe], attr: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for probe in probes:
        value = getattr(probe, attr)
        if value is None:
            continue
        key = str(value)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _error_counts(probes: list[ConversationProbe], attr: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for probe in probes:
        value = getattr(probe, attr)
        if not value:
            continue
        # Client exceptions are stored as ``TypeName: message``. HTTP error
        # bodies are grouped separately so the console stays compact while the
        # full report retains the original body per probe.
        if ":" in value and value.split(":", 1)[0].replace("_", "").isalnum():
            key = value.split(":", 1)[0]
        else:
            key = "http_body"
        counts[key] = counts.get(key, 0) + 1
    return counts


def _counter_delta(before: dict[str, Any], after: dict[str, Any], key: str) -> int | None:
    left = before.get(key)
    right = after.get(key)
    if isinstance(left, int) and isinstance(right, int):
        return right - left
    return None


def _compact_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ",".join(f"{key}={value}" for key, value in sorted(counts.items()))


async def _safe_json_get(client: Any, path: str) -> dict[str, Any]:
    try:
        response = await client.get(path)
        if response.status_code != 200:
            return {"_status": response.status_code, "_error": response.text[:500]}
        payload = response.json()
        return payload if isinstance(payload, dict) else {"_value": payload}
    except Exception as exc:
        return {"_error": f"{type(exc).__name__}: {exc}"}


async def run_load_test(
    config: LoadTestConfig,
    *,
    transport: Any | None = None,
) -> LoadTestReport:
    try:
        import httpx
    except Exception as exc:  # pragma: no cover - dependency-dependent
        raise RuntimeError("Install load extras: pip install -e '.[load]'") from exc

    started_wall = time.time()
    started = time.perf_counter()
    codes = _make_codes(config.conversations, config.seed)
    probes = [ConversationProbe(index=i + 1, code=code) for i, code in enumerate(codes)]
    semaphore = asyncio.Semaphore(config.concurrency)
    timeout = httpx.Timeout(config.timeout_s)
    limits = httpx.Limits(
        max_connections=max(config.concurrency, 1),
        max_keepalive_connections=max(config.concurrency, 1),
    )

    async with httpx.AsyncClient(
        base_url=config.base_url.rstrip("/"),
        timeout=timeout,
        transport=transport,
        limits=limits,
        headers={"User-Agent": "alice-provider-load-test/0.9.0"},
    ) as client:
        health_before = await _safe_json_get(client, "/health")
        metrics_before = await _safe_json_get(client, "/metrics")

        async def create_and_first_turn(probe: ConversationProbe) -> None:
            async with semaphore:
                # Create the conversation explicitly first. Its id is therefore
                # known to the harness before any potentially long Alice turn.
                t0 = time.perf_counter()
                try:
                    response = await client.post("/v1/conversations")
                    probe.create_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.create_status = response.status_code
                    if response.status_code == 200:
                        payload = response.json()
                        probe.conversation_id = payload.get("id")
                        if not probe.conversation_id:
                            probe.create_error = "conversation create response did not contain id"
                            return
                    else:
                        probe.create_error = response.text[:1000]
                        return
                except Exception as exc:
                    probe.create_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.create_error = f"{type(exc).__name__}: {exc}"
                    return

                prompt = f"Запомни код: {probe.code}. Ответь только: принято."
                t0 = time.perf_counter()
                try:
                    response = await client.post(
                        "/v1/chat/completions",
                        json={
                            "model": "alice",
                            "conversation_id": probe.conversation_id,
                            "messages": [{"role": "user", "content": prompt}],
                        },
                    )
                    probe.first_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.first_status = response.status_code
                    if response.status_code == 200:
                        payload = response.json()
                        probe.first_text = (
                            payload.get("choices", [{}])[0]
                            .get("message", {})
                            .get("content")
                        )
                        probe.first_ack_ok = _ack_ok(probe.first_text)
                    else:
                        probe.first_error = response.text[:1000]
                except Exception as exc:
                    probe.first_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.first_error = f"{type(exc).__name__}: {exc}"

        await asyncio.gather(*(create_and_first_turn(probe) for probe in probes))
        metrics_held = await _safe_json_get(client, "/metrics")

        if config.hold_s:
            await asyncio.sleep(config.hold_s)

        async def second_turn(probe: ConversationProbe) -> None:
            if not probe.first_ok:
                return
            async with semaphore:
                t0 = time.perf_counter()
                try:
                    response = await client.post(
                        "/v1/chat/completions",
                        json={
                            "model": "alice",
                            "conversation_id": probe.conversation_id,
                            "messages": [
                                {
                                    "role": "user",
                                    "content": "Какой код я просил запомнить? Ответь только кодом.",
                                }
                            ],
                        },
                    )
                    probe.second_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.second_status = response.status_code
                    if response.status_code == 200:
                        payload = response.json()
                        probe.second_text = (
                            payload.get("choices", [{}])[0]
                            .get("message", {})
                            .get("content")
                        )
                        probe.memory_ok = _memory_ok(probe.second_text, probe.code)
                    else:
                        probe.second_error = response.text[:1000]
                except Exception as exc:
                    probe.second_latency_ms = (time.perf_counter() - t0) * 1000
                    probe.second_error = f"{type(exc).__name__}: {exc}"

        await asyncio.gather(*(second_turn(probe) for probe in probes))
        metrics_after_followup = await _safe_json_get(client, "/metrics")

        if not config.keep_open:
            async def delete_probe(probe: ConversationProbe) -> None:
                if not probe.conversation_id:
                    return
                async with semaphore:
                    try:
                        response = await client.delete(f"/v1/conversations/{probe.conversation_id}")
                        probe.delete_status = response.status_code
                        if response.status_code not in {200, 404}:
                            probe.delete_error = response.text[:1000]
                    except Exception as exc:
                        probe.delete_error = f"{type(exc).__name__}: {exc}"

            await asyncio.gather(*(delete_probe(probe) for probe in probes))
            if config.cleanup_wait_s:
                await asyncio.sleep(config.cleanup_wait_s)

        health_after = await _safe_json_get(client, "/health")
        metrics_after_cleanup = await _safe_json_get(client, "/metrics")

    duration_s = time.perf_counter() - started
    create_latencies = [p.create_latency_ms for p in probes if p.create_latency_ms is not None]
    first_latencies = [p.first_latency_ms for p in probes if p.first_latency_ms is not None]
    second_latencies = [p.second_latency_ms for p in probes if p.second_latency_ms is not None]
    total_latencies = [*first_latencies, *second_latencies]
    create_success = sum(1 for p in probes if p.created_ok)
    first_success = sum(1 for p in probes if p.first_ok)
    second_success = sum(1 for p in probes if p.second_ok)
    ack_success = sum(1 for p in probes if p.first_ack_ok)
    memory_success = sum(1 for p in probes if p.memory_ok)
    status_429 = sum(1 for p in probes if p.create_status == 429 or p.first_status == 429 or p.second_status == 429)
    http_failures = sum(
        1
        for p in probes
        if (p.create_status is not None and p.create_status != 200)
        or (p.first_status is not None and p.first_status != 200)
        or (p.second_status is not None and p.second_status != 200)
        or p.create_error
        or p.first_error
        or p.second_error
    )
    timeout_probes = sum(
        1
        for p in probes
        if any(
            error and "timeout" in error.casefold()
            for error in (p.create_error, p.first_error, p.second_error)
        )
    )
    delete_failures = sum(1 for p in probes if p.delete_error or (p.delete_status not in {None, 200, 404}))

    before_active = metrics_before.get("active_conversations")
    after_active = metrics_after_cleanup.get("active_conversations")
    active_delta = (
        after_active - before_active
        if isinstance(before_active, int) and isinstance(after_active, int)
        else None
    )
    turns_ok = first_success + second_success
    summary = {
        "requested_conversations": config.conversations,
        "conversation_create_success": create_success,
        "first_turn_success": first_success,
        "first_turn_ack_exact": ack_success,
        "second_turn_success": second_success,
        "memory_semantic_success": memory_success,
        "http_failure_probes": http_failures,
        "timeout_probes": timeout_probes,
        "capacity_429": status_429,
        "delete_failures": delete_failures,
        "successful_turns": turns_ok,
        "turns_per_second": round(turns_ok / duration_s, 3) if duration_s > 0 else None,
        "active_conversation_delta": active_delta,
        "keep_open": config.keep_open,
    }
    latency = {
        "conversation_create": _latency_summary(create_latencies),
        "first_turn": _latency_summary(first_latencies),
        "second_turn": _latency_summary(second_latencies),
        "all_turns": _latency_summary(total_latencies),
    }
    counter_keys = (
        "created_total",
        "deleted_total",
        "expired_total",
        "evicted_total",
        "invalidated_total",
        "capacity_rejected_total",
        "cleanup_runs_total",
        "close_errors_total",
    )
    run_counter_delta = {
        key: _counter_delta(metrics_before, metrics_after_cleanup, key)
        for key in counter_keys
    }
    diagnostics = {
        "status_counts": {
            "create": _status_counts(probes, "create_status"),
            "first": _status_counts(probes, "first_status"),
            "second": _status_counts(probes, "second_status"),
            "delete": _status_counts(probes, "delete_status"),
        },
        "error_counts": {
            "create": _error_counts(probes, "create_error"),
            "first": _error_counts(probes, "first_error"),
            "second": _error_counts(probes, "second_error"),
            "delete": _error_counts(probes, "delete_error"),
        },
        "semantic_failures": {
            "first_ack": first_success - ack_success,
            "second_memory": second_success - memory_success,
        },
        "server_counter_delta": run_counter_delta,
    }
    server_metrics = {
        "health_before": health_before,
        "before": metrics_before,
        "held_after_first_turn": metrics_held,
        "after_followup": metrics_after_followup,
        "health_after": health_after,
        "after_cleanup": metrics_after_cleanup,
        "run_counter_delta": run_counter_delta,
    }
    return LoadTestReport(
        config=asdict(config),
        started_at_epoch_s=started_wall,
        duration_s=round(duration_s, 6),
        summary=summary,
        latency_ms=latency,
        server_metrics=server_metrics,
        diagnostics=diagnostics,
        probes=[asdict(probe) for probe in probes],
    )


def report_is_success(report: LoadTestReport) -> bool:
    summary = report.summary
    requested = summary["requested_conversations"]
    expected_create = requested
    if summary["capacity_429"] and report.config.get("allow_429"):
        expected_create = summary["conversation_create_success"]
    if summary["conversation_create_success"] != expected_create:
        return False
    expected_first = summary["conversation_create_success"]
    if summary["first_turn_success"] != expected_first:
        return False
    if summary["first_turn_ack_exact"] != summary["first_turn_success"]:
        return False
    if summary["second_turn_success"] != summary["first_turn_success"]:
        return False
    if summary["memory_semantic_success"] != summary["second_turn_success"]:
        return False
    if summary["delete_failures"]:
        return False
    if not report.config.get("keep_open"):
        delta = summary.get("active_conversation_delta")
        if isinstance(delta, int) and delta > 0:
            return False
    return True


def _print_report(report: LoadTestReport) -> None:
    s = report.summary
    first = report.latency_ms["first_turn"]
    second = report.latency_ms["second_turn"]
    held = report.server_metrics["held_after_first_turn"]
    final = report.server_metrics["after_cleanup"]
    diag = report.diagnostics
    statuses = diag.get("status_counts", {})
    errors = diag.get("error_counts", {})
    semantic = diag.get("semantic_failures", {})
    delta = diag.get("server_counter_delta", {})
    print(
        "[load] "
        f"conversations={s['requested_conversations']} "
        f"created={s['conversation_create_success']} "
        f"first_ok={s['first_turn_success']} "
        f"ack_ok={s['first_turn_ack_exact']} "
        f"second_ok={s['second_turn_success']} "
        f"memory_ok={s['memory_semantic_success']} "
        f"http_failures={s['http_failure_probes']} "
        f"timeouts={s['timeout_probes']} "
        f"429={s['capacity_429']}"
    )
    print(
        "[load] failures "
        f"first_status[{_compact_counts(statuses.get('first', {}))}] "
        f"first_error[{_compact_counts(errors.get('first', {}))}] "
        f"second_status[{_compact_counts(statuses.get('second', {}))}] "
        f"second_error[{_compact_counts(errors.get('second', {}))}] "
        f"semantic[ack={semantic.get('first_ack')} memory={semantic.get('second_memory')}]"
    )
    print(
        "[load] latency_ms "
        f"first[p50={first['p50']} p95={first['p95']} p99={first['p99']} max={first['max']}] "
        f"second[p50={second['p50']} p95={second['p95']} p99={second['p99']} max={second['max']}]"
    )
    print(
        "[load] server "
        f"held_active={held.get('active_conversations')} "
        f"lifetime_peak={held.get('peak_active_conversations')} "
        f"upstream_open={held.get('upstream_open_sessions')} "
        f"upstream_busy={held.get('upstream_busy_sessions')} "
        f"final_active={final.get('active_conversations')} "
        f"delta_evicted={delta.get('evicted_total')} "
        f"delta_invalidated={delta.get('invalidated_total')} "
        f"delta_close_errors={delta.get('close_errors_total')}"
    )
    metric_error = held.get("_error") if isinstance(held, dict) else None
    if metric_error:
        print(f"[load] metrics_error={metric_error}")
    print(
        "[load] "
        f"duration_s={report.duration_s:.3f} "
        f"turns_per_second={s['turns_per_second']} "
        f"result={'PASS' if report_is_success(report) else 'FAIL'}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="alice-provider-load-test")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--conversations", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--hold", type=float, default=0.0, help="seconds to keep all first-turn dialogs idle before follow-up")
    parser.add_argument("--cleanup-wait", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=20260829)
    parser.add_argument("--keep-open", action="store_true", help="do not DELETE conversations after the run")
    parser.add_argument("--allow-429", action="store_true", help="do not fail solely because capacity produced HTTP 429")
    parser.add_argument("--report", type=Path, default=None, help="write full JSON report")
    args = parser.parse_args(argv)

    config = LoadTestConfig(
        base_url=args.base_url,
        conversations=args.conversations,
        concurrency=args.concurrency,
        timeout_s=args.timeout,
        hold_s=args.hold,
        cleanup_wait_s=args.cleanup_wait,
        seed=args.seed,
        keep_open=args.keep_open,
        allow_429=args.allow_429,
    )
    report = asyncio.run(run_load_test(config))
    _print_report(report)
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[load] report={args.report}")
    return 0 if report_is_success(report) else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
