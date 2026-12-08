from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeConfig:
    """HTTP/conversation runtime limits, separate from the Alice wire profile."""

    conversation_ttl_s: float = 900.0
    max_conversations: int = 100
    cleanup_interval_s: float = 30.0
    upstream_sessions: int = 2

    def __post_init__(self) -> None:
        if self.conversation_ttl_s <= 0:
            raise ValueError("conversation_ttl_s must be > 0")
        if self.max_conversations <= 0:
            raise ValueError("max_conversations must be > 0")
        if self.cleanup_interval_s <= 0:
            raise ValueError("cleanup_interval_s must be > 0")
        if self.upstream_sessions <= 0:
            raise ValueError("upstream_sessions must be > 0")

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        return cls(
            conversation_ttl_s=float(os.getenv("ALICE_CONVERSATION_TTL_S", "900")),
            max_conversations=int(os.getenv("ALICE_MAX_CONVERSATIONS", "100")),
            cleanup_interval_s=float(os.getenv("ALICE_CONVERSATION_CLEANUP_INTERVAL_S", "30")),
            upstream_sessions=int(os.getenv("ALICE_UPSTREAM_SESSIONS", "2")),
        )
