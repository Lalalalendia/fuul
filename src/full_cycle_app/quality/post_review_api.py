from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, Callable

from full_cycle_app.translation.gemini.api.base import get_worker_loop
from full_cycle_app.translation.gemini.api.config import _load_providers_config
from full_cycle_app.translation.gemini.api.errors import (
    OperationCancelledError,
    RateLimitExceededError,
    TemporaryRateLimitError,
)
from full_cycle_app.translation.gemini.api.factory import get_api_handler_class


class _ApiWorkerAdapter:
    """Minimal worker contract required by existing API handlers for post-review calls."""

    def __init__(
        self,
        *,
        owner: "PostReviewApiClient",
        provider_config: dict,
        model_config: dict,
        provider_name: str,
        model_name: str,
        api_key: str,
    ) -> None:
        self._owner = owner
        self.provider_config = provider_config
        self.model_config = model_config
        self.settings_manager = owner.settings_manager
        self.session_id = f"post_review:{id(owner)}"
        self.api_provider_name = provider_name
        self.temperature = float(owner.temperature)
        self.thinking_enabled = bool(owner.thinking_enabled)
        self.thinking_budget = int(owner.thinking_budget)
        self.thinking_level = owner.thinking_level
        self.api_key = api_key
        self.worker_id = api_key
        self.model_id = str(model_config.get("id") or model_name)
        self.rpd_limit = int(model_config.get("rpd") or 0)
        self.rpm_value = int(model_config.get("rpm") or 0)
        self.prompt_builder = SimpleNamespace(system_instruction=None)

    @property
    def is_cancelled(self) -> bool:
        return self._owner.is_cancelled

    @is_cancelled.setter
    def is_cancelled(self, value: bool) -> None:
        if value:
            self._owner.request_stop()

    def check_cancellation(self) -> None:
        if self.is_cancelled:
            raise OperationCancelledError("Post-review cancelled by user")

    def _post_event(self, name: str, data: dict | None = None) -> None:
        if name == "log_message" and isinstance(data, dict) and data.get("message"):
            self._owner._log(str(data["message"]))


class PostReviewApiClient:
    """Small synchronous facade over the application's rate-limited/cancelable API handlers."""

    def __init__(
        self,
        *,
        settings_manager,
        api_keys: list[str],
        provider: str,
        model: str,
        proxy_settings: dict | None = None,
        temperature: float = 0.1,
        thinking_enabled: bool = False,
        thinking_budget: int = 0,
        thinking_level: str | None = None,
        stop_event: threading.Event | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.settings_manager = settings_manager
        self.api_keys = [str(key).strip() for key in api_keys if str(key).strip()]
        self.provider = str(provider or "gemini")
        self.model = str(model or "")
        self.proxy_settings = dict(proxy_settings or {})
        self.temperature = float(temperature)
        self.thinking_enabled = bool(thinking_enabled)
        self.thinking_budget = int(thinking_budget or 0)
        self.thinking_level = str(thinking_level or "").strip() or None
        self._stop_event = stop_event or threading.Event()
        self._log_fn = log_fn
        self._next_key = 0
        self._handlers: dict[str, Any] = {}
        self._workers: dict[str, _ApiWorkerAdapter] = {}
        self._provider_config, self._model_config = self._resolve_config()
        self.model_id = str(self._model_config.get("id") or self.model)

    @property
    def is_cancelled(self) -> bool:
        return self._stop_event.is_set()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _log(self, message: str) -> None:
        if callable(self._log_fn):
            try:
                self._log_fn(str(message))
            except Exception:
                pass

    def _resolve_config(self) -> tuple[dict, dict]:
        providers = _load_providers_config()
        source = providers.get(self.provider)
        if not isinstance(source, dict):
            raise ValueError(f"Provider {self.provider!r} не найден")
        provider_config = dict(source)
        models = provider_config.get("models") or {}
        model_source = models.get(self.model)
        if not isinstance(model_source, dict):
            raise ValueError(f"Модель {self.model!r} не найдена у provider {self.provider!r}")
        model_config = dict(model_source)
        model_config.setdefault("id", self.model)
        return provider_config, model_config

    def _key_available(self, api_key: str) -> bool:
        getter = getattr(self.settings_manager, "get_key_info", None)
        key_info = getter(api_key) if callable(getter) else None
        if not isinstance(key_info, dict):
            key_info = {"key": api_key, "provider": self.provider}
        checker = getattr(self.settings_manager, "is_key_limit_active", None)
        return not (callable(checker) and checker(key_info, self.model_id))

    def _pick_key(self) -> str:
        if not self.api_keys:
            raise ValueError("Нет API keys для перепроверки")
        for _ in range(len(self.api_keys)):
            key = self.api_keys[self._next_key % len(self.api_keys)]
            self._next_key = (self._next_key + 1) % len(self.api_keys)
            if self._key_available(key):
                return key
        raise ValueError(f"Все ключи исчерпали лимит для {self.model_id}")

    def _handler_for(self, api_key: str):
        handler = self._handlers.get(api_key)
        if handler is not None:
            return handler
        worker = _ApiWorkerAdapter(
            owner=self,
            provider_config=self._provider_config,
            model_config=self._model_config,
            provider_name=self.provider,
            model_name=self.model,
            api_key=api_key,
        )
        handler_class_name = self._provider_config.get("handler_class")
        handler_class = get_api_handler_class(str(handler_class_name or ""))
        handler = handler_class(worker)
        key_holder = SimpleNamespace(api_key=api_key, worker_id=api_key)
        if handler.setup_client(key_holder, proxy_settings=self.proxy_settings) is False:
            raise ValueError(f"Provider {self.provider} отклонил post-review client setup")
        self._workers[api_key] = worker
        self._handlers[api_key] = handler
        return handler

    def call(
        self,
        prompt: str,
        *,
        request_role: str,
        label: str,
        max_output_tokens: int = 4096,
    ) -> str:
        if self.is_cancelled:
            raise OperationCancelledError("Post-review cancelled by user")
        loop = get_worker_loop()
        last_quota_error: Exception | None = None
        attempts = max(1, len(self.api_keys))
        for _ in range(attempts):
            if self.is_cancelled:
                raise OperationCancelledError("Post-review cancelled by user")
            api_key = self._pick_key()
            handler = self._handler_for(api_key)

            async def run_call():
                return await handler.execute_api_call(
                    prompt,
                    label,
                    allow_incomplete=False,
                    use_stream=False,
                    max_output_tokens=max(512, int(max_output_tokens or 4096)),
                    request_role=str(request_role or "consistency"),
                )

            try:
                return str(loop.run_until_complete(run_call()) or "")
            except (RateLimitExceededError, TemporaryRateLimitError) as exc:
                # Quota/RPM pressure can be key-specific. Rotate without retrying the same key forever.
                last_quota_error = exc
                self._log(f"{label}: ключ временно недоступен, пробую следующий")
        if last_quota_error is not None:
            raise last_quota_error
        raise RuntimeError("Не удалось выбрать API key для перепроверки")

    def close(self) -> None:
        # All handlers in this worker thread share BaseApiHandler's thread-local aiohttp session.
        handler = next(iter(self._handlers.values()), None)
        closer = getattr(handler, "_close_thread_session_internal", None) if handler is not None else None
        if callable(closer):
            try:
                get_worker_loop().run_until_complete(closer())
            except Exception:
                pass
        self._handlers.clear()
        self._workers.clear()
