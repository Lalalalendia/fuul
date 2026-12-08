from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence

from .models import ChatAnswer, ChatChunk, ChatMessage


class ChatProvider(ABC):
    """Application-level provider interface.

    Implementations should use allowed/public backends. This base class does not
    contain a direct uniproxy client and does not handle browser auth state.
    """

    @abstractmethod
    async def stream(
        self,
        messages: Sequence[ChatMessage],
        **options: object,
    ) -> AsyncIterator[ChatChunk]:
        raise NotImplementedError

    async def ask(
        self,
        messages: str | Sequence[ChatMessage],
        **options: object,
    ) -> ChatAnswer:
        if isinstance(messages, str):
            normalized = [ChatMessage(role="user", content=messages)]
        else:
            normalized = list(messages)

        parts: list[str] = []
        finish_reason = "stop"
        last_metadata: dict[str, object] = {}
        async for chunk in self.stream(normalized, **options):
            if chunk.delta:
                parts.append(chunk.delta)
            if chunk.done:
                finish_reason = chunk.finish_reason or finish_reason
            last_metadata.update(chunk.metadata)
        return ChatAnswer("".join(parts), finish_reason=finish_reason, metadata=last_metadata)


class EchoProvider(ChatProvider):
    """Tiny test provider for local wiring and OpenAI-compatible facade tests."""

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        **options: object,
    ) -> AsyncIterator[ChatChunk]:
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        yield ChatChunk(delta=f"echo: {last_user}", done=False)
        yield ChatChunk(delta="", done=True, finish_reason="stop")


class NullLiveProvider(ChatProvider):
    """Explicit placeholder for live providers.

    This class remains useful when an application wants to wire the provider
    interface without enabling any live transport.
    """

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        **options: object,
    ) -> AsyncIterator[ChatChunk]:
        raise RuntimeError(
            "No live provider is configured for this provider instance."
        )
        yield ChatChunk(done=True)  # pragma: no cover
