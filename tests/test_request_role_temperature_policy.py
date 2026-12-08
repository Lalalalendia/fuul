from __future__ import annotations

from source_contracts import read_feature_source
import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

from full_cycle_app.translation.gemini.api.base import BaseApiHandler
from full_cycle_app.translation.gemini.api.handlers.gemini import GeminiApiHandler



class _CaptureHandler(BaseApiHandler):
    def __init__(self):
        # Создает in-memory provider handler для проверки executor forwarding без сети.
        worker = SimpleNamespace(provider_config={"is_async": True, "base_timeout": 1}, is_cancelled=False)
        super().__init__(worker)
        self.captured_temperature = None

    async def call_api(self, prompt, log_prefix, allow_incomplete=False, use_stream=True, debug=False, max_output_tokens=None, temperature_override=None):
        # Запоминает переданный override и немедленно завершает provider coroutine.
        self.captured_temperature = temperature_override
        return "ok"


def _handler() -> BaseApiHandler:
    # Создает base handler только для чистой проверки request-role generation policy.
    return BaseApiHandler(SimpleNamespace(provider_config={"is_async": True}))


def test_main_translation_keeps_user_temperature_unmodified() -> None:
    # Обычный литературный перевод не получает жесткий override и продолжает использовать настройку пользователя.
    handler = _handler()
    assert handler._request_temperature_override("translation") is None
    assert handler._request_temperature_override("translation_recovery") is None
    assert handler._request_temperature_override("glossary") is None


def test_strict_repair_roles_use_lower_deterministic_temperatures() -> None:
    # Repair-операции получают более низкую temperature без изменения числа provider requests.
    handler = _handler()
    assert handler._request_temperature_override("missing_repair") == 0.20
    assert handler._request_temperature_override("alignment_repair") == 0.20
    assert handler._request_temperature_override("completeness_repair") == 0.25
    assert handler._request_temperature_override("missing_unit_repair") == 0.20
    assert handler._request_temperature_override("repair_verify") == 0.15
    assert handler._request_temperature_override("deterministic_repair") == 0.20
    assert handler._request_temperature_override("targeted_repair") == 0.20


def test_temperature_override_is_forwarded_through_provider_contract() -> None:
    # Защищает сигнатуры base/Gemini от regression, при котором role policy вычисляется, но теряется до generationConfig.
    base_signature = inspect.signature(BaseApiHandler.call_api)
    gemini_signature = inspect.signature(GeminiApiHandler.call_api)
    assert "temperature_override" in base_signature.parameters
    assert "temperature_override" in gemini_signature.parameters
    source = inspect.getsource(GeminiApiHandler.call_api)
    assert 'self.worker.temperature if temperature_override is None else temperature_override' in source


def test_native_executor_forwards_temperature_override_without_network_retry() -> None:
    # Проверяет реальную передачу role policy через executor в provider call ровно один раз.
    handler = _CaptureHandler()
    result = asyncio.run(handler._async_executor("prompt", "log", False, False, False, None, 0.20))
    assert result == "ok"
    assert handler.captured_temperature == 0.20


def test_main_translation_fresh_defaults_use_mid_literary_temperature() -> None:
    # Новая установка стартует с 0.5, сохраняя ранее сохраненную пользовательскую temperature без принудительного override.
    controller = read_feature_source(Path("src/full_cycle_app/translation/controller.py"))
    settings_ui = read_feature_source(Path("src/full_cycle_app/translation/ui/settings.py"))
    settings_store = read_feature_source(Path("src/full_cycle_app/translation/gemini/utils/settings.py"))
    assert 'self._options.get("temperature", 0.5)' in controller
    assert 'self.temperature_spin.setValue(0.5)' in settings_ui
    assert 'settings.get("temperature", 0.5)' in settings_ui
    assert "self._cache.get('last_temperature', 0.5)" in settings_store
