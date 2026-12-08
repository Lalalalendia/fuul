from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Any

from .conversations import (
    ConversationCapacityError,
    ConversationConflictError,
    ConversationNotFoundError,
    ConversationRecord,
    ConversationStore,
)
from .models import ChatMessage
from .providers import ChatProvider
from .runtime import RuntimeConfig


def _to_messages(raw: list[dict[str, Any]]) -> list[ChatMessage]:
    out: list[ChatMessage] = []
    for item in raw:
        role = item.get("role", "user")
        content = item.get("content", "")
        if role not in {"system", "user", "assistant", "tool"}:
            role = "user"
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        name = item.get("name")
        out.append(ChatMessage(role=role, content=content, name=name if isinstance(name, str) else None))
    return out


def _sse(data: dict[str, Any]) -> str:
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


def _requested_conversation_id(body: dict[str, Any]) -> str | None:
    direct = body.get("conversation_id")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    metadata = body.get("metadata")
    if isinstance(metadata, dict):
        nested = metadata.get("alice_conversation_id")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return None


def create_app(
    provider: ChatProvider,
    *,
    model_id: str = "alice",
    runtime_config: RuntimeConfig | None = None,
):
    """Create an OpenAI-compatible FastAPI facade for a ChatProvider.

    Standard requests remain stateless. Stateful transport is an opt-in
    extension using ``stateful=true`` on the first request and then the returned
    ``conversation_id`` on subsequent calls.
    """

    try:
        from fastapi import FastAPI, HTTPException
        from fastapi.responses import JSONResponse, StreamingResponse
    except Exception as exc:  # pragma: no cover - dependency-dependent
        raise RuntimeError("Install server extras: `pip install -e '.[server]'`.") from exc

    runtime_config = runtime_config or RuntimeConfig.from_env()
    conversations = ConversationStore(provider, runtime=runtime_config)

    @asynccontextmanager
    async def lifespan(_app):
        await conversations.start()
        try:
            yield
        finally:
            await conversations.aclose()

    class Utf8JSONResponse(JSONResponse):
        media_type = "application/json; charset=utf-8"

        def render(self, content: Any) -> bytes:
            return json.dumps(
                content,
                ensure_ascii=True,
                allow_nan=False,
                indent=None,
                separators=(",", ":"),
            ).encode("utf-8")

    app = FastAPI(
        title="Alice Provider",
        version="0.7.1",
        lifespan=lifespan,
        default_response_class=Utf8JSONResponse,
    )
    app.state.alice_conversations = conversations
    app.state.alice_runtime_config = runtime_config

    @app.middleware("http")
    async def legacy_windows_powershell_utf8_guard(request, call_next):
        user_agent = request.headers.get("user-agent", "").lower()
        content_type = request.headers.get("content-type", "").lower()
        if (
            request.method in {"POST", "PUT", "PATCH"}
            and "windowspowershell/5.1" in user_agent
            and content_type.startswith("application/json")
            and "charset=" not in content_type
        ):
            return Utf8JSONResponse(
                {
                    "detail": (
                        "Windows PowerShell 5.1 can corrupt non-ASCII JSON request bodies "
                        "unless Content-Type includes charset=utf-8; use "
                        "application/json; charset=utf-8"
                    )
                },
                status_code=415,
            )
        return await call_next(request)

    async def capacity_http_error(exc: ConversationCapacityError) -> None:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    @app.get("/health")
    async def health() -> dict[str, Any]:
        metrics = await conversations.metrics()
        return {
            "status": "ok",
            "active_conversations": metrics["active_conversations"],
            "busy_conversations": metrics["busy_conversations"],
            "max_conversations": metrics["max_conversations"],
            "upstream_session_limit": metrics.get("upstream_session_limit", metrics.get("upstream_sessions")),
            "upstream_open_sessions": metrics.get("upstream_open_sessions"),
            "upstream_busy_sessions": metrics.get("upstream_busy_sessions"),
        }

    @app.get("/metrics")
    async def metrics() -> dict[str, Any]:
        return await conversations.metrics()

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [{"id": model_id, "object": "model", "created": 0, "owned_by": "local"}],
        }

    @app.get("/v1/models/{requested_model}")
    async def retrieve_model(requested_model: str) -> dict[str, Any]:
        if requested_model != model_id:
            raise HTTPException(status_code=404, detail=f"model {requested_model!r} not found")
        return {"id": model_id, "object": "model", "created": 0, "owned_by": "local"}

    @app.post("/v1/conversations")
    async def create_conversation() -> dict[str, Any]:
        try:
            record = await conversations.create()
        except ConversationCapacityError as exc:
            await capacity_http_error(exc)
            raise AssertionError("unreachable")
        return {
            "id": record.conversation_id,
            "object": "conversation",
            "created_at": record.created_at,
        }

    @app.get("/v1/conversations/{conversation_id}")
    async def retrieve_conversation(conversation_id: str) -> dict[str, Any]:
        try:
            record = await conversations.get(conversation_id, touch=False)
        except ConversationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "id": record.conversation_id,
            "object": "conversation",
            "created_at": record.created_at,
            "message_count": len(record.transcript),
            "busy": record.busy,
        }

    @app.delete("/v1/conversations/{conversation_id}")
    async def delete_conversation(conversation_id: str) -> dict[str, Any]:
        deleted = await conversations.delete(conversation_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"conversation {conversation_id!r} not found")
        return {"id": conversation_id, "object": "conversation.deleted", "deleted": True}

    async def resolve_conversation(body: dict[str, Any]) -> ConversationRecord | None:
        conversation_id = _requested_conversation_id(body)
        stateful = body.get("stateful") is True
        if conversation_id is not None:
            try:
                return await conversations.acquire(conversation_id)
            except ConversationNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        if stateful:
            try:
                created = await conversations.create()
                return await conversations.acquire(created.conversation_id)
            except ConversationCapacityError as exc:
                await capacity_http_error(exc)
        return None

    @app.post("/v1/chat/completions")
    async def chat_completions(body: dict[str, Any]):
        if body.get("n", 1) != 1:
            raise HTTPException(status_code=400, detail="only n=1 is supported")
        messages_raw = body.get("messages")
        if not isinstance(messages_raw, list):
            raise HTTPException(status_code=400, detail="messages must be a list")
        messages = _to_messages(messages_raw)
        response_model = body.get("model") or model_id
        if response_model != model_id:
            raise HTTPException(status_code=404, detail=f"model {response_model!r} not found")
        stream = bool(body.get("stream", False))
        stream_options = body.get("stream_options")
        include_usage = bool(
            stream
            and isinstance(stream_options, dict)
            and stream_options.get("include_usage") is True
        )
        completion_id = f"chatcmpl-alice-{int(time.time() * 1000)}"
        created = int(time.time())
        record = await resolve_conversation(body)
        conversation_id = record.conversation_id if record is not None else None

        if not stream:
            try:
                if record is None:
                    try:
                        answer = await provider.ask(messages)
                    except Exception as exc:
                        raise HTTPException(status_code=502, detail=str(exc)) from exc
                else:
                    async with record.lock:
                        try:
                            wire_messages, candidate = record.prepare_turn(messages)
                        except ConversationConflictError as exc:
                            raise HTTPException(status_code=409, detail=str(exc)) from exc
                        try:
                            answer = await provider.ask(wire_messages, dialog=record.dialog)
                        except Exception as exc:
                            await conversations.invalidate(record.conversation_id)
                            raise HTTPException(
                                status_code=502,
                                detail=(
                                    f"{exc}; stateful conversation was retired because its "
                                    "server state is ambiguous"
                                ),
                            ) from exc
                        record.commit_answer(candidate, answer.content)

                metadata = dict(answer.metadata)
                if conversation_id:
                    metadata["alice_conversation_id"] = conversation_id
                payload = {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": response_model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer.content},
                            "finish_reason": answer.finish_reason,
                        }
                    ],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    "metadata": metadata,
                }
                if conversation_id:
                    payload["conversation_id"] = conversation_id
                headers = {"X-Alice-Conversation-Id": conversation_id} if conversation_id else None
                return Utf8JSONResponse(payload, headers=headers)
            finally:
                if record is not None:
                    await conversations.release(record)

        if record is not None:
            await record.lock.acquire()
            try:
                wire_messages, candidate = record.prepare_turn(messages)
            except ConversationConflictError as exc:
                record.lock.release()
                await conversations.release(record)
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        else:
            wire_messages = messages
            candidate = []

        async def event_stream():
            parts: list[str] = []
            committed = False
            try:
                first = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": response_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                }
                if conversation_id:
                    first["conversation_id"] = conversation_id
                yield _sse(first)
                async for chunk in provider.stream(wire_messages, dialog=record.dialog if record else None):
                    if chunk.delta:
                        parts.append(chunk.delta)
                        content_payload = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": response_model,
                            "choices": [
                                {"index": 0, "delta": {"content": chunk.delta}, "finish_reason": None}
                            ],
                        }
                        if conversation_id:
                            content_payload["conversation_id"] = conversation_id
                        yield _sse(content_payload)
                    if chunk.done:
                        metadata = dict(chunk.metadata)
                        authoritative_text = metadata.pop("_alice_final_text", None)
                        if not isinstance(authoritative_text, str):
                            authoritative_text = "".join(parts)
                        if record is not None:
                            record.commit_answer(candidate, authoritative_text)
                            committed = True
                        if conversation_id:
                            metadata["alice_conversation_id"] = conversation_id
                        final_payload = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": response_model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": chunk.finish_reason or "stop",
                                }
                            ],
                            "metadata": metadata,
                        }
                        if conversation_id:
                            final_payload["conversation_id"] = conversation_id
                        yield _sse(final_payload)
                        if include_usage:
                            usage_payload = {
                                "id": completion_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": response_model,
                                "choices": [],
                                "usage": {
                                    "prompt_tokens": 0,
                                    "completion_tokens": 0,
                                    "total_tokens": 0,
                                },
                            }
                            if conversation_id:
                                usage_payload["conversation_id"] = conversation_id
                            yield _sse(usage_payload)
                        yield "data: [DONE]\n\n"
                        return
            except BaseException as exc:
                if record is not None and not committed:
                    await conversations.invalidate(record.conversation_id)
                if isinstance(exc, (GeneratorExit, KeyboardInterrupt, SystemExit)):
                    raise
                if type(exc).__name__ == "CancelledError":
                    raise
                yield _sse({"error": {"message": str(exc), "type": "alice_provider_error"}})
                yield "data: [DONE]\n\n"
            finally:
                if record is not None:
                    if record.lock.locked():
                        record.lock.release()
                    await conversations.release(record)

        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        if conversation_id:
            headers["X-Alice-Conversation-Id"] = conversation_id
        return StreamingResponse(event_stream(), media_type="text/event-stream", headers=headers)

    return app
