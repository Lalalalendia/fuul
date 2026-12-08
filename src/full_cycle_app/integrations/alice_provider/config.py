from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_ENDPOINT = "wss://uniproxy.alice.yandex.ru/uni.ws"
DEFAULT_ORIGIN = "https://alice.yandex.ru"
DEFAULT_APP_ID = "ru.yandex.webstandalone.desktop"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/151.0.0.0 Safari/537.36"
)

DEFAULT_SUPPORTED_FEATURES = (
    "background_response_streaming_for_dialog_controls",
    "background_response_streaming_in_read_dialog",
    "background_response_streaming",
    "background_response_streaming_anon",
    "supports_bso_answer",
    "open_link",
    "server_action",
    "show_promo",
    "reminders_and_todos",
    "div2_cards",
    "player_pause_directive",
    "can_open_dialogs_in_tabs",
    "supports_streaming_response",
    "supports_rich_json_cards",
    "builtin_reaction",
    "open_link_by_button",
    "supports_origin_in_separate_card",
    "supports_new_sources_cards",
    "supports_markdown_response",
    "supported_save_chathistory",
    "supported_load_chathistory",
    "supports_unlimited_dialogs_creation",
    "supports_multi_model_dialogs",
    "print_text_in_message_view",
    "show_loader_directive",
    "supports_stringbody_in_div2_card",
    "supports_default_dialog_as_dedicated",
    "whisper",
)

DEFAULT_EXPERIMENTS = (
    "dont_skip_cancel_requests",
    "enable_parallel_requests_to_chats",
    "read_dialogs_for_unauthorized_users",
    "mm_allow_anonymous_request",
    "enable_external_skills_for_webdesktop_and_webtouch",
    "send_show_view_directive_on_supports_show_view_layer_content_interface",
    "standalone_alice_2_0",
    "mm_enable_protocol_scenario=WebAliceControls",
    "exp_flag_chat_dialog_history",
    "exp_flag_chat_dialog_history_main_context_save",
    "div2cards_in_external_skills_for_web_standalone",
    "enable_find_poi_standalone",
    "use_server_pings",
    "enable_onboarding_adaptive_size",
    "standalone_show_fullscreen_image_gallery_directive",
    "draw_picture_enable_controls",
    "alice_has_borders_div_paddings",
    "enable_new_colors_for_alice_chat",
    "erase_serialized_response_from_json_deferred_alice_response",
    "skills_standalone_use_div_render",
    "standalone_skill_card_cloud_ui",
)


def _json_from_env(name: str) -> dict[str, Any]:
    raw = os.getenv(name)
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must contain a JSON object")
    return value


def _json_file_from_env(name: str) -> dict[str, Any]:
    raw = os.getenv(name)
    if not raw:
        return {}
    value = json.loads(Path(raw).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{name} must point to a JSON object file")
    return value


@dataclass
class AliceConfig:
    """Runtime configuration for the direct websocket transport.

    The default request shape mirrors the public alice.yandex.ru web chat.
    This is a protocol compatibility profile only; it does not grant account
    entitlements or bypass product limits.
    """

    endpoint: str = DEFAULT_ENDPOINT
    origin: str = DEFAULT_ORIGIN
    user_agent: str = DEFAULT_USER_AGENT
    accept_language: str = "ru-RU,ru;q=0.9,en;q=0.8"
    app_id: str = DEFAULT_APP_ID
    app_version: str = "unknown"
    platform: str = "windows"
    os_version: str = DEFAULT_USER_AGENT.lower()
    language: str = "ru-RU"
    timezone: str = "Europe/Moscow"
    speechkit_version: str = "4.16.7"
    origin_domain: str = "yandex.ru"
    screen_scale_factor: float = 1.25

    # The captured web client uses the same 32-char id for uuid/device_id.
    uuid: str = field(default_factory=lambda: uuid.uuid4().hex)
    device_id: str | None = None
    auth_token: str | None = field(default_factory=lambda: str(uuid.uuid4()))

    icookie: str | None = None
    sae_cookie: str | None = ""
    yexp_cookie: str | None = ""
    cookie_header: str | None = None

    supported_features: tuple[str, ...] = DEFAULT_SUPPORTED_FEATURES
    experiments: tuple[str, ...] = DEFAULT_EXPERIMENTS

    connect_timeout_s: float = 15.0
    bootstrap_timeout_s: float = 15.0
    hard_timeout_s: float = 360.0
    close_timeout_s: float = 5.0
    require_subscription_ack: bool = True

    # Safe setup retry policy. Retries are allowed only before TextInput has
    # been successfully sent, so the client never duplicates a generation.
    setup_retries: int = 2
    setup_retry_backoff_s: float = 0.5

    sync_payload_overrides: dict[str, Any] = field(default_factory=dict)
    text_input_overrides: dict[str, Any] = field(default_factory=dict)
    environment_state_overrides: dict[str, Any] = field(default_factory=dict)
    websocket_headers: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.device_id:
            self.device_id = self.uuid

    @classmethod
    def from_env(cls) -> "AliceConfig":
        sync_overrides = _json_file_from_env("ALICE_SYNC_PAYLOAD_FILE")
        sync_overrides.update(_json_from_env("ALICE_SYNC_PAYLOAD_JSON"))

        text_overrides = _json_file_from_env("ALICE_TEXT_INPUT_FILE")
        text_overrides.update(_json_from_env("ALICE_TEXT_INPUT_JSON"))

        env_overrides = _json_from_env("ALICE_ENVIRONMENT_STATE_JSON")
        headers = _json_from_env("ALICE_WEBSOCKET_HEADERS_JSON")

        env_uuid = os.getenv("ALICE_UUID")
        env_device_id = os.getenv("ALICE_DEVICE_ID")
        client_id = env_uuid or env_device_id or uuid.uuid4().hex

        kwargs: dict[str, Any] = {
            "endpoint": os.getenv("ALICE_ENDPOINT", DEFAULT_ENDPOINT),
            "origin": os.getenv("ALICE_ORIGIN", DEFAULT_ORIGIN),
            "user_agent": os.getenv("ALICE_USER_AGENT", DEFAULT_USER_AGENT),
            "accept_language": os.getenv("ALICE_ACCEPT_LANGUAGE", "ru-RU,ru;q=0.9,en;q=0.8"),
            "app_id": os.getenv("ALICE_APP_ID", DEFAULT_APP_ID),
            "app_version": os.getenv("ALICE_APP_VERSION", "unknown"),
            "platform": os.getenv("ALICE_PLATFORM", "windows"),
            "language": os.getenv("ALICE_LANGUAGE", "ru-RU"),
            "timezone": os.getenv("ALICE_TIMEZONE", "Europe/Moscow"),
            "speechkit_version": os.getenv("ALICE_SPEECHKIT_VERSION", "4.16.7"),
            "origin_domain": os.getenv("ALICE_ORIGIN_DOMAIN", "yandex.ru"),
            "screen_scale_factor": float(os.getenv("ALICE_SCREEN_SCALE_FACTOR", "1.25")),
            "uuid": env_uuid or client_id,
            "device_id": env_device_id or client_id,
            "auth_token": os.getenv("ALICE_AUTH_TOKEN") or str(uuid.uuid4()),
            "icookie": os.getenv("ALICE_ICOOKIE"),
            "sae_cookie": os.getenv("ALICE_SAE_COOKIE", ""),
            "yexp_cookie": os.getenv("ALICE_YEXP_COOKIE", ""),
            "cookie_header": os.getenv("ALICE_COOKIE_HEADER"),
            "sync_payload_overrides": sync_overrides,
            "text_input_overrides": text_overrides,
            "environment_state_overrides": env_overrides,
            "websocket_headers": {str(k): str(v) for k, v in headers.items()},
        }
        if os.getenv("ALICE_OS_VERSION"):
            kwargs["os_version"] = os.environ["ALICE_OS_VERSION"]
        elif os.getenv("ALICE_USER_AGENT"):
            kwargs["os_version"] = os.environ["ALICE_USER_AGENT"].lower()
        for env_name, field_name in (
            ("ALICE_CONNECT_TIMEOUT_S", "connect_timeout_s"),
            ("ALICE_BOOTSTRAP_TIMEOUT_S", "bootstrap_timeout_s"),
            ("ALICE_HARD_TIMEOUT_S", "hard_timeout_s"),
            ("ALICE_SETUP_RETRY_BACKOFF_S", "setup_retry_backoff_s"),
        ):
            if os.getenv(env_name):
                kwargs[field_name] = float(os.environ[env_name])
        if os.getenv("ALICE_SETUP_RETRIES"):
            kwargs["setup_retries"] = max(0, int(os.environ["ALICE_SETUP_RETRIES"]))
        return cls(**kwargs)
