from source_contracts import read_feature_source
import asyncio
import pytest
from types import SimpleNamespace

from full_cycle_app.translation.gemini.api.base import BaseApiHandler
from full_cycle_app.translation.gemini.api.errors import (
    ErrorType,
    NetworkError,
    TransportStalledError,
    PartialGenerationError,
    TemporaryRateLimitError,
    WorkerAction,
)
from full_cycle_app.translation.gemini.api.handlers.gemini import GeminiApiHandler
from full_cycle_app.translation.gemini.api.request_scheduler import ApiNetworkController
from pathlib import Path
from full_cycle_app.translation.gemini.core.worker_helpers.error_analyzer import ErrorAnalyzer


class _TaskManager:
    def __init__(self):
        # Хранит только вызовы записи failure, чтобы сетевые ошибки не могли расходовать task attempts.
        self.failures = []

    def _get_task_display_name(self, payload):
        # Возвращает стабильное имя тестовой задачи.
        return "chapter"

    def record_failure(self, task_info, error_type):
        # Записывает попытку только если ErrorAnalyzer действительно считает ошибку countable.
        self.failures.append((task_info, error_type))

    def get_failure_history(self, task_info):
        # Возвращает пустую историю для теста non-countable transport path.
        return {"total_count": 0, "errors": {}}


class _Scheduler:
    def __init__(self):
        # Считает per-key cooldown, который transport ошибки больше не должны применять.
        self.cooldowns = []
        self.rpm = 10

    def apply_cooldown(self, delay):
        # Фиксирует provider-specific cooldown.
        self.cooldowns.append(float(delay))

    def get_rpm(self):
        # Возвращает тестовый RPM.
        return self.rpm

    def decrease_rpm(self, percentage=25):
        # Имитирует adaptive penalty только для настоящего 429.
        self.rpm = max(1, self.rpm - 1)


class _Worker:
    def __init__(self):
        # Собирает минимальный worker contract для ErrorAnalyzer/BaseApiHandler.
        self.task_manager = _TaskManager()
        self.model_id = "gemini-test"
        self.worker_id = "worker-test"
        self.rpm_limiter = _Scheduler()
        self.provider_config = {}
        self.events = []

    def _post_event(self, name, data=None):
        # Сохраняет события вместо Qt EventBus.
        self.events.append((name, data or {}))


def test_network_partial_is_non_countable_and_keeps_coverage_checkpoint():
    # Проверяет, что физический обрыв после partial coverage остается NETWORK и не попадает в task failure history.
    worker = _Worker()
    analyzer = ErrorAnalyzer(worker)
    exc = PartialGenerationError("connection reset", "", "NETWORK_ERROR")
    exc.recovery_checkpoint = {
        "mode": "coverage_v2",
        "coverage": {
            "atom_scope": [{"atom_id": "000001"}, {"atom_id": "000002"}],
            "segments": [{"covers": ["000001"], "translation": "готово"}],
        },
    }

    action, error_type, returned = analyzer.analyze_and_act(
        exc,
        ("task-id", ("epub", "book.epub", "chapter_000001.xhtml", {})),
        {"total_count": 0, "errors": {}},
    )

    assert action is WorkerAction.RETRY_NON_COUNTABLE
    assert error_type is ErrorType.NETWORK
    assert returned is exc
    assert worker.task_manager.failures == []
    warning = next(data for name, data in worker.events if name == "provider_transient_warning_received")
    assert warning["saved_segments"] == 1
    assert warning["expected_segments"] == 2
    assert warning["has_recovery_checkpoint"] is True


def test_network_error_does_not_apply_per_key_scheduler_cooldown():
    # Проверяет разделение ответственности: transport pause делает global network controller, а не key scheduler.
    worker = _Worker()
    handler = BaseApiHandler(worker)
    scheduler = _Scheduler()

    handler._apply_request_backoff(scheduler, NetworkError("offline", delay_seconds=30))
    assert scheduler.cooldowns == []

    handler._apply_request_backoff(scheduler, TemporaryRateLimitError("429", delay_seconds=12))
    assert scheduler.cooldowns == [12.0]


def test_network_controller_uses_rolling_health_for_flaky_connection():
    # Проверяет, что чередующиеся успехи/ошибки тоже могут открыть circuit, даже без длинной error streak.
    async def scenario():
        # Прогоняет шесть transport outcomes через настоящую permit lifecycle.
        controller = ApiNetworkController(
            4,
            0.0,
            circuit_threshold=99,
            circuit_base_delay=2.0,
            health_min_samples=6,
            degraded_error_ratio=0.20,
            circuit_error_ratio=0.50,
            jitter_func=lambda delay: delay,
        )
        snapshot = None
        for outcome in ("success", "network_error", "success", "network_error", "success", "network_error"):
            permit = await controller.acquire()
            snapshot = controller.finish(permit, outcome)
        return snapshot

    snapshot = asyncio.run(scenario())
    assert snapshot["health_state"] == "OFFLINE"
    assert snapshot["state"] == "open"
    assert snapshot["recent_samples"] == 6
    assert snapshot["recent_error_ratio"] == 0.5
    assert snapshot["circuit_remaining"] > 0


def test_truncated_nonstream_json_salvages_received_answer_text():
    # Проверяет salvage уже пришедшего answer text из физически оборванного JSON body.
    truncated = (
        '{"candidates":[{"content":{"parts":['
        '{"text":"{\\"job_id\\":\\"j0\\",\\"covers\\":[\\"000001\\"],\\"translation\\":\\"Привет\\"}\\n"},'
        '{"text":"{\\"job_id\\":\\"j0\\",\\"covers\\":[\\"000002\\"],\\"translation\\":\\"Мир'
    )

    salvaged = GeminiApiHandler._extract_partial_answer_from_json_prefix(truncated)

    assert '"000001"' in salvaged
    assert "Привет" in salvaged
    assert "Мир" in salvaged


def test_chunk_assembler_retries_only_local_assembly():
    # Проверяет source contract bounded local assembly retry без provider translation.
    text = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/chunk_assembler.py"))
    assert "def finalize_ready_assemblies(self, max_attempts: int = 3)" in text
    assert "self._assemble_chapter_from_db(task_ids, chapter_path)" in text
    assert "state': 'retrying'" in text
    assert "time.sleep(delay)" in text


def test_transport_paths_keep_network_partial_recoverable():
    # Проверяет, что сетевой partial не превращается обратно в validation error в task processors.
    chunk = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk_processor.py"))
    batch = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_batch_processor.py"))
    raw = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/raw_text_processor.py"))
    glossary = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/glossary_batch_processor.py"))
    assert "getattr(exc, 'is_network_partial', False)" in chunk
    assert "getattr(finish_reason_exc, 'is_network_partial', False)" in batch
    assert "getattr(e, 'is_network_partial', False)" in raw
    assert "getattr(exc, 'is_network_partial', False)" in glossary


def test_streaming_uses_incremental_utf8_decoder():
    # Проверяет, что UTF-8 символы можно безопасно получать через границы TCP chunks.
    text = read_feature_source(Path("src/full_cycle_app/translation/gemini/api/handlers/gemini.py"))
    assert "codecs.getincrementaldecoder('utf-8')" in text
    assert 'chunk_bytes.decode("utf-8")' not in text


def test_terminal_barrier_exposes_assembly_pending_without_gemini_retry():
    # Проверяет отдельный awaiting-assembly outcome и текст запрета повторного Gemini для готовых chunks.
    engine = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/translation_engine.py"))
    controller = read_feature_source(Path("src/full_cycle_app/translation/controller.py"))
    assembler = read_feature_source(Path("src/full_cycle_app/translation/gemini/core/chunk_assembler.py"))
    assert "assembly_pending_count" in engine
    assert "def pending_assembly_count(self) -> int" in assembler
    assert "Готовые provider chunks сохранены; повторный Gemini-перевод запрещен" in engine
    assert "Готовые чанки сохранены и повторно в Gemini не отправляются" in controller


def test_transient_warning_keeps_authoritative_offline_snapshot():
    # Проверяет, что provider warning не перетирает OFFLINE snapshot искусственным DEGRADED состоянием.
    text = read_feature_source(Path("src/full_cycle_app/translation/controller.py"))
    assert 'network_snapshot = getattr(original_exception, "network_controller_state", None)' in text
    assert 'payload = dict(network_snapshot) if isinstance(network_snapshot, dict) else {}' in text


def test_translation_tasks_clear_resets_network_indicator():
    # Проверяет нейтральный network-state между сессиями без сохранения старого OFFLINE banner.
    text = read_feature_source(Path("src/full_cycle_app/translation/ui/tasks.py"))
    assert 'self.set_network_state({"health_state": "IDLE"})' in text


def test_repair_verify_network_partial_is_transient():
    # Проверяет, что оборванный verify response сохраняет durable candidate и повторяется как network transient.
    text = read_feature_source(Path("src/full_cycle_app/translation/gemini/utils/targeted_repair.py"))
    assert "network_partial = isinstance(error, PartialGenerationError)" in text
    assert "error_type = 'NetworkError' if network_partial" in text


def test_network_circuit_backoff_escalates_across_failed_probes():
    # Проверяет, что плохая сеть не опрашивается каждые две секунды: повторные failed probes растягивают общую паузу.
    class _Clock:
        def __init__(self):
            # Хранит детерминированное monotonic время для async circuit теста.
            self.value = 0.0

        def __call__(self):
            # Возвращает текущее тестовое monotonic время.
            return self.value

        async def sleep(self, delay):
            # Продвигает виртуальное время вместо реального ожидания circuit breaker.
            self.value += float(delay)

    async def scenario():
        # Делает два последовательных failed probe и возвращает размеры circuit backoff.
        clock = _Clock()
        controller = ApiNetworkController(
            1,
            0.0,
            clock=clock,
            sleep_func=clock.sleep,
            circuit_threshold=1,
            circuit_base_delay=2.0,
            max_circuit_delay=60.0,
            health_min_samples=20,
            jitter_func=lambda delay: delay,
        )
        first = await controller.acquire()
        first_snapshot = controller.finish(first, "network_error")
        second = await controller.acquire()
        second_snapshot = controller.finish(second, "network_error")
        return first_snapshot, second_snapshot

    first, second = asyncio.run(scenario())
    assert first["circuit_trip_count"] == 1
    assert first["circuit_remaining"] == 2.0
    assert second["circuit_trip_count"] == 2
    assert second["circuit_remaining"] == 4.0



def test_provider_outage_opens_provider_circuit_without_offline_network_state():
    # Три последовательных 503-подобных outcomes останавливают новые Gemini starts, но UI не объявляет локальную сеть OFFLINE.
    async def scenario():
        controller = ApiNetworkController(
            8,
            0.0,
            circuit_threshold=3,
            circuit_base_delay=20.0,
            max_circuit_delay=60.0,
            health_min_samples=20,
            jitter_func=lambda delay: delay,
        )
        snapshot = None
        for _ in range(3):
            permit = await controller.acquire()
            snapshot = controller.finish(permit, "provider_error", retry_after=20.0)
        return snapshot

    snapshot = asyncio.run(scenario())
    assert snapshot["state"] == "open"
    assert snapshot["health_state"] == "PROVIDER_UNAVAILABLE"
    assert snapshot["failure_scope"] == "provider"
    assert snapshot["provider_error_streak"] == 3
    assert snapshot["network_error_streak"] == 0
    assert snapshot["max_inflight"] == 1
    assert snapshot["circuit_remaining"] == 20.0


def test_global_api_timeout_is_ambiguous_transport_stall():
    worker = _Worker()
    worker.is_cancelled = False
    handler = BaseApiHandler(worker)

    async def scenario():
        async def slow_call():
            await asyncio.sleep(1.0)
        with pytest.raises(TransportStalledError) as exc_info:
            await handler._await_api_or_cancellation(slow_call(), 0.01)
        return exc_info.value

    error = asyncio.run(scenario())
    assert error.transport_stage == "API_GLOBAL_TIMEOUT"
    assert handler._network_outcome_for_error(error) == "neutral"


def test_transport_stall_is_retryable_but_neutral_for_offline_circuit():
    worker = _Worker()
    handler = BaseApiHandler(worker)

    stalled = TransportStalledError("no progress", delay_seconds=10, transport_stage="REQUEST_SENT")
    partial = PartialGenerationError("partial stalled", "saved", "TRANSPORT_STALLED")

    assert handler._network_outcome_for_error(stalled) == "neutral"
    assert handler._network_outcome_for_error(partial) == "neutral"

    async def scenario():
        controller = ApiNetworkController(4, 0.0, jitter_func=lambda delay: delay)
        permit = await controller.acquire()
        return controller.finish(permit, "neutral")

    snapshot = asyncio.run(scenario())
    assert snapshot["health_state"] == "HEALTHY"
    assert snapshot["recent_samples"] == 0
    assert snapshot["network_error_streak"] == 0


def test_transport_trace_reports_dns_connect_tls_and_request_sent_stages():
    events = []
    trace = BaseApiHandler._build_transport_trace_config()
    ctx = SimpleNamespace(
        trace_request_ctx={
            "stage_callback": lambda stage, detail="": events.append((stage, detail)),
            "is_https": True,
        }
    )

    async def scenario():
        await trace.on_dns_resolvehost_start[0](None, ctx, SimpleNamespace(host="generativelanguage.googleapis.com"))
        await trace.on_dns_resolvehost_end[0](None, ctx, SimpleNamespace(host="generativelanguage.googleapis.com"))
        await trace.on_connection_create_start[0](None, ctx, SimpleNamespace())
        await trace.on_connection_create_end[0](None, ctx, SimpleNamespace())
        await trace.on_request_chunk_sent[0](None, ctx, SimpleNamespace(chunk=b"{}"))

    asyncio.run(scenario())
    stages = [stage for stage, _ in events]
    assert stages == ["DNS_STARTED", "DNS_OK", "CONNECT_STARTED", "CONNECTED", "TLS_OK", "REQUEST_SENT"]


def test_transport_stall_warning_does_not_claim_offline():
    worker = _Worker()
    analyzer = ErrorAnalyzer(worker)
    exc = TransportStalledError("no progress", delay_seconds=10, transport_stage="REQUEST_SENT")

    action, error_type, returned = analyzer.analyze_and_act(
        exc,
        ("task-id", ("raw_text_translation",)),
        {"total_count": 0, "errors": {}},
    )

    assert action is WorkerAction.RETRY_NON_COUNTABLE
    assert error_type is ErrorType.NETWORK
    assert returned is exc
    warning = next(data for name, data in worker.events if name == "provider_transient_warning_received")
    assert warning["kind"] == "transport_stalled"
    log_text = "\n".join(data.get("message", "") for name, data in worker.events if name == "log_message")
    assert "OFFLINE" in log_text
    assert "stage=REQUEST_SENT" in log_text


def test_gemini_request_path_uses_response_headers_and_trace_context():
    text = read_feature_source(Path("src/full_cycle_app/translation/gemini/api/handlers/gemini.py"))
    assert 'trace_request_ctx=transport_trace' in text
    assert '"RESPONSE_HEADERS"' in text
    assert 'offline=unconfirmed' in text
    assert 'TransportStalledError' in text
