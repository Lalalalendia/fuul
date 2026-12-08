from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

from .config import AliceConfig
from .models import ProviderError
from .protocol import (
    ProtocolBuilder,
    directive_json_response,
    envelope_payload,
    message_identity,
)
from .streaming import extract_vins_response_text

JSON = dict[str, Any]
LOGGER = logging.getLogger("alice_provider.session")


def _safe_scalar(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, int, float)):
        return repr(value)
    if isinstance(value, str):
        # Server error/status messages are useful, but avoid dumping arbitrary
        # user/model text into debug logs.
        compact = value.replace("\r", " ").replace("\n", " ").strip()
        if len(compact) <= 160:
            return repr(compact)
    return None


def _find_status_fields(obj: Any, *, path: str = "", depth: int = 0) -> list[str]:
    if depth > 5:
        return []
    out: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_l = str(key).lower()
            child_path = f"{path}.{key}" if path else str(key)
            sensitive = any(token in key_l for token in ("token", "cookie", "authorization", "auth_token"))
            interesting = any(token in key_l for token in ("error", "status", "reason", "code")) or key_l in {
                "is_streaming", "is_last", "result", "success", "finished", "finish_reason"
            }
            if interesting and not sensitive:
                scalar = _safe_scalar(value)
                if scalar is not None:
                    out.append(f"{child_path}={scalar}")
            if isinstance(value, (dict, list)):
                out.extend(_find_status_fields(value, path=child_path, depth=depth + 1))
    elif isinstance(obj, list):
        for i, value in enumerate(obj[:20]):
            if isinstance(value, (dict, list)):
                out.extend(_find_status_fields(value, path=f"{path}[{i}]", depth=depth + 1))
    return out[:8]


def _vins_response_summary(frame: JSON) -> str:
    directive = frame.get("directive")
    if not isinstance(directive, dict):
        return ""
    header = directive.get("header")
    payload = directive.get("payload")
    header = header if isinstance(header, dict) else {}
    payload = payload if isinstance(payload, dict) else {}
    response = payload.get("response")
    response = response if isinstance(response, dict) else {}

    details: list[str] = []
    for key in ("request_id", "dialog_id", "response_id", "session_id"):
        value = header.get(key)
        if value is not None:
            details.append(f"{key}={value}")
    if response:
        details.append("response_keys=" + ",".join(sorted(map(str, response.keys()))[:40]))
    elif payload:
        details.append("payload_keys=" + ",".join(sorted(map(str, payload.keys()))[:40]))

    effective = response.get("alice_2_effective_settings")
    if isinstance(effective, dict):
        safe_effective = []
        for key in ("mode", "preset"):
            if key in effective:
                safe_effective.append(f"{key}={effective[key]!r}")
        if safe_effective:
            details.append("effective_settings={" + "; ".join(safe_effective) + "}")

    quality = response.get("quality_storage")
    if isinstance(quality, dict):
        compact_quality = []
        if quality.get("post_win_reason") is not None:
            compact_quality.append(f"post_win_reason={quality.get('post_win_reason')!r}")
        scenarios = quality.get("scenarios_information")
        if isinstance(scenarios, dict):
            for scenario_name in ("Vins", "GeneralConversationTr", "GptFuncPrototype"):
                item = scenarios.get(scenario_name)
                if isinstance(item, dict) and item.get("reason") is not None:
                    compact_quality.append(f"{scenario_name}.reason={item.get('reason')!r}")
        if compact_quality:
            details.append("routing={" + "; ".join(compact_quality) + "}")
    else:
        status_fields = _find_status_fields(payload)
        if status_fields:
            details.append("status={" + "; ".join(status_fields) + "}")

    updates = response.get("chat_dialog_update")
    if isinstance(updates, list):
        update_names: list[str] = []
        for item in updates[:20]:
            if isinstance(item, dict):
                update_names.extend(str(k) for k in item.keys())
        if update_names:
            details.append("chat_updates=" + ",".join(update_names[:30]))

    fallback_text = extract_vins_response_text(frame)
    if fallback_text is not None:
        details.append(f"response_text_len={len(fallback_text)}")
        details.append(f"response_text_source=VinsResponse")

    return " ".join(details)


def _frame_summary(frame: JSON) -> str:
    namespace, name, _ = message_identity(frame)
    label = f"{namespace or '?'}/{name or '?'}"
    if namespace == "Vins" and name == "DeferredAliceResponse":
        response = directive_json_response(frame)
        request_id = response.get("request_id")
        partial = response.get("response_partial_num")
        is_last = response.get("is_last")
        details = []
        if request_id is not None:
            details.append(f"request_id={request_id}")
        if partial is not None:
            details.append(f"partial={partial}")
        if is_last is not None:
            details.append(f"is_last={is_last}")
        if details:
            label += " " + " ".join(details)
    elif namespace == "Vins" and name == "VinsResponse":
        details = _vins_response_summary(frame)
        if details:
            label += " " + details
    elif namespace == "Vins" and name == "TextInput":
        payload = envelope_payload(frame)
        request_header = payload.get("header")
        request_header = request_header if isinstance(request_header, dict) else {}
        settings = payload.get("alice_2_settings")
        settings = settings if isinstance(settings, dict) else {}
        details = []
        for key in ("request_id", "dialog_id"):
            if request_header.get(key) is not None:
                details.append(f"{key}={request_header[key]}")
        prev_req_id = request_header.get("prev_req_id")
        details.append(f"prev_req_id={prev_req_id if prev_req_id is not None else '<none>'}")
        if settings.get("mode") is not None:
            details.append(f"mode={settings['mode']!r}")
        if settings.get("preset") is not None:
            details.append(f"preset={settings['preset']!r}")
        if details:
            label += " " + " ".join(details)
    return label


class WebSocketLike(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


Connector = Callable[[AliceConfig], Awaitable[WebSocketLike]]


class AliceProtocolError(ProviderError):
    pass


class AliceTimeoutError(ProviderError):
    pass


class AliceIncompleteResponseError(ProviderError):
    pass


async def _default_connector(config: AliceConfig) -> WebSocketLike:
    try:
        import websockets
    except Exception:
        try:
            from full_cycle_app._vendor import websockets
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(
                "Alice websocket runtime недоступен: внешний package и bundled fallback не загрузились."
            ) from exc

    headers = dict(config.websocket_headers)
    headers.setdefault("Accept-Language", config.accept_language)
    if config.cookie_header:
        headers["Cookie"] = config.cookie_header

    LOGGER.debug("CONNECT endpoint=%s origin=%s", config.endpoint, config.origin)
    ws = await websockets.connect(
        config.endpoint,
        origin=config.origin,
        user_agent_header=config.user_agent,
        additional_headers=headers or None,
        open_timeout=config.connect_timeout_s,
        close_timeout=config.close_timeout_s,
        ping_interval=None,
        max_size=None,
    )
    LOGGER.debug("CONNECTED")
    return ws



class _ReaderFailure:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


class AliceSession:
    """Persistent websocket session for one or more sequential dialog turns.

    A background reader owns ``recv()`` for the lifetime of the socket.  This
    lets the client answer application-level ``System/Ping`` frames while idle,
    instead of discovering them only when the next user request starts.

    Requests are still serialized by ``DialogState.lock`` in ``AliceClient``;
    this class deliberately doesn't multiplex two active generations over one
    websocket yet.
    """

    def __init__(
        self,
        config: AliceConfig | None = None,
        *,
        connector: Connector | None = None,
    ) -> None:
        self.config = config or AliceConfig()
        self.builder = ProtocolBuilder(self.config)
        self._connector = connector or _default_connector
        self.ws: WebSocketLike | None = None
        self.session_id: str | None = None
        self.request_sent: bool = False

        self._incoming: asyncio.Queue[JSON | _ReaderFailure] = asyncio.Queue()
        self._reader_task: asyncio.Task[None] | None = None
        self._reader_error: BaseException | None = None
        self._send_lock = asyncio.Lock()
        self._bootstrap_lock = asyncio.Lock()
        # One AliceSession may be shared by multiple dialogs.  The operation
        # lock keeps bootstrap/subscription/request consumption single-flight
        # on this socket while still allowing the HTTP layer to queue work.
        self._operation_lock = asyncio.Lock()
        self._synchronized = False
        self._desired_dialogs: set[str] = set()
        self._subscribed_dialogs: set[str] = set()
        self._full_content_dialog_id: str | None = None
        # Lifetime successful physical connects for this pool slot. Unlike
        # subscription state this survives close()/reconnect and lets runtime
        # metrics distinguish a first connect from recovery reconnects.
        self.connect_count: int = 0

    @property
    def operation_lock(self) -> asyncio.Lock:
        return self._operation_lock

    @property
    def is_open(self) -> bool:
        task = self._reader_task
        return (
            self.ws is not None
            and self._reader_error is None
            and task is not None
            and not task.done()
        )

    async def __aenter__(self) -> "AliceSession":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def connect(self) -> None:
        if self.is_open:
            return
        if self.ws is not None or self._reader_task is not None:
            await self.close()

        self._incoming = asyncio.Queue()
        self._reader_error = None
        self._synchronized = False
        self._subscribed_dialogs.clear()
        self._full_content_dialog_id = None
        self.session_id = None
        self.request_sent = False

        self.ws = await self._connector(self.config)
        self.connect_count += 1
        self._reader_task = asyncio.create_task(
            self._reader_loop(),
            name="alice-provider-ws-reader",
        )

    async def close(self) -> None:
        task = self._reader_task
        self._reader_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                # The reader error is surfaced to an active request through the
                # queue; close itself should remain idempotent/best-effort.
                pass

        ws = self.ws
        self.ws = None
        if ws is not None:
            try:
                await ws.close()
            finally:
                LOGGER.debug("CLOSED")

        self._reader_error = None
        self._synchronized = False
        self._subscribed_dialogs.clear()
        self._full_content_dialog_id = None
        self.session_id = None
        self.request_sent = False

    def forget_dialog(self, dialog_id: str) -> None:
        """Forget a local dialog assignment without tearing down the socket.

        The next subscription snapshot sent on this session excludes the
        forgotten dialog.  If the session becomes unused AliceClient may close
        it immediately.
        """

        self._desired_dialogs.discard(dialog_id)
        self._subscribed_dialogs.discard(dialog_id)
        if self._full_content_dialog_id == dialog_id:
            self._full_content_dialog_id = None

    async def _send(self, payload: JSON) -> None:
        if self.ws is None:
            raise RuntimeError("session is not connected")
        async with self._send_lock:
            LOGGER.debug("SEND %s", _frame_summary(payload))
            await self.ws.send(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    @staticmethod
    def _decode_json(raw: str | bytes) -> JSON:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AliceProtocolError(f"Non-JSON websocket frame: {raw[:200]!r}") from exc
        if not isinstance(value, dict):
            raise AliceProtocolError("Expected JSON object websocket frame")
        return value

    async def _reader_loop(self) -> None:
        assert self.ws is not None
        ws = self.ws
        try:
            while True:
                raw = await ws.recv()
                frame = self._decode_json(raw)
                LOGGER.debug("RECV %s", _frame_summary(frame))
                namespace, name, _ = message_identity(frame)
                if namespace == "System" and name == "Ping":
                    await self._send(self.builder.pong(frame))
                    continue
                await self._incoming.put(frame)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._reader_error = exc
            await self._incoming.put(_ReaderFailure(exc))

    async def _recv_json(self) -> JSON:
        item = await self._incoming.get()
        if isinstance(item, _ReaderFailure):
            raise item.exc
        return item

    async def _handle_system_frame(self, frame: JSON) -> bool:
        namespace, name, header = message_identity(frame)
        if namespace != "System":
            return False
        # Ping is consumed by the background reader, but keeping this branch
        # makes direct unit injection/backward compatibility harmless.
        if name == "Ping":
            await self._send(self.builder.pong(frame))
            return True
        if name == "SynchronizeStateResponse":
            payload = envelope_payload(frame)
            self.session_id = payload.get("SessionId") or payload.get("sessionId") or payload.get("session_id")
            self._synchronized = True
            return False
        if name in {"GoAway", "Error", "ProtocolError"}:
            raise AliceProtocolError(f"Server returned {name}: {frame}")
        if header.get("name") == "GoAway":
            raise AliceProtocolError(f"Server returned GoAway: {frame}")
        return False

    @staticmethod
    def _subscription_mentions(frame: JSON, dialog_id: str) -> bool:
        payload = envelope_payload(frame)
        subscriptions = payload.get("subscriptions")
        if not isinstance(subscriptions, list):
            # Older test fixtures don't include ids.  With only one outstanding
            # subscription request any ServerSubscriptionState is sufficient.
            return True
        ids = {
            str(item.get("id"))
            for item in subscriptions
            if isinstance(item, dict) and item.get("id") is not None
        }
        return not ids or dialog_id in ids

    async def bootstrap(self, dialog_id: str, *, expected_prev_req_id: str | None = None) -> None:
        if not self.is_open:
            raise ConnectionError("Alice websocket is not open")

        self._desired_dialogs.add(dialog_id)
        if (
            self._synchronized
            and dialog_id in self._subscribed_dialogs
            and self._full_content_dialog_id == dialog_id
        ):
            LOGGER.debug("BOOTSTRAP reuse dialog_id=%s session_id=%s", dialog_id, self.session_id)
            return

        async with self._bootstrap_lock:
            self._desired_dialogs.add(dialog_id)
            if (
                self._synchronized
                and dialog_id in self._subscribed_dialogs
                and self._full_content_dialog_id == dialog_id
            ):
                LOGGER.debug("BOOTSTRAP reuse dialog_id=%s session_id=%s", dialog_id, self.session_id)
                return

            LOGGER.debug(
                "BOOTSTRAP start dialog_id=%s subscriptions=%s",
                dialog_id,
                len(self._desired_dialogs),
            )
            need_sync = not self._synchronized
            # The browser refreshes the full subscription snapshot whenever the
            # foreground dialog changes: current chat=full_content, others=ping.
            need_subscription = (
                dialog_id not in self._subscribed_dialogs
                or self._full_content_dialog_id != dialog_id
            )
            # When an existing dialog becomes foreground on this socket, the
            # web client waits for subscription-driven DialogHistoryMessage
            # replay before sending the next TextInput.  The latest history
            # message is keyed by the previous request id.  Sending the next
            # turn immediately after ServerSubscriptionState races server-side
            # history restoration and can yield an empty terminal response.
            history_required = bool(expected_prev_req_id) and need_subscription
            if need_sync:
                await self._send(self.builder.synchronize_state())
            if need_subscription:
                await self._send(
                    self.builder.client_subscription_state(
                        sorted(self._desired_dialogs),
                        full_content_dialog_id=dialog_id,
                    )
                )

            saw_sync = self._synchronized
            saw_subscription = (
                dialog_id in self._subscribed_dialogs
                and self._full_content_dialog_id == dialog_id
            )
            saw_history = not history_required
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.config.bootstrap_timeout_s

            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise AliceTimeoutError(
                        f"Bootstrap timed out (sync={saw_sync}, subscription={saw_subscription}, history={saw_history})"
                    )
                try:
                    frame = await asyncio.wait_for(self._recv_json(), timeout=remaining)
                except TimeoutError as exc:
                    raise AliceTimeoutError(
                        f"Bootstrap timed out (sync={saw_sync}, subscription={saw_subscription}, history={saw_history})"
                    ) from exc

                namespace, name, _ = message_identity(frame)
                if namespace == "System" and name == "SynchronizeStateResponse":
                    await self._handle_system_frame(frame)
                    saw_sync = True
                elif namespace == "System" and name == "ServerSubscriptionState":
                    payload = envelope_payload(frame)
                    subscriptions = payload.get("subscriptions")
                    if isinstance(subscriptions, list):
                        ids = {
                            str(item.get("id"))
                            for item in subscriptions
                            if isinstance(item, dict) and item.get("id") is not None
                        }
                        self._subscribed_dialogs.update(ids)
                    if self._subscription_mentions(frame, dialog_id):
                        saw_subscription = True
                        self._subscribed_dialogs.add(dialog_id)
                        self._full_content_dialog_id = dialog_id
                elif namespace == "System" and name == "DialogHistoryMessage":
                    payload = envelope_payload(frame)
                    history_dialog_id = payload.get("dialog_id") or payload.get("dialogId")
                    history_request_id = payload.get("request_id") or payload.get("requestId")
                    if (
                        history_required
                        and str(history_dialog_id) == dialog_id
                        and str(history_request_id) == str(expected_prev_req_id)
                    ):
                        saw_history = True
                        LOGGER.debug(
                            "BOOTSTRAP history restored dialog_id=%s request_id=%s",
                            dialog_id,
                            expected_prev_req_id,
                        )
                    else:
                        LOGGER.debug(
                            "BOOTSTRAP history discard dialog_id=%s request_id=%s expected_dialog_id=%s expected_request_id=%s",
                            history_dialog_id,
                            history_request_id,
                            dialog_id,
                            expected_prev_req_id,
                        )
                elif namespace == "System" and name in {"GoAway", "Error", "ProtocolError"}:
                    await self._handle_system_frame(frame)
                else:
                    # No TextInput has been sent in this operation yet, so
                    # history/replay frames are safe to discard.
                    LOGGER.debug("BOOTSTRAP discard %s", _frame_summary(frame))

                if (
                    saw_sync
                    and (saw_subscription or not self.config.require_subscription_ack)
                    and saw_history
                ):
                    if saw_subscription:
                        self._subscribed_dialogs.add(dialog_id)
                        self._full_content_dialog_id = dialog_id
                    LOGGER.debug(
                        "BOOTSTRAP complete session_id=%s subscription_ack=%s history_ready=%s subscriptions=%s",
                        self.session_id,
                        saw_subscription,
                        saw_history,
                        len(self._desired_dialogs),
                    )
                    return

    def mark_request_complete(self) -> None:
        self.request_sent = False

    async def stream_request(
        self,
        text: str,
        *,
        dialog_id: str,
        request_id: str,
        prev_req_id: str | None,
        mode: str = "Pro",
        preset: str = "",
    ) -> AsyncIterator[JSON]:
        if not self.is_open:
            raise ConnectionError("Alice websocket is not open")

        await self.bootstrap(dialog_id, expected_prev_req_id=prev_req_id)
        self.request_sent = False
        # Once a TextInput send begins, delivery is ambiguous if the socket
        # raises. Never replay automatically from this point onward.
        self.request_sent = True
        await self._send(
            self.builder.text_input(
                text,
                dialog_id=dialog_id,
                request_id=request_id,
                prev_req_id=prev_req_id,
                mode=mode,
                preset=preset,
            )
        )
        LOGGER.debug("REQUEST waiting request_id=%s hard_timeout_s=%s", request_id, self.config.hard_timeout_s)

        saw_input_ack = False
        try:
            async with asyncio.timeout(self.config.hard_timeout_s):
                while True:
                    frame = await self._recv_json()
                    namespace, name, _ = message_identity(frame)
                    if namespace == "System" and name in {"GoAway", "Error", "ProtocolError"}:
                        await self._handle_system_frame(frame)
                    if namespace == "System" and name == "InputStartAck":
                        saw_input_ack = True
                        yield frame
                        continue
                    if namespace == "System" and name == "DialogHistoryMessage":
                        LOGGER.debug("REQUEST replay discard System/DialogHistoryMessage")
                        continue
                    if namespace == "Vins" and name == "DeferredAliceResponse":
                        response = directive_json_response(frame)
                        frame_request_id = response.get("request_id") or response.get("requestId")
                        # Modern generated-response captures always bind deferred
                        # frames to the TextInput request id.  Shared dialog
                        # subscriptions can replay terminal/control deferred
                        # frames around a foreground-dialog switch; accepting an
                        # unbound frame here would terminate the new request with
                        # an empty answer.  Nothing before InputStartAck can
                        # belong to the just-sent TextInput, and after the ACK we
                        # require the exact current request id.
                        if not saw_input_ack:
                            LOGGER.debug(
                                "REQUEST replay discard pre-ack Vins/DeferredAliceResponse request_id=%s",
                                frame_request_id,
                            )
                            continue
                        if frame_request_id != request_id:
                            LOGGER.debug(
                                "REQUEST replay discard Vins/DeferredAliceResponse request_id=%s expected=%s",
                                frame_request_id,
                                request_id,
                            )
                            continue
                    if namespace == "Vins" and name == "VinsResponse" and not saw_input_ack:
                        # Reconnect replay can arrive after ServerSubscriptionState
                        # and after the new TextInput was sent.  On the live web
                        # protocol the fresh VinsResponse follows InputStartAck;
                        # an earlier one belongs to restored history.
                        LOGGER.debug("REQUEST replay discard pre-ack Vins/VinsResponse")
                        continue
                    yield frame
        except TimeoutError as exc:
            raise AliceTimeoutError(
                f"Alice response exceeded hard timeout of {self.config.hard_timeout_s}s"
            ) from exc
