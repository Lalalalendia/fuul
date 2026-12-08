from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.api.errors import ProviderRequestError, ProviderUnavailableError
from full_cycle_app.translation.gemini.api.handlers.gemini import GeminiApiHandler
from full_cycle_app.translation.gemini.api import model_discovery


PROVIDERS_PATH = Path("src/full_cycle_app/resources/translation/api_providers.json")


class _Response:
    def __init__(self, status=400, payload=None):
        self.status = status
        self._payload = payload or {"error": {"code": status, "status": "INVALID_ARGUMENT", "message": "synthetic"}}

    async def text(self):
        return json.dumps(self._payload)


class _RequestContext:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Session:
    def __init__(self, response=None):
        self.response = response or _Response()
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _RequestContext(self.response)


class _Worker(SimpleNamespace):
    def _post_event(self, *_args, **_kwargs):
        return None


def _capture_generation_config(model_config: dict, *, temperature_override=0.2) -> dict:
    worker = _Worker(
        provider_config={"base_timeout": 1, "stream_idle_timeout": 1, "stream_log_interval": 10},
        model_config=dict(model_config),
        model_id=str(model_config["id"]),
        api_key="AIza-test-1234",
        temperature=0.5,
        thinking_enabled=False,
        thinking_level=None,
        thinking_budget=0,
        prompt_builder=SimpleNamespace(system_instruction=""),
        run_diagnostics=None,
    )
    handler = GeminiApiHandler(worker)
    handler.default_url = f"https://generativelanguage.googleapis.com/v1beta/models/{worker.model_id}:generateContent"
    session = _Session()

    async def fake_session():
        return session

    handler._get_or_create_session_internal = fake_session
    with pytest.raises(ProviderRequestError):
        asyncio.run(handler.call_api("hello", "modern-model-test", use_stream=False, temperature_override=temperature_override))
    assert len(session.calls) == 1
    return session.calls[0][1]["json"]["generationConfig"]


def test_packaged_gemini_lineup_has_modern_models_and_stable_25_endpoints():
    data = json.loads(PROVIDERS_PATH.read_text(encoding="utf-8"))
    models = data["gemini"]["models"]

    expected = {
        "Gemini 3.8 Flash": ("gemini-3.8-flash", ["low", "medium", "high"]),
        "Gemini 3.7 Flash": ("gemini-3.7-flash", ["low", "medium", "high"]),
        "Gemini 3.6 Flash": ("gemini-3.6-flash", ["minimal", "low", "medium", "high"]),
        "Gemini 3.5 Flash": ("gemini-3.5-flash", ["minimal", "low", "medium", "high"]),
        "Gemini 3.5 Flash-Lite": ("gemini-3.5-flash-lite", ["minimal", "low", "medium", "high"]),
        "Gemini 3.1 Pro Preview (Rescue)": ("gemini-3.1-pro-preview", ["low", "medium", "high"]),
    }
    for display_name, (model_id, levels) in expected.items():
        cfg = models[display_name]
        assert cfg["id"] == model_id
        assert cfg["context_length"] == 1_048_576
        assert cfg["max_output_tokens"] == 65_536
        assert cfg["thinkingLevel"] == levels
        assert cfg["omit_sampling_parameters"] is True

    assert models["Gemini 3.1 Pro Preview (Rescue)"]["rescue_model"] is True
    assert models["Gemini 2.5 Flash"]["id"] == "gemini-2.5-flash"
    assert models["Gemini 2.5 Flash-Lite"]["id"] == "gemini-2.5-flash-lite"
    assert "preview-09-2025" not in models["Gemini 2.5 Flash"]["id"]
    assert "preview-09-2025" not in models["Gemini 2.5 Flash-Lite"]["id"]
    assert "Gemini Robotics-ER 1.5 Preview" not in models


def test_default_model_is_gemini_38_flash():
    assert api_config.default_model_name() == "Gemini 3.8 Flash"


def test_gemini_38_request_omits_deprecated_temperature_and_uses_valid_low_thinking_level():
    generation_config = _capture_generation_config(
        {
            "id": "gemini-3.8-flash",
            "max_output_tokens": 65536,
            "min_thinking_budget": "low",
            "thinkingLevel": ["low", "medium", "high"],
            "omit_sampling_parameters": True,
        }
    )
    assert "temperature" not in generation_config
    assert "topP" not in generation_config
    assert "topK" not in generation_config
    assert generation_config["thinkingConfig"] == {"thinkingLevel": "low"}


def test_legacy_gemini_25_request_still_keeps_role_temperature_override():
    generation_config = _capture_generation_config(
        {
            "id": "gemini-2.5-flash",
            "max_output_tokens": 65536,
            "min_thinking_budget": False,
        },
        temperature_override=0.2,
    )
    assert generation_config["temperature"] == 0.2
    assert "thinkingConfig" not in generation_config


def test_models_list_discovery_uses_header_key_paginates_and_filters_generate_content(monkeypatch):
    calls = []
    pages = [
        {
            "models": [
                {
                    "name": "models/gemini-future-flash",
                    "displayName": "Gemini Future Flash",
                    "inputTokenLimit": 999999,
                    "outputTokenLimit": 55555,
                    "supportedGenerationMethods": ["generateContent", "countTokens"],
                },
                {
                    "name": "models/embed-only",
                    "supportedGenerationMethods": ["embedContent"],
                },
            ],
            "nextPageToken": "next-token",
        },
        {
            "models": [
                {
                    "baseModelId": "gemini-another-future",
                    "displayName": "Gemini Another Future",
                    "supportedActions": ["generateContent"],
                }
            ]
        },
    ]

    class _ListResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def fake_get(url, *, headers, params, timeout):
        calls.append((url, dict(headers), dict(params), timeout))
        return _ListResponse(pages[len(calls) - 1])

    monkeypatch.setattr(model_discovery.requests, "get", fake_get)
    result = model_discovery.discover_gemini_models("AIza-secret-1234", timeout=3.0)

    assert [item["id"] for item in result] == ["gemini-future-flash", "gemini-another-future"]
    assert len(calls) == 2
    assert all("key=" not in call[0] for call in calls)
    assert calls[0][1]["x-goog-api-key"] == "AIza-secret-1234"
    assert calls[0][2] == {"pageSize": 1000}
    assert calls[1][2]["pageToken"] == "next-token"


def test_runtime_registration_adds_unknown_model_without_overwriting_builtins():
    api_config.initialize_configs()
    try:
        built_in = dict(api_config.all_models()["Gemini 3.8 Flash"])
        added = api_config.register_discovered_gemini_models(
            [
                {
                    "id": "gemini-3.8-flash",
                    "displayName": "Should Not Replace Builtin",
                    "inputTokenLimit": 1,
                    "outputTokenLimit": 1,
                },
                {
                    "id": "gemini-future-flash",
                    "displayName": "Gemini Future Flash",
                    "inputTokenLimit": 777777,
                    "outputTokenLimit": 44444,
                },
            ]
        )
        assert added == ["Gemini Future Flash"]
        assert api_config.all_models()["Gemini 3.8 Flash"] == built_in
        dynamic = api_config.all_models()["Gemini Future Flash"]
        assert dynamic["id"] == "gemini-future-flash"
        assert dynamic["context_length"] == 777777
        assert dynamic["max_output_tokens"] == 44444
        assert dynamic["provider"] == "gemini"
        assert dynamic["discovered"] is True
        assert dynamic["min_thinking_budget"] is False
    finally:
        api_config.initialize_configs()


def test_failed_only_retry_prefers_rescue_model_even_over_saved_default():
    setup_source = Path("src/full_cycle_app/ui/main_window/translation_setup.py").read_text(encoding="utf-8")
    settings_source = Path("src/full_cycle_app/translation/ui/settings.py").read_text(encoding="utf-8")

    assert 'if retry_failed_only:' in setup_source
    assert 'cfg.get("rescue_model")' in setup_source
    assert 'prefer_default_model=retry_failed_only' in setup_source
    assert 'if prefer_default_model' in settings_source
    assert '(default_model or saved.get("model") or "")' in settings_source


def _failover_worker(model_id: str = "gemini-3.8-flash", *, owner=None):
    api_config.initialize_configs()
    provider = api_config.api_providers()["gemini"]
    cfg = next(dict(item) for item in provider["models"].values() if item.get("id") == model_id)
    owner = owner or SimpleNamespace()
    return _Worker(
        provider_config=provider,
        model_config=cfg,
        model_id=model_id,
        api_key="AIza-test-1234",
        api_key_manager=owner,
        session_id="failover-session",
        rpm_value=cfg.get("rpm", 5),
        rpm_limit=cfg.get("rpm", 5),
        rpd_limit=cfg.get("rpd", 20),
        max_concurrent_requests=cfg.get("max_concurrent_requests", 1),
        brigade_size=cfg.get("max_concurrent_requests", 1),
    )


def _provider_503(model_id: str, *, stage="STREAM_ERROR"):
    return ProviderUnavailableError(
        "Gemini временно недоступен (503): The model is overloaded. Please try again later.",
        delay_seconds=20,
        http_status=503,
        provider_status="UNAVAILABLE",
        provider_reason="MODEL_OVERLOADED",
        failure_stage=stage,
        model_id=model_id,
    )


def test_model_failover_is_sticky_session_wide_after_two_provider_failures():
    owner = SimpleNamespace()
    worker_a = _failover_worker(owner=owner)
    handler_a = GeminiApiHandler(worker_a)

    first = handler_a.note_provider_transient(_provider_503("gemini-3.8-flash"))
    assert first["switched"] is False
    assert first["streak"] == 1
    assert worker_a.model_id == "gemini-3.8-flash"

    second = handler_a.note_provider_transient(_provider_503("gemini-3.8-flash"))
    assert second["switched"] is True
    assert second["active_model_id"] == "gemini-3.7-flash"
    assert worker_a.model_id == "gemini-3.7-flash"
    assert "gemini-3.7-flash:generateContent" in handler_a.default_url

    # Другой worker/key той же session подхватывает sticky active model перед новым admission.
    worker_b = _failover_worker(owner=owner)
    handler_b = GeminiApiHandler(worker_b)
    assert worker_b.model_id == "gemini-3.8-flash"
    handler_b.prepare_request_model(request_role="translation")
    assert worker_b.model_id == "gemini-3.7-flash"


def test_failover_advances_37_to_36_and_ignores_late_38_failure():
    owner = SimpleNamespace()
    worker = _failover_worker(owner=owner)
    handler = GeminiApiHandler(worker)
    handler.note_provider_transient(_provider_503("gemini-3.8-flash"))
    handler.note_provider_transient(_provider_503("gemini-3.8-flash"))
    assert worker.model_id == "gemini-3.7-flash"

    late = handler.note_provider_transient(_provider_503("gemini-3.8-flash"))
    assert late["stale_failure"] is True
    assert worker.model_id == "gemini-3.7-flash"

    one = handler.note_provider_transient(_provider_503("gemini-3.7-flash"))
    two = handler.note_provider_transient(_provider_503("gemini-3.7-flash"))
    assert one["switched"] is False
    assert two["switched"] is True
    assert worker.model_id == "gemini-3.6-flash"


def test_full_provider_success_resets_failover_streak_without_failback():
    worker = _failover_worker()
    handler = GeminiApiHandler(worker)
    handler.note_provider_transient(_provider_503("gemini-3.8-flash"))
    state = handler._failover_state()
    assert state["provider_error_streak"] == 1
    handler.note_provider_success()
    assert state["provider_error_streak"] == 0
    assert state["active_model_id"] == "gemini-3.8-flash"


def test_provider_unavailable_error_keeps_machine_readable_cause():
    exc = _provider_503("gemini-3.8-flash")
    assert exc.http_status == 503
    assert exc.provider_status == "UNAVAILABLE"
    assert exc.provider_reason == "MODEL_OVERLOADED"
    assert exc.failure_stage == "STREAM_ERROR"
    assert exc.model_id == "gemini-3.8-flash"


def test_provider_config_declares_expected_flash_failover_chain():
    data = json.loads(PROVIDERS_PATH.read_text(encoding="utf-8"))
    policy = data["gemini"]["model_failover"]
    assert policy["enabled"] is True
    assert policy["provider_error_threshold"] == 2
    assert policy["sticky_for_session"] is True
    assert policy["chain"] == ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"]
