from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from .dump_parser import iter_jsonl, summarize_dump
from .models import ChatChunk, ChatMessage
from .providers import ChatProvider
from .streaming import StreamPolicy, StreamingAssembler


class ReplayDumpProvider(ChatProvider):
    """Provider that replays a redacted logger JSONL file.

    This is useful for developing your own agents, OpenAI-compatible wrappers,
    parsers, and timeout logic before wiring an allowed live backend.
    """

    def __init__(self, dump_path: str | Path, policy: StreamPolicy | None = None) -> None:
        self.dump_path = Path(dump_path)
        self.policy = policy or StreamPolicy()

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        **options: object,
    ) -> AsyncIterator[ChatChunk]:
        assembler = StreamingAssembler(self.policy)
        emitted = False
        for record in iter_jsonl(self.dump_path):
            for chunk in assembler.observe_record(record):
                emitted = True
                yield chunk
            if assembler.state.is_last and self.policy.require_is_last:
                break
            elapsed = record.get("elapsed_ms")
            if isinstance(elapsed, int) and assembler.should_stop_for_hard_timeout(elapsed):
                yield ChatChunk(
                    delta="",
                    done=True,
                    finish_reason="timeout",
                    metadata={"elapsed_ms": elapsed, "hard_timeout_ms": self.policy.hard_timeout_ms},
                )
                return

        if not emitted or not assembler.state.is_last:
            summary = summarize_dump(self.dump_path)
            yield ChatChunk(
                delta="",
                done=True,
                finish_reason="stop" if assembler.state.is_last else "incomplete_replay",
                metadata={
                    "records": summary.total_records,
                    "deferred_frames": summary.deferred_count,
                    "final_deferred_frames": summary.final_deferred_count,
                    "offer_like_count": len(summary.offers),
                },
            )
