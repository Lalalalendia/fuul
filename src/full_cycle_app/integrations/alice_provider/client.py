from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Sequence

from .config import AliceConfig
from .dialogs import DialogManager, DialogState
from .models import ChatAnswer, ChatChunk, ChatMessage
from .protocol import directive_json_response, envelope_payload, message_identity
from .providers import ChatProvider
from .session import (
    AliceIncompleteResponseError,
    AliceProtocolError,
    AliceSession,
    AliceTimeoutError,
    Connector,
)
from .streaming import StreamingAssembler, extract_vins_response_text

LOGGER = logging.getLogger("alice_provider.client")


class AliceClient:
    """Direct Alice transport with a bounded shared websocket pool.

    Explicit dialogs are sticky-assigned to one of ``max_sessions`` persistent
    uniproxy sockets.  A single socket can therefore serve many dialogs, which
    mirrors the browser's multi-subscription model and prevents one websocket
    per HTTP conversation.

    Each socket is intentionally single-flight for now: operations assigned to
    the same socket queue behind ``AliceSession.operation_lock``.  Different
    pool sockets may generate in parallel.  This gives a safe, measurable
    upstream concurrency knob without implementing frame multiplexing blindly.
    """

    def __init__(
        self,
        config: AliceConfig | None = None,
        *,
        connector: Connector | None = None,
        max_sessions: int = 2,
    ) -> None:
        if max_sessions <= 0:
            raise ValueError("max_sessions must be > 0")
        self.config = config or AliceConfig.from_env()
        self.dialogs = DialogManager()
        self._connector = connector
        self.max_sessions = int(max_sessions)
        self._session_pool: list[AliceSession] = []
        self._dialog_sessions: dict[str, AliceSession] = {}
        self._pool_lock = asyncio.Lock()
        self._runtime_counters: Counter[str] = Counter()

    async def __aenter__(self) -> "AliceClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        async with self._pool_lock:
            sessions = list(self._session_pool)
            self._session_pool.clear()
            self._dialog_sessions.clear()
        for session in sessions:
            await session.close()

    def new_dialog(self, dialog_id: str | None = None) -> DialogState:
        return self.dialogs.new(dialog_id)

    async def _session_for_dialog(self, dialog_id: str) -> AliceSession:
        async with self._pool_lock:
            existing = self._dialog_sessions.get(dialog_id)
            if existing is not None:
                return existing

            if len(self._session_pool) < self.max_sessions:
                session = AliceSession(self.config, connector=self._connector)
                self._session_pool.append(session)
            else:
                counts = Counter(self._dialog_sessions.values())
                # Stable least-assigned selection keeps dialog placement sticky
                # and spreads long-lived conversations across the bounded pool.
                session = min(
                    self._session_pool,
                    key=lambda candidate: (counts[candidate], self._session_pool.index(candidate)),
                )
            self._dialog_sessions[dialog_id] = session
            return session

    async def close_dialog(self, dialog: DialogState | str) -> None:
        dialog_id = dialog.dialog_id if isinstance(dialog, DialogState) else str(dialog)
        async with self._pool_lock:
            session = self._dialog_sessions.pop(dialog_id, None)
            if session is None:
                return
            still_used = any(candidate is session for candidate in self._dialog_sessions.values())
        # Serialize subscription bookkeeping with operations on this physical
        # socket. An idle dialog may be deleted while another dialog assigned
        # to the same slot is generating.
        async with session.operation_lock:
            session.forget_dialog(dialog_id)
            # When the last dialog leaves a slot, close the physical websocket
            # to release all server-side subscriptions. The pool object stays
            # available and reconnects lazily for a future assignment.
            if not still_used:
                await session.close()

    async def runtime_metrics(self) -> dict[str, int]:
        async with self._pool_lock:
            sessions = list(self._session_pool)
            assigned = len(self._dialog_sessions)
        return {
            "upstream_session_limit": self.max_sessions,
            "upstream_session_objects": len(sessions),
            "upstream_open_sessions": sum(1 for session in sessions if session.is_open),
            "upstream_assigned_dialogs": assigned,
            "upstream_busy_sessions": sum(1 for session in sessions if session.operation_lock.locked()),
            "upstream_connects_total": int(self._runtime_counters["upstream_connects_total"]),
            "upstream_reconnects_total": int(self._runtime_counters["upstream_reconnects_total"]),
            "upstream_setup_retries_total": int(self._runtime_counters["upstream_setup_retries_total"]),
            "upstream_completed_requests_total": int(self._runtime_counters["upstream_completed_requests_total"]),
            "upstream_ambiguous_failures_total": int(self._runtime_counters["upstream_ambiguous_failures_total"]),
            "upstream_stream_aborts_total": int(self._runtime_counters["upstream_stream_aborts_total"]),
        }

    @staticmethod
    def _retryable_setup_error(exc: BaseException) -> bool:
        if isinstance(exc, (AliceTimeoutError, ConnectionError, OSError, TimeoutError)):
            return True
        if isinstance(exc, AliceProtocolError) and "GoAway" in str(exc):
            return True
        return type(exc).__name__ in {
            "ConnectionClosed",
            "ConnectionClosedError",
            "ConnectionClosedOK",
        }

    @staticmethod
    def _terminal_frame(frame: dict[str, object], request_id: str) -> bool:
        namespace, name, _ = message_identity(frame)
        if namespace == "Vins" and name == "DeferredAliceResponse":
            response = directive_json_response(frame)
            frame_request_id = response.get("request_id") or response.get("requestId")
            return frame_request_id in (None, request_id) and response.get("is_last") is True
        if namespace == "Vins" and name == "VinsResponse":
            payload = envelope_payload(frame)
            response = payload.get("response")
            response = response if isinstance(response, dict) else {}
            return response.get("is_streaming") is not True and extract_vins_response_text(frame) is not None
        return False

    async def _frames_with_setup_retry(
        self,
        prompt: str,
        *,
        dialog: DialogState,
        persistent: bool,
        request_id: str,
        prev_req_id: str | None,
        mode: str,
        preset: str,
    ) -> AsyncIterator[dict[str, object]]:
        max_attempts = max(1, int(self.config.setup_retries) + 1)
        attempt = 1

        while attempt <= max_attempts:
            session = (
                await self._session_for_dialog(dialog.dialog_id)
                if persistent
                else AliceSession(self.config, connector=self._connector)
            )
            owned_ephemeral = not persistent
            retry_error: BaseException | None = None

            # The lock spans setup, every yielded response frame, and transport
            # cleanup. A queued dialog can never acquire this socket in the tiny
            # window between a failed generation and ``close()``.
            async with session.operation_lock:
                terminal_seen = False
                try:
                    connects_before = session.connect_count
                    await session.connect()
                    if session.connect_count > connects_before:
                        self._runtime_counters["upstream_connects_total"] += 1
                        if connects_before > 0:
                            self._runtime_counters["upstream_reconnects_total"] += 1
                    async for frame in session.stream_request(
                        prompt,
                        dialog_id=dialog.dialog_id,
                        request_id=request_id,
                        prev_req_id=prev_req_id,
                        mode=mode,
                        preset=preset,
                    ):
                        terminal_seen = self._terminal_frame(frame, request_id) or terminal_seen
                        yield frame
                    return
                except BaseException as exc:
                    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit, GeneratorExit)):
                        # ``ask()/stream()`` intentionally close this generator
                        # immediately after observing a terminal frame. That is
                        # not an abandoned request. Only retire the socket when
                        # cancellation happens before terminal completion.
                        if session.request_sent and not terminal_seen:
                            self._runtime_counters["upstream_ambiguous_failures_total"] += 1
                            if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
                                self._runtime_counters["upstream_stream_aborts_total"] += 1
                            await session.close()
                        raise
                    safe_to_retry = (
                        not session.request_sent
                        and attempt < max_attempts
                        and self._retryable_setup_error(exc)
                    )
                    if session.request_sent and not terminal_seen:
                        self._runtime_counters["upstream_ambiguous_failures_total"] += 1
                    await session.close()
                    if not safe_to_retry:
                        raise
                    self._runtime_counters["upstream_setup_retries_total"] += 1
                    retry_error = exc
                finally:
                    if terminal_seen:
                        session.mark_request_complete()
                        self._runtime_counters["upstream_completed_requests_total"] += 1
                    if owned_ephemeral:
                        await session.close()
                    elif not terminal_seen and session.request_sent:
                        await session.close()

            if retry_error is None:
                raise RuntimeError("setup retry state lost")
            delay = max(0.0, float(self.config.setup_retry_backoff_s)) * (2 ** (attempt - 1))
            LOGGER.warning(
                "SETUP retry attempt=%s/%s delay_s=%.2f error=%s",
                attempt + 1,
                max_attempts,
                delay,
                type(retry_error).__name__,
            )
            if delay:
                await asyncio.sleep(delay)
            attempt += 1

        raise RuntimeError("unreachable setup retry loop")

    @staticmethod
    def _empty_terminal_error(assembler: StreamingAssembler) -> AliceIncompleteResponseError:
        metadata = dict(getattr(assembler.state, "metadata", {}) or {})
        details: list[str] = []
        source = metadata.get("completion_source") or metadata.get("response_source")
        if source:
            details.append(f"source={source}")
        partial = getattr(assembler.state, "last_partial_num", None)
        if partial is not None:
            details.append(f"partial={partial}")
        keys = metadata.get("base_response_keys")
        if isinstance(keys, list) and keys:
            details.append("base_keys=" + ",".join(str(value) for value in keys[:16]))
        kinds = metadata.get("base_card_kinds")
        if isinstance(kinds, list) and kinds:
            details.append("card_kinds=" + ",".join(str(value) for value in kinds[:12]))
        if metadata.get("base_response_missing"):
            details.append("base_response=missing")
        suffix = " | " + "; ".join(details) if details else ""
        return AliceIncompleteResponseError(
            "Alice returned a terminal response without textual content" + suffix
        )

    async def stream_chunks(
        self,
        prompt: str,
        *,
        dialog: DialogState | None = None,
        mode: str = "Pro",
        preset: str = "",
    ) -> AsyncIterator[ChatChunk]:
        """Stream provider chunks while preserving the final Alice snapshot.

        DeferredAliceResponse is snapshot-based. In the normal case snapshots
        grow monotonically and each emitted delta can simply be concatenated.
        If Alice rewrites a snapshot, however, an OpenAI-style stream cannot
        retract bytes already sent. The terminal chunk therefore carries the
        authoritative final text privately in ``_alice_final_text`` so the
        stateful transcript can still commit the exact server result.
        """

        persistent = dialog is not None
        dialog = dialog or self.new_dialog()
        async with dialog.lock:
            request_id, prev_req_id = dialog.next_request_id()
            assembler = StreamingAssembler(expected_request_id=request_id)

            frames = self._frames_with_setup_retry(
                prompt,
                dialog=dialog,
                persistent=persistent,
                request_id=request_id,
                prev_req_id=prev_req_id,
                mode=mode,
                preset=preset,
            )
            try:
                async for frame in frames:
                    for chunk in assembler.observe_message(frame):
                        if chunk.done:
                            if not assembler.text.strip():
                                raise self._empty_terminal_error(assembler)
                            dialog.commit(request_id)
                            metadata = dict(chunk.metadata)
                            metadata["_alice_final_text"] = assembler.text
                            yield ChatChunk(
                                delta="",
                                done=True,
                                finish_reason=chunk.finish_reason or "stop",
                                metadata=metadata,
                            )
                            return
                        if chunk.delta:
                            yield chunk
            finally:
                await frames.aclose()

        raise AliceIncompleteResponseError(
            "Alice websocket closed before a terminal VinsResponse or DeferredAliceResponse.is_last=true"
        )

    async def stream(
        self,
        prompt: str,
        *,
        dialog: DialogState | None = None,
        mode: str = "Pro",
        preset: str = "",
    ) -> AsyncIterator[str]:
        """Backward-compatible text-delta stream."""

        async for chunk in self.stream_chunks(
            prompt, dialog=dialog, mode=mode, preset=preset
        ):
            if chunk.delta:
                yield chunk.delta

    async def ask(
        self,
        prompt: str,
        *,
        dialog: DialogState | None = None,
        mode: str = "Pro",
        preset: str = "",
    ) -> str:
        persistent = dialog is not None
        dialog = dialog or self.new_dialog()
        async with dialog.lock:
            request_id, prev_req_id = dialog.next_request_id()
            assembler = StreamingAssembler(expected_request_id=request_id)

            frames = self._frames_with_setup_retry(
                prompt,
                dialog=dialog,
                persistent=persistent,
                request_id=request_id,
                prev_req_id=prev_req_id,
                mode=mode,
                preset=preset,
            )
            try:
                async for frame in frames:
                    for chunk in assembler.observe_message(frame):
                        if chunk.done:
                            if not assembler.text.strip():
                                raise self._empty_terminal_error(assembler)
                            dialog.commit(request_id)
                            return assembler.text
            finally:
                await frames.aclose()

        raise AliceIncompleteResponseError(
            "Alice websocket closed before a terminal VinsResponse or DeferredAliceResponse.is_last=true"
        )

class AliceProvider(ChatProvider):
    """Application-facing provider used by the OpenAI-compatible facade."""

    def __init__(self, client: AliceClient | None = None) -> None:
        self.client = client or AliceClient()

    def new_dialog(self, dialog_id: str | None = None) -> DialogState:
        return self.client.new_dialog(dialog_id)

    async def close_dialog(self, dialog: DialogState | str) -> None:
        await self.client.close_dialog(dialog)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def runtime_metrics(self) -> dict[str, int]:
        return await self.client.runtime_metrics()

    @staticmethod
    def messages_to_prompt(messages: Sequence[ChatMessage]) -> str:
        if len(messages) == 1 and messages[0].role == "user":
            return messages[0].content
        parts: list[str] = []
        for msg in messages:
            parts.append(f"[{msg.role}]\n{msg.content}")
        return "\n\n".join(parts)

    async def ask(
        self,
        messages: str | Sequence[ChatMessage],
        **options: object,
    ) -> ChatAnswer:
        if isinstance(messages, str):
            normalized = [ChatMessage(role="user", content=messages)]
        else:
            normalized = list(messages)
        prompt = self.messages_to_prompt(normalized)
        mode = str(options.get("mode", "Pro"))
        preset = str(options.get("preset", ""))
        dialog = options.get("dialog")
        if not isinstance(dialog, DialogState):
            dialog = None
        text = await self.client.ask(prompt, dialog=dialog, mode=mode, preset=preset)
        return ChatAnswer(content=text, finish_reason="stop")

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        **options: object,
    ) -> AsyncIterator[ChatChunk]:
        prompt = self.messages_to_prompt(messages)
        mode = str(options.get("mode", "Pro"))
        preset = str(options.get("preset", ""))
        dialog = options.get("dialog")
        if not isinstance(dialog, DialogState):
            dialog = None
        async for chunk in self.client.stream_chunks(
            prompt, dialog=dialog, mode=mode, preset=preset
        ):
            yield chunk
