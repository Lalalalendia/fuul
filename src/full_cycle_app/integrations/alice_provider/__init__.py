"""Alice direct-provider research PoC and OpenAI-compatible facade."""

__version__ = "0.9.0"

from .client import AliceClient, AliceProvider
from .config import AliceConfig
from .conversations import ConversationCapacityError, ConversationConflictError, ConversationNotFoundError, ConversationRecord, ConversationStore
from .dialogs import DialogManager, DialogState
from .dump_parser import summarize_dump
from .models import ChatAnswer, ChatChunk, ChatMessage, DumpSummary, OfferLike
from .providers import ChatProvider, EchoProvider, NullLiveProvider
from .replay import ReplayDumpProvider
from .runtime import RuntimeConfig
from .session import AliceIncompleteResponseError, AliceProtocolError, AliceSession, AliceTimeoutError
from .streaming import StreamPolicy, StreamingAssembler

__all__ = [
    "AliceClient",
    "AliceConfig",
    "AliceProvider",
    "AliceIncompleteResponseError",
    "AliceProtocolError",
    "AliceSession",
    "AliceTimeoutError",
    "ChatAnswer",
    "ChatChunk",
    "ChatMessage",
    "ChatProvider",
    "ConversationCapacityError",
    "ConversationConflictError",
    "ConversationNotFoundError",
    "ConversationRecord",
    "ConversationStore",
    "DialogManager",
    "DialogState",
    "DumpSummary",
    "EchoProvider",
    "NullLiveProvider",
    "OfferLike",
    "ReplayDumpProvider",
    "RuntimeConfig",
    "StreamPolicy",
    "StreamingAssembler",
    "summarize_dump",
]
