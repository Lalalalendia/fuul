from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .models import ChatMessage
from .runtime import RuntimeConfig


LOGGER = logging.getLogger(__name__)


class ConversationError(RuntimeError):
    pass


class ConversationNotFoundError(ConversationError):
    pass


class ConversationConflictError(ConversationError):
    pass


class ConversationCapacityError(ConversationError):
    pass


@dataclass
class ConversationRecord:
    conversation_id: str
    dialog: Any
    created_at: int = field(default_factory=lambda: int(time.time()))
    updated_at: float = field(default_factory=time.monotonic)
    transcript: list[ChatMessage] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    leases: int = field(default=0, repr=False, compare=False)

    def touch(self, now: float | None = None) -> None:
        self.updated_at = time.monotonic() if now is None else now

    @property
    def busy(self) -> bool:
        return self.leases > 0 or self.lock.locked()

    def prepare_turn(self, messages: list[ChatMessage]) -> tuple[list[ChatMessage], list[ChatMessage]]:
        """Return (wire_turn, candidate_transcript) for one HTTP request."""

        if not messages:
            raise ConversationConflictError("conversation request contains no messages")

        if not self.transcript:
            return list(messages), list(messages)

        known = self.transcript
        if len(messages) >= len(known) and messages[: len(known)] == known:
            suffix = list(messages[len(known) :])
            if not suffix:
                raise ConversationConflictError("conversation request contains no new turn")
            return suffix, list(messages)

        if len(messages) == 1 and messages[0].role == "user":
            return list(messages), [*known, messages[0]]

        raise ConversationConflictError(
            "messages diverge from the stored conversation transcript; "
            "send the full prior transcript plus a new turn, or send only one new user message"
        )

    def commit_answer(self, candidate_transcript: list[ChatMessage], answer_text: str) -> None:
        self.transcript = [
            *candidate_transcript,
            ChatMessage(role="assistant", content=answer_text),
        ]
        self.touch()


class ConversationStore:
    """Bounded server-side registry for persistent Alice dialogs.

    A record is protected by two independent mechanisms:
    * ``record.lock`` serializes turns inside one Alice dialog;
    * ``leases`` pins a record while an HTTP request is resolving/streaming so
      TTL/LRU cleanup cannot retire it between lookup and lock acquisition.
    """

    def __init__(
        self,
        provider: Any,
        *,
        prefix: str = "conv-alice",
        runtime: RuntimeConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.prefix = prefix
        self.runtime = runtime or RuntimeConfig()
        self._clock = clock
        self._records: dict[str, ConversationRecord] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: asyncio.Task[None] | None = None
        self._closed = False
        self._metrics: dict[str, int] = {
            "created_total": 0,
            "deleted_total": 0,
            "expired_total": 0,
            "evicted_total": 0,
            "invalidated_total": 0,
            "capacity_rejected_total": 0,
            "cleanup_runs_total": 0,
            "close_errors_total": 0,
        }
        self._peak_active = 0

    async def start(self) -> None:
        async with self._lock:
            if self._closed or self._cleanup_task is not None:
                return
            self._cleanup_task = asyncio.create_task(
                self._cleanup_loop(), name="alice-conversation-cleanup"
            )

    async def _close_record(self, record: ConversationRecord) -> None:
        close_dialog = getattr(self.provider, "close_dialog", None)
        if record.dialog is not None and callable(close_dialog):
            try:
                await close_dialog(record.dialog)
            except Exception:
                self._metrics["close_errors_total"] += 1
                LOGGER.exception("CONVERSATION close failed id=%s", record.conversation_id)

    async def _pop_lru_idle_locked(self) -> ConversationRecord | None:
        candidates = [record for record in self._records.values() if not record.busy]
        if not candidates:
            return None
        victim = min(candidates, key=lambda record: record.updated_at)
        self._records.pop(victim.conversation_id, None)
        return victim

    async def create(self) -> ConversationRecord:
        victim: ConversationRecord | None = None
        async with self._lock:
            if self._closed:
                raise ConversationError("conversation store is closed")
            if len(self._records) >= self.runtime.max_conversations:
                victim = await self._pop_lru_idle_locked()
                if victim is None:
                    self._metrics["capacity_rejected_total"] += 1
                    raise ConversationCapacityError(
                        f"conversation capacity reached ({self.runtime.max_conversations}); "
                        "all live conversations are busy"
                    )
                self._metrics["evicted_total"] += 1
                self._metrics["deleted_total"] += 1

            conversation_id = f"{self.prefix}-{uuid.uuid4()}"
            new_dialog = getattr(self.provider, "new_dialog", None)
            dialog = new_dialog() if callable(new_dialog) else None
            record = ConversationRecord(
                conversation_id=conversation_id,
                dialog=dialog,
                updated_at=self._clock(),
            )
            self._records[conversation_id] = record
            self._metrics["created_total"] += 1
            self._peak_active = max(self._peak_active, len(self._records))

        if victim is not None:
            await self._close_record(victim)
        return record

    async def get(self, conversation_id: str, *, touch: bool = True) -> ConversationRecord:
        async with self._lock:
            record = self._records.get(conversation_id)
            if record is None:
                raise ConversationNotFoundError(f"conversation {conversation_id!r} not found")
            if touch:
                record.touch(self._clock())
            return record

    async def acquire(self, conversation_id: str) -> ConversationRecord:
        """Pin a record until ``release`` is called."""

        async with self._lock:
            record = self._records.get(conversation_id)
            if record is None:
                raise ConversationNotFoundError(f"conversation {conversation_id!r} not found")
            record.leases += 1
            record.touch(self._clock())
            return record

    async def release(self, record: ConversationRecord) -> None:
        async with self._lock:
            current = self._records.get(record.conversation_id)
            if current is record:
                record.leases = max(0, record.leases - 1)
                record.touch(self._clock())

    async def delete(self, conversation_id: str) -> bool:
        async with self._lock:
            record = self._records.pop(conversation_id, None)
            if record is not None:
                self._metrics["deleted_total"] += 1
        if record is None:
            return False
        await self._close_record(record)
        return True

    async def invalidate(self, conversation_id: str) -> None:
        async with self._lock:
            record = self._records.pop(conversation_id, None)
            if record is not None:
                self._metrics["invalidated_total"] += 1
                self._metrics["deleted_total"] += 1
        if record is not None:
            await self._close_record(record)

    async def cleanup_expired(self) -> int:
        now = self._clock()
        expired: list[ConversationRecord] = []
        async with self._lock:
            self._metrics["cleanup_runs_total"] += 1
            for conversation_id, record in list(self._records.items()):
                if record.busy:
                    continue
                if now - record.updated_at >= self.runtime.conversation_ttl_s:
                    self._records.pop(conversation_id, None)
                    expired.append(record)
            if expired:
                self._metrics["expired_total"] += len(expired)
                self._metrics["deleted_total"] += len(expired)
        for record in expired:
            await self._close_record(record)
        return len(expired)

    async def _cleanup_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.runtime.cleanup_interval_s)
                try:
                    await self.cleanup_expired()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("CONVERSATION cleanup iteration failed")
        except asyncio.CancelledError:
            raise

    async def metrics(self) -> dict[str, Any]:
        async with self._lock:
            active = len(self._records)
            busy = sum(1 for record in self._records.values() if record.busy)
            counters = dict(self._metrics)
            peak = self._peak_active
        metrics = {
            "active_conversations": active,
            "busy_conversations": busy,
            "idle_conversations": active - busy,
            "peak_active_conversations": peak,
            "max_conversations": self.runtime.max_conversations,
            "conversation_ttl_s": self.runtime.conversation_ttl_s,
            "cleanup_interval_s": self.runtime.cleanup_interval_s,
            "upstream_sessions": self.runtime.upstream_sessions,
            **counters,
        }
        provider_metrics = getattr(self.provider, "runtime_metrics", None)
        if callable(provider_metrics):
            try:
                extra = await provider_metrics()
                if isinstance(extra, dict):
                    metrics.update(extra)
            except Exception:
                LOGGER.exception("PROVIDER runtime metrics failed")
        return metrics

    async def aclose(self) -> None:
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            cleanup_task = self._cleanup_task
            self._cleanup_task = None
            records = list(self._records.values())
            self._records.clear()
            if records:
                self._metrics["deleted_total"] += len(records)
        if cleanup_task is not None:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass
        for record in records:
            await self._close_record(record)
        close_provider = getattr(self.provider, "aclose", None)
        if callable(close_provider):
            try:
                await close_provider()
            except Exception:
                LOGGER.exception("PROVIDER close failed during shutdown")
