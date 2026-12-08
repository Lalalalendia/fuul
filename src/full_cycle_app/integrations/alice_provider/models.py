from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str
    name: str | None = None


@dataclass(frozen=True)
class ChatChunk:
    delta: str = ""
    done: bool = False
    finish_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChatAnswer:
    content: str
    finish_reason: str = "stop"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FrameIdentity:
    elapsed_ms: int | None
    direction: str | None
    namespace: str | None
    name: str | None
    shape_hash: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class TextInputSend:
    elapsed_ms: int | None
    namespace: str | None
    name: str | None
    event_type: str | None
    dialog_type: int | str | None
    request_id_present: bool
    prev_req_id_present: bool
    dialog_id_present: bool
    mode: str | None
    preset: str | None
    text_family: str | None
    topic: str | None
    has_request_with_shown_new_dialog: bool
    region: int | str | None
    region_human_readable: str | None
    shape_hash: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class DeferredFrame:
    elapsed_ms: int | None
    request_id_present: bool
    dialog_id_present: bool
    response_partial_num: int | None
    is_last: bool | None
    streaming_source: str | None
    component_names: tuple[str, ...]
    rephrase_count: int
    offer_like_count: int
    text_len: int
    shape_hash: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class ComponentOccurrence:
    elapsed_ms: int | None
    request_id_present: bool
    component_name: str
    path: str
    is_best_price_agent: bool | None = None


@dataclass(frozen=True)
class RephraseItem:
    elapsed_ms: int | None
    domain: str | None
    query: str | None
    task_id: int | None = None
    is_final: bool | None = None
    path: str = ""


@dataclass(frozen=True)
class OfferLike:
    elapsed_ms: int | None
    component_name: str | None
    path: str
    product_name: str | None = None
    url: str | None = None
    domain: str | None = None
    price_value: int | float | str | None = None
    price_currency: str | None = None
    rating: int | float | str | None = None
    review_count: int | float | str | None = None
    offer_source: str | None = None
    price_source: str | None = None
    is_adv: bool | None = None
    has_ads_request: bool | None = None
    is_best_price_agent: bool | None = None


@dataclass(frozen=True)
class DumpSummary:
    path: str
    total_records: int
    ws_frame_records: int
    send_count: int
    recv_count: int
    text_input_count: int
    deferred_count: int
    final_deferred_count: int
    max_elapsed_ms: int | None
    max_partial_num: int | None
    component_counts: dict[str, int]
    send_text_inputs: tuple[TextInputSend, ...]
    deferred_frames: tuple[DeferredFrame, ...]
    offers: tuple[OfferLike, ...]
    rephrase_items: tuple[RephraseItem, ...]


class ProviderError(RuntimeError):
    pass
