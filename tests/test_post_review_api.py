from __future__ import annotations

from full_cycle_app.quality.post_review_api import PostReviewApiClient
from full_cycle_app.translation.gemini.api.base import BaseApiHandler
from full_cycle_app.translation.gemini.api.errors import TemporaryRateLimitError


class _Settings:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    def get_key_info(self, api_key: str) -> dict:
        return {"key": api_key, "provider": "provider-test"}

    def is_key_limit_active(self, _key_info: dict, _model_id: str) -> bool:
        return False

    def get_remaining_request_budget(self, _api_key: str, _model_id: str, _rpd_limit: int):
        return None

    def try_consume_request_budget(self, api_key: str, model_id: str, _rpd_limit: int, *, required: int = 1):
        self.requests.append((api_key, model_id))
        return True, None, None


class _Handler(BaseApiHandler):
    def setup_client(self, client_override=None, proxy_settings=None):
        self.proxy_settings = proxy_settings
        self.worker.api_key = client_override.api_key
        return True

    async def call_api(
        self,
        prompt,
        log_prefix,
        allow_incomplete=False,
        use_stream=True,
        debug=False,
        max_output_tokens=None,
        temperature_override=None,
    ):
        _ = (prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override)
        if self.worker.api_key == "key-a":
            raise TemporaryRateLimitError("test rpm", delay_seconds=1)
        return '{"ok":true}'


def test_post_review_api_reuses_base_handler_contract_and_rotates_quota_key(monkeypatch) -> None:
    import full_cycle_app.quality.post_review_api as module

    provider = {
        "handler_class": "TestHandler",
        "is_async": True,
        "base_timeout": 2.0,
        "models": {
            "Model Test": {
                "id": "model-test",
                "rpd": 100,
                "rpm": 100,
                "max_output_tokens": 8192,
                "context_length": 1_000_000,
            }
        },
    }
    monkeypatch.setattr(module, "_load_providers_config", lambda: {"provider-test": provider})
    monkeypatch.setattr(module, "get_api_handler_class", lambda _name: _Handler)
    settings = _Settings()
    client = PostReviewApiClient(
        settings_manager=settings,
        api_keys=["key-a", "key-b"],
        provider="provider-test",
        model="Model Test",
    )
    try:
        assert client.call("prompt", request_role="book_consistency", label="review") == '{"ok":true}'
        assert settings.requests == [("key-a", "model-test"), ("key-b", "model-test")]
    finally:
        client.close()
