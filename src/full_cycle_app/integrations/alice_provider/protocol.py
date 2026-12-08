from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import AliceConfig

JSON = dict[str, Any]


def _client_timezone(name: str):
    """Resolve Alice client timezone without requiring third-party tzdata on Windows."""
    value = str(name or "Europe/Moscow")
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        # Alice's default profile uses current Moscow civil time (UTC+03:00).
        # This stdlib fallback keeps the bundled editor portable on Windows,
        # where CPython may not ship an IANA timezone database.
        if value == "Europe/Moscow":
            return timezone(timedelta(hours=3), name="MSK")
        if value in {"UTC", "Etc/UTC", "GMT"}:
            return timezone.utc
        raise RuntimeError(
            f"IANA timezone {value!r} недоступен. Установите tzdata либо используйте "
            "ALICE_TIMEZONE=Europe/Moscow/UTC."
        )

CHAT_SUPPORTED_DIRECTIVES = (
    "ScrollToFragmentDirectiveType",
    "LoginWithCallbackDirectiveType",
    "LimitExceededBannerDirectiveType",
    "FewRequestsLeftBannerDirective",
    "ShowBannerDirectiveType",
    "ShowProPurchaseScreenDirectiveType",
    "ShowModalDirectiveType",
    "ShowNotificationDirectiveType",
    "SetChatRequestModeDirectiveType",
    "ShowFullscreenImageGalleryDirectiveType",
    "ZoomImageDirectiveType",
    "DownloadImageDirectiveType",
    "FillChatInputDirectiveType",
    "FinishChatDirectiveType",
    "CreateNewChatDirectiveType",
    "OpenChatListDirectiveType",
    "ChatNavigateBackDirectiveType",
)


def deep_merge(base: JSON, override: JSON) -> JSON:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _message_id() -> str:
    return str(uuid.uuid4())


def message_identity(data: JSON) -> tuple[str | None, str | None, JSON]:
    """Return (namespace, name, header) for common event/directive envelopes."""

    for root_key in ("event", "directive"):
        root = data.get(root_key)
        if isinstance(root, dict):
            header = root.get("header")
            if isinstance(header, dict):
                return header.get("namespace"), header.get("name"), header

    header = data.get("header")
    if isinstance(header, dict):
        return header.get("namespace"), header.get("name"), header

    for value in data.values():
        if not isinstance(value, dict):
            continue
        for root_key in ("event", "directive"):
            root = value.get(root_key)
            if isinstance(root, dict) and isinstance(root.get("header"), dict):
                header = root["header"]
                return header.get("namespace"), header.get("name"), header
    return None, None, {}


def envelope_payload(data: JSON) -> JSON:
    for root_key in ("event", "directive"):
        root = data.get(root_key)
        if isinstance(root, dict) and isinstance(root.get("payload"), dict):
            return root["payload"]
    return {}


def directive_json_response(data: JSON) -> JSON:
    directive = data.get("directive")
    if isinstance(directive, dict):
        payload = directive.get("payload")
        if isinstance(payload, dict):
            response = payload.get("json_response")
            if isinstance(response, dict):
                return response

    for value in data.values():
        if isinstance(value, dict):
            response = directive_json_response(value)
            if response:
                return response
    return {}


@dataclass
class ProtocolBuilder:
    config: AliceConfig
    seq_number: int = 1

    def _header(
        self,
        namespace: str,
        name: str,
        *,
        ref_message_id: str | None = None,
    ) -> JSON:
        header: JSON = {
            "namespace": namespace,
            "name": name,
            "messageId": _message_id(),
            "seqNumber": self.seq_number,
        }
        self.seq_number += 1
        if ref_message_id:
            header["refMessageId"] = ref_message_id
        return header

    def synchronize_state(self) -> JSON:
        cfg = self.config
        payload: JSON = {
            "uuid": cfg.uuid,
            "vins": {
                "application": {
                    "app_id": cfg.app_id,
                    "platform": cfg.platform,
                    "device_id": cfg.device_id,
                }
            },
            "supported_features": list(cfg.supported_features),
            "request": {"experiments": list(cfg.experiments)},
            "speechkitVersion": cfg.speechkit_version,
            "client_analytics_info": {"client_url": "https://alice.yandex.ru/"},
        }
        if cfg.auth_token is not None:
            payload["auth_token"] = cfg.auth_token
        if cfg.icookie is not None:
            payload["icookie"] = cfg.icookie
        if cfg.sae_cookie is not None:
            payload["sae_cookie"] = cfg.sae_cookie
        if cfg.yexp_cookie is not None:
            payload["yexp_cookie"] = cfg.yexp_cookie
        overrides = cfg.sync_payload_overrides
        if isinstance(overrides.get("event"), dict):
            candidate = overrides["event"].get("payload")
            if isinstance(candidate, dict):
                overrides = candidate
        payload = deep_merge(payload, overrides)
        return {"event": {"header": self._header("System", "SynchronizeState"), "payload": payload}}

    def client_subscription_state(
        self,
        dialog_ids: str | list[str] | tuple[str, ...] | set[str],
        *,
        full_content_dialog_id: str | None = None,
    ) -> JSON:
        """Build the browser-shaped subscription snapshot.

        The web client sends the entire known dialog subscription set: the
        foreground dialog uses ``full_content`` while background dialogs use
        ``ping``.  A single string keeps backward compatibility with the old
        one-dialog builder.
        """

        if isinstance(dialog_ids, str):
            ids = [dialog_ids]
            if full_content_dialog_id is None:
                full_content_dialog_id = dialog_ids
        else:
            ids = list(dict.fromkeys(str(value) for value in dialog_ids))

        subscriptions = []
        for dialog_id in ids:
            state = (
                {"full_content": {}}
                if dialog_id == full_content_dialog_id
                else {"ping": {}}
            )
            subscriptions.append({"id": dialog_id, "state": state})

        return {
            "event": {
                "header": self._header("System", "ClientSubscriptionState"),
                "payload": {"subscriptions": subscriptions},
            }
        }

    def pong(self, ping: JSON) -> JSON:
        _, _, ping_header = message_identity(ping)
        ping_message_id = ping_header.get("messageId") or ping_header.get("message_id")
        return {
            "event": {
                "header": self._header(
                    "System",
                    "Pong",
                    ref_message_id=str(ping_message_id) if ping_message_id else None,
                ),
                "payload": {},
            }
        }

    def _application(self) -> JSON:
        cfg = self.config
        now = datetime.now(_client_timezone(cfg.timezone))
        return {
            "app_id": cfg.app_id,
            "app_version": cfg.app_version,
            "platform": cfg.platform,
            "os_version": cfg.os_version,
            "uuid": cfg.uuid,
            "device_id": cfg.device_id,
            "lang": cfg.language,
            "client_time": now.strftime("%Y%m%dT%H%M%S"),
            "timezone": cfg.timezone,
            "timestamp": str(int(time.time())),
        }

    def environment_state(self, dialog_id: str, mode: str, preset: str) -> JSON:
        cfg = self.config
        state: JSON = {
            "endpoints": [
                {
                    "id": cfg.device_id,
                    "capabilities": [
                        {
                            "@type": "type.googleapis.com/NAlice.TAliceCapability",
                            "meta": {},
                            "parameters": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TAliceChatCapability",
                            "meta": {
                                "supported_directives": list(CHAT_SUPPORTED_DIRECTIVES),
                            },
                            "parameters": {
                                "supports_rich_answers": True,
                                "supports_rich_suggests": True,
                                "supports_rich_summary": True,
                            },
                            "state": {
                                "navigation_state": {
                                    "topmost_navigation_entry": {
                                        "id": "chat",
                                        "type": "Chat",
                                        "title": "New chat",
                                        "can_navigate_back": False,
                                    }
                                },
                                "active_chat_dialog_context": {
                                    "dialog_id": dialog_id,
                                    "dialog_type": "DEDICATED_CHAT",
                                    "alice2_mode_info": {
                                        "preset": preset,
                                        "mode": mode,
                                    },
                                },
                            },
                        },
                        {
                            # This is a capability declaration observed in the
                            # public web client. It does not grant a paid plan.
                            "@type": "type.googleapis.com/NAlice.TAliceProCapability",
                            "meta": {
                                "supported_directives": [
                                    "OpenProPurchaseScreenDirectiveType"
                                ]
                            },
                            "parameters": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TBestPriceChatCapability",
                            "meta": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TDivViewCapability",
                            "meta": {},
                            "parameters": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TPersonalDeviceCapability",
                            "meta": {},
                            "parameters": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TAliceLimitsCapability",
                            "meta": {
                                "supported_directives": ["LimitUpdatedDirectiveType"]
                            },
                            "parameters": {},
                            "state": {},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TAliceAppsWidgetCapability",
                            "meta": {},
                            "parameters": {},
                            "state": {"widget_states": []},
                        },
                        {
                            "@type": "type.googleapis.com/NAlice.TAliceAppsCapability",
                            "meta": {
                                "supported_directives": [
                                    "AliceAppsSelectDirectiveType"
                                ]
                            },
                            "parameters": {},
                            "state": {},
                        },
                    ],
                }
            ]
        }
        return deep_merge(state, self.config.environment_state_overrides)

    def _additional_options(self) -> JSON:
        cfg = self.config
        options: JSON = {
            "bass_options": {
                "user_agent": cfg.user_agent,
                "screen_scale_factor": cfg.screen_scale_factor,
            },
            "origin_domain": cfg.origin_domain,
            "supported_features": list(cfg.supported_features),
            "unsupported_features": [],
        }
        if cfg.icookie is not None:
            options["icookie"] = cfg.icookie
        return options

    def text_input(
        self,
        text: str,
        *,
        dialog_id: str,
        request_id: str,
        prev_req_id: str | None = None,
        mode: str = "Pro",
        preset: str = "",
    ) -> JSON:
        if not text.strip():
            raise ValueError("text must not be empty")

        header: JSON = {
            "request_id": request_id,
            "dialog_id": dialog_id,
            "dialog_type": 2,
        }
        if prev_req_id:
            header["prev_req_id"] = prev_req_id

        streaming_options: JSON = {}
        if prev_req_id is None:
            streaming_options["request_with_shown_new_dialog"] = {}

        payload: JSON = {
            "application": self._application(),
            "header": header,
            "request": {
                "event": {"type": "text_input", "text": text},
                "voice_session": False,
                "experiments": list(self.config.experiments),
                "uniproxy_options": {
                    "background_response_streaming_options": streaming_options
                },
                "additional_options": self._additional_options(),
                "environment_state": self.environment_state(dialog_id, mode, preset),
            },
            "format": "audio/ogg;codecs=opus",
            "mime": "audio/webm;codecs=opus",
            "topic": "desktopgeneral",
            "punctuation": False,
            "alice_2_settings": {"preset": preset, "mode": mode},
        }
        overrides = self.config.text_input_overrides
        if isinstance(overrides.get("event"), dict):
            candidate = overrides["event"].get("payload")
            if isinstance(candidate, dict):
                overrides = candidate
        payload = deep_merge(payload, overrides)
        return {"event": {"header": self._header("Vins", "TextInput"), "payload": payload}}
