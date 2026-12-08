import asyncio
import json

import pytest

from full_cycle_app.translation.gemini.api.errors import (
    ErrorType,
    NetworkError,
    ProviderUnavailableError,
    TemporaryRateLimitError,
    WorkerAction,
    ApiKeyAuthenticationError,
)
from full_cycle_app.translation.gemini.api.base import BaseApiHandler
from full_cycle_app.translation.gemini.api.handlers.gemini import GeminiApiHandler
from full_cycle_app.translation.gemini.core.worker_helpers.error_analyzer import ErrorAnalyzer


class _FakeTaskManager:
    def _get_task_display_name(self, task_payload):
        # Возвращает стабильное имя тестовой задачи без зависимости от реального TaskManager.
        return "test-task"


class _FakeScheduler:
    def __init__(self):
        # Хранит минимальное состояние RPM scheduler для теста ErrorAnalyzer.
        self.rpm = 5

    def get_rpm(self):
        # Возвращает текущий RPM тестового scheduler.
        return self.rpm

    def decrease_rpm(self, percentage=25):
        # Имитирует существующее уменьшение RPM для настоящего rate-limit события.
        self.rpm = max(1, self.rpm - 1)

    def update_last_request_time(self, delay):
        # Принимает cooldown без реального ожидания в тесте.
        return None


class _FakeWorker:
    def __init__(self):
        # Собирает минимальные worker dependencies и опубликованные события для проверки taxonomy.
        self.task_manager = _FakeTaskManager()
        self.model_id = "gemini-test"
        self.worker_id = "worker-test"
        self.rpm_limiter = _FakeScheduler()
        self.events = []

    def _post_event(self, name, data=None):
        # Сохраняет события worker вместо отправки их в реальный event bus.
        self.events.append((name, data or {}))


class _FakeResponse:
    def __init__(self, status, payload):
        # Хранит HTTP status и JSON body для unit-теста Gemini error classifier.
        self.status = status
        self._payload = payload

    async def text(self):
        # Возвращает сериализованный provider error body как aiohttp response.text().
        return json.dumps(self._payload)


def test_provider_unavailable_is_non_countable_and_does_not_emit_key_warning():
    # Проверяет, что provider 503 не превращается в warning конкретного API-ключа.
    worker = _FakeWorker()
    analyzer = ErrorAnalyzer(worker)

    action, error_type, _ = analyzer.analyze_and_act(
        ProviderUnavailableError("Gemini unavailable", delay_seconds=20),
        ("task-id", ("raw_text_translation",)),
        {},
    )

    event_names = [name for name, _ in worker.events]
    assert action is WorkerAction.RETRY_NON_COUNTABLE
    assert error_type is ErrorType.PROVIDER_UNAVAILABLE
    assert "provider_transient_warning_received" in event_names
    assert "temporary_limit_warning_received" not in event_names
    assert not any(name == "fatal_error" for name in event_names)


def test_network_failure_is_non_countable_and_does_not_emit_key_warning():
    # Проверяет, что transport/stall failure не расходует key warning budget.
    worker = _FakeWorker()
    analyzer = ErrorAnalyzer(worker)

    action, error_type, _ = analyzer.analyze_and_act(
        NetworkError("stream stalled", delay_seconds=10),
        ("task-id", ("raw_text_translation",)),
        {},
    )

    event_names = [name for name, _ in worker.events]
    assert action is WorkerAction.RETRY_NON_COUNTABLE
    assert error_type is ErrorType.NETWORK
    assert "provider_transient_warning_received" in event_names
    assert "temporary_limit_warning_received" not in event_names
    assert not any(name == "fatal_error" for name in event_names)


def test_provider_unavailable_is_separate_provider_outcome():
    # Проверяет, что provider outage не маскируется под потерю локальной сети.
    worker = _FakeWorker()
    worker.provider_config = {}
    handler = BaseApiHandler(worker)

    assert handler._network_outcome_for_error(ProviderUnavailableError("Gemini unavailable")) == "provider_error"


def test_http_503_is_classified_as_provider_unavailable():
    # Проверяет, что HTTP 503 имеет отдельный provider scope вместо key rate-limit scope.
    worker = _FakeWorker()
    worker.provider_config = {}
    worker.run_diagnostics = None
    worker.api_key = "test-key"
    handler = GeminiApiHandler(worker)
    response = _FakeResponse(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "The service is temporarily unavailable."}})

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(handler._handle_error_response(response, None))


def test_http_429_remains_temporary_rate_limit():
    # Проверяет, что исправление 503 не ломает существующую классификацию временного 429.
    worker = _FakeWorker()
    worker.provider_config = {}
    worker.run_diagnostics = None
    worker.api_key = "test-key"
    handler = GeminiApiHandler(worker)
    response = _FakeResponse(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Too many requests."}})

    with pytest.raises(TemporaryRateLimitError):
        asyncio.run(handler._handle_error_response(response, None))

from types import SimpleNamespace

from full_cycle_app.translation.gemini.api.errors import (
    ProviderRequestError,
    RateLimitExceededError,
)


def test_http_400_bad_request_is_provider_request_not_key_quota():
    # Malformed request must stop the session/config path, not burn API keys as exhausted quota.
    worker = _FakeWorker()
    worker.provider_config = {}
    worker.run_diagnostics = None
    worker.api_key = "test-key"
    worker.model_id = "gemini-3-flash-preview"
    handler = GeminiApiHandler(worker)
    response = _FakeResponse(
        400,
        {
            "error": {
                "code": 400,
                "status": "INVALID_ARGUMENT",
                "message": "Invalid value at 'generation_config.thinking_config.thinking_level'.",
            }
        },
    )

    with pytest.raises(ProviderRequestError) as exc_info:
        asyncio.run(handler._handle_error_response(response, None))

    assert "gemini-3-flash-preview" in str(exc_info.value)
    assert "thinking_level" in str(exc_info.value)


def test_http_400_api_key_invalid_uses_machine_reason_and_preserves_message():
    # Real API_KEY_INVALID remains key-scoped, but we preserve Google's actual diagnostic text.
    worker = _FakeWorker()
    worker.provider_config = {}
    worker.run_diagnostics = None
    worker.api_key = "AIza-test-1234"
    handler = GeminiApiHandler(worker)
    response = _FakeResponse(
        400,
        {
            "error": {
                "code": 400,
                "status": "INVALID_ARGUMENT",
                "message": "API key not valid. Please pass a valid API key.",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "API_KEY_INVALID",
                        "domain": "googleapis.com",
                    }
                ],
            }
        },
    )

    with pytest.raises(ApiKeyAuthenticationError) as exc_info:
        asyncio.run(handler._handle_error_response(response, None))

    assert "…1234" in str(exc_info.value)
    assert "API key not valid" in str(exc_info.value)
    assert exc_info.value.http_status == 400



def test_http_401_aq_auth_key_is_authentication_not_quota():
    worker = _FakeWorker()
    worker.provider_config = {}
    worker.run_diagnostics = None
    worker.api_key = "AQ." + "A" * 48
    worker.model_id = "gemini-3-flash-preview"
    handler = GeminiApiHandler(worker)
    response = _FakeResponse(
        401,
        {
            "error": {
                "code": 401,
                "status": "UNAUTHENTICATED",
                "message": "ACCESS_TOKEN_TYPE_UNSUPPORTED",
                "details": [{"reason": "ACCESS_TOKEN_TYPE_UNSUPPORTED"}],
            }
        },
    )

    with pytest.raises(ApiKeyAuthenticationError) as exc_info:
        asyncio.run(handler._handle_error_response(response, None))

    assert exc_info.value.http_status == 401
    assert "ACCESS_TOKEN_TYPE_UNSUPPORTED" in str(exc_info.value)


def test_authentication_error_aborts_only_worker_and_rotates_key():
    worker = _FakeWorker()
    analyzer = ErrorAnalyzer(worker)
    exc = ApiKeyAuthenticationError("provider rejected key", http_status=401, provider_status="UNAUTHENTICATED")

    action, error_type, _ = analyzer.analyze_and_act(
        exc,
        ("task-id", ("raw_text_translation",)),
        {},
    )

    assert action is WorkerAction.ABORT_WORKER
    assert error_type is ErrorType.AUTHENTICATION
    fatal_payloads = [data["payload"] for name, data in worker.events if name == "fatal_error"]
    assert fatal_payloads[-1]["type"] == "authentication"

def test_provider_request_error_aborts_worker_without_quota_classification():
    # Request-shape failures are provider/session fatal, but not quota/key exhaustion events.
    worker = _FakeWorker()
    analyzer = ErrorAnalyzer(worker)

    action, error_type, _ = analyzer.analyze_and_act(
        ProviderRequestError("bad Gemini request"),
        ("task-id", ("raw_text_translation",)),
        {},
    )

    assert action is WorkerAction.ABORT_WORKER
    assert error_type is ErrorType.PROVIDER_REQUEST
    fatal_payloads = [data["payload"] for name, data in worker.events if name == "fatal_error"]
    assert fatal_payloads
    assert fatal_payloads[-1]["type"] == "provider_request"


class _CaptureResponse(_FakeResponse):
    pass


class _CaptureRequestContext:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _CaptureSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _CaptureRequestContext(self.response)


def test_gemini3_rest_request_uses_header_key_and_lowercase_thinking_level():
    # Protects the exact Gemini 3 REST shape that previously produced immediate HTTP 400 responses.
    worker = _FakeWorker()
    worker.provider_config = {"base_timeout": 1, "stream_idle_timeout": 1, "stream_log_interval": 10}
    worker.model_config = {
        "id": "gemini-3-flash-preview",
        "min_thinking_budget": "minimal",
        "thinkingLevel": ["minimal", "low", "medium", "high"],
        "max_output_tokens": 32768,
    }
    worker.api_key = "AIza-test-1234"
    worker.temperature = 0.5
    worker.thinking_enabled = False
    worker.thinking_level = None
    worker.thinking_budget = 0
    worker.prompt_builder = SimpleNamespace(system_instruction="")
    worker.run_diagnostics = None
    handler = GeminiApiHandler(worker)
    handler.default_url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3-flash-preview:generateContent"
    response = _CaptureResponse(
        400,
        {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "synthetic bad request"}},
    )
    session = _CaptureSession(response)

    async def fake_session():
        return session

    handler._get_or_create_session_internal = fake_session

    with pytest.raises(ProviderRequestError):
        asyncio.run(handler.call_api("hello", "test", use_stream=False))

    assert len(session.calls) == 1
    url, kwargs = session.calls[0]
    assert "?key=" not in url
    assert kwargs["headers"]["x-goog-api-key"] == "AIza-test-1234"
    assert kwargs["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_gemini_setup_client_keeps_api_key_out_of_url():
    worker = _FakeWorker()
    worker.provider_config = {"is_async": True}
    worker.model_config = {"id": "gemini-3-flash-preview"}
    handler = GeminiApiHandler(worker)
    handler._proactive_session_init = lambda: None

    assert handler.setup_client(SimpleNamespace(api_key="  AIza-test-1234  ")) is True
    assert worker.api_key == "AIza-test-1234"
    assert handler.default_url.endswith("/models/gemini-3-flash-preview:generateContent")
    assert "?key=" not in handler.default_url


class _HangingAsyncIterator:
    def __init__(self):
        self.calls = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.calls += 1
        if self.calls == 1:
            return b"first"
        await asyncio.sleep(1.0)
        return b"late"


class _HangingContent:
    def __init__(self):
        self.iterator = _HangingAsyncIterator()

    def iter_any(self):
        return self.iterator


class _HangingResponse:
    def __init__(self):
        self.content = _HangingContent()


def test_stream_chunk_watchdog_enforces_application_idle_timeout():
    # Защищает от сценария HTTP 200 + несколько frames + бесконечно открытый body без новых байтов.
    worker = _FakeWorker()
    worker.provider_config = {}
    handler = GeminiApiHandler(worker)
    response = _HangingResponse()

    async def scenario():
        chunks = handler._iter_stream_chunks_with_idle_timeout(response, 0.01)
        first = await chunks.__anext__()
        assert first == b"first"
        with pytest.raises(asyncio.TimeoutError):
            await chunks.__anext__()

    asyncio.run(scenario())


def test_gemini_provider_global_concurrency_cap_overrides_key_count_product():
    # Пять ключей по 10 concurrent раньше давали ceiling=50; provider cap должен удерживать общий fan-out на 8.
    class _KeyManager:
        api_keys = ["k1", "k2", "k3", "k4", "k5"]

        def __init__(self):
            self.args = None

        def get_network_controller(self, identity, max_inflight, start_interval):
            self.args = (identity, max_inflight, start_interval)
            return self

    worker = _FakeWorker()
    worker.provider_config = {
        "global_max_concurrent_requests": 8,
        "global_request_start_interval_seconds": 0.35,
    }
    worker.model_config = {}
    worker.max_concurrent_requests = 10
    worker.session_id = "session-test"
    worker.api_key_manager = _KeyManager()
    handler = BaseApiHandler(worker)

    controller = handler._network_controller()

    assert controller is worker.api_key_manager
    assert worker.api_key_manager.args == ("session-test", 8, 0.35)


def test_gemini_setup_client_accepts_aq_authorization_key_without_transport_rewrite():
    worker = _FakeWorker()
    worker.provider_config = {"is_async": True}
    worker.model_config = {"id": "gemini-3-flash-preview"}
    handler = GeminiApiHandler(worker)
    handler._proactive_session_init = lambda: None
    aq_key = "AQ." + "Z" * 48

    assert handler.setup_client(SimpleNamespace(api_key=f"  {aq_key}  ")) is True
    assert worker.api_key == aq_key
    assert "?key=" not in handler.default_url


def test_provider_transient_log_exposes_exact_cause_and_failover_decision():
    worker = _FakeWorker()

    class _FailoverHook:
        def note_provider_transient(self, exc):
            return {
                "enabled": True,
                "switched": True,
                "failure_model_id": "gemini-3.8-flash",
                "active_model_id": "gemini-3.7-flash",
                "threshold": 2,
                "streak": 2,
                "next_model_id": "gemini-3.7-flash",
                "stale_failure": False,
            }

    worker.api_handler_instance = _FailoverHook()
    exc = ProviderUnavailableError(
        "Gemini temporarily unavailable: high demand",
        delay_seconds=20,
        http_status=503,
        provider_status="UNAVAILABLE",
        provider_reason="MODEL_OVERLOADED",
        failure_stage="STREAM_ERROR",
        model_id="gemini-3.8-flash",
    )
    analyzer = ErrorAnalyzer(worker)
    action, error_type, _ = analyzer.analyze_and_act(
        exc,
        ("task-id", ("raw_text_translation",)),
        {},
    )

    messages = [data.get("message", "") for name, data in worker.events if name == "log_message"]
    cause = next(message for message in messages if message.startswith("[TRANSIENT-CAUSE]"))
    failover = next(message for message in messages if "[MODEL-FAILOVER]" in message)
    assert action is WorkerAction.RETRY_NON_COUNTABLE
    assert error_type is ErrorType.PROVIDER_UNAVAILABLE
    assert "model=gemini-3.8-flash" in cause
    assert "http=503" in cause
    assert "status=UNAVAILABLE" in cause
    assert "reason=MODEL_OVERLOADED" in cause
    assert "stage=STREAM_ERROR" in cause
    assert "gemini-3.8-flash → gemini-3.7-flash" in failover
